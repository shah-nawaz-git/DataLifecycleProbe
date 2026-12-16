from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import boto3
import httpx
import psycopg
import pytest
import yaml
from botocore.exceptions import ClientError
from typer.testing import CliRunner

from data_lifecycle_probe.adapters.postgres import PostgresAdapter
from data_lifecycle_probe.adapters.s3 import S3Adapter
from data_lifecycle_probe.cli import app
from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.errors import ExecutionError
from data_lifecycle_probe.steps.archive import inspect_zip
from tests.conftest import ServiceSettings

pytestmark = pytest.mark.integration


def s3_client(settings: ServiceSettings, readonly: bool = False):
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.s3_readonly_key if readonly else settings.s3_admin_key,
        aws_secret_access_key=(
            settings.s3_readonly_secret if readonly else settings.s3_admin_secret
        ),
        region_name="us-east-1",
    )


def cleanup_user(settings: ServiceSettings, user_id: int, job_id: str | None = None) -> None:
    with psycopg.connect(settings.admin_db_url) as conn:
        conn.execute("DELETE FROM orders WHERE original_user_id = %s", (user_id,))
        conn.execute("DELETE FROM export_jobs WHERE user_id = %s", (user_id,))
        conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
        if job_id:
            conn.execute("DELETE FROM audit_events WHERE deletion_job_id = %s", (job_id,))
        conn.commit()


def test_readonly_postgres_role_and_adapter(services: ServiceSettings, schema: None) -> None:
    statements = [
        "INSERT INTO audit_events(event_type, deletion_job_id) VALUES ('x', 'x')",
        "UPDATE orders SET customer_name = 'x'",
        "DELETE FROM users WHERE false",
        f"CREATE TABLE probe_{uuid4().hex}(id integer)",
    ]
    for statement in statements:
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            psycopg.connect(services.readonly_db_url) as conn,
        ):
            conn.execute(statement)

    adapter = PostgresAdapter(Redactor())
    result = adapter.fetch_rows(
        services.readonly_db_url,
        "SELECT COUNT(*) AS count FROM users WHERE email = :email",
        {"email": "1 OR 1=1"},
        5,
    )
    assert result.rows[0]["count"] == 0
    with (
        psycopg.connect(
            services.readonly_db_url,
            options="-c statement_timeout=30000 -c default_transaction_read_only=on",
        ) as conn,
        conn.transaction(),
    ):
        assert conn.execute("SHOW statement_timeout").fetchone()[0] == "30s"
        assert conn.execute("SHOW transaction_read_only").fetchone()[0] == "on"


def test_readonly_transaction_invariant(services: ServiceSettings, schema: None) -> None:
    query = (
        "WITH d AS (DELETE FROM audit_events WHERE false RETURNING id) "
        "SELECT COUNT(*) AS count FROM d"
    )
    with psycopg.connect(services.admin_db_url) as conn:
        before = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    adapter = PostgresAdapter(Redactor())
    for connection in (services.admin_db_url, services.readonly_db_url):
        with pytest.raises(ExecutionError, match="read-only"):
            adapter.fetch_rows(connection, query, {}, 5)
    with psycopg.connect(services.admin_db_url) as conn:
        after = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    assert before == after


def test_readonly_minio_permissions_and_object_exists(
    services: ServiceSettings, schema: None
) -> None:
    admin = s3_client(services)
    key = f"integration/{uuid4().hex}.txt"
    admin.put_object(Bucket=services.bucket, Key=key, Body=b"fixture")
    try:
        readonly = s3_client(services, readonly=True)
        with pytest.raises(ClientError):
            readonly.put_object(Bucket=services.bucket, Key=key, Body=b"nope")
        with pytest.raises(ClientError):
            readonly.delete_object(Bucket=services.bucket, Key=key)
        adapter = S3Adapter(Redactor())
        assert adapter.object_exists(
            services.s3_endpoint,
            services.s3_readonly_key,
            services.s3_readonly_secret,
            "us-east-1",
            services.bucket,
            key,
        )
        admin.delete_object(Bucket=services.bucket, Key=key)
        assert not adapter.object_exists(
            services.s3_endpoint,
            services.s3_readonly_key,
            services.s3_readonly_secret,
            "us-east-1",
            services.bucket,
            key,
        )
        with pytest.raises(ExecutionError):
            adapter.object_exists(
                services.s3_endpoint,
                services.s3_readonly_key,
                services.s3_readonly_secret,
                "us-east-1",
                f"bogus-{uuid4().hex}",
                key,
            )
    finally:
        admin.delete_object(Bucket=services.bucket, Key=key)


@pytest.mark.parametrize("reference_app", ["", "export_missing_attachment"], indirect=True)
def test_reference_app_export_and_health(
    reference_app: str, services: ServiceSettings, tmp_path: Path
) -> None:
    client = httpx.Client(base_url=reference_app)
    assert client.get("/health").json()["environment"] == "test"
    suffix = uuid4().hex
    user = client.post("/users", json={"email": f"{suffix}@example.test", "name": "Probe"}).json()
    upload = client.post(
        f"/users/{user['id']}/files",
        files={"file": ("sample.txt", b"fixture attachment", "text/plain")},
    )
    object_key = upload.json()["object_key"]
    try:
        assert upload.status_code == 201
        job = client.post(f"/users/{user['id']}/exports").json()["job_id"]
        archive_path = tmp_path / "export.zip"
        archive_path.write_bytes(client.get(f"/exports/{job}/download").content)
        inventory = inspect_zip(archive_path)
        expected = {"manifest.json", "profile.json", "orders.json"}
        if "export_missing_attachment" not in client.get("/health").json()["defects"]:
            expected.add("attachments/sample.txt")
        assert set(inventory.entries) == expected
        with __import__("zipfile").ZipFile(archive_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        assert set(manifest["entries"]) == expected
    finally:
        cleanup_user(services, user["id"])
        s3_client(services).delete_object(Bucket=services.bucket, Key=object_key)


@pytest.mark.parametrize(
    "reference_app,defect",
    [
        ("", ""),
        ("deletion_retains_email", "deletion_retains_email"),
        ("deletion_leaves_object", "deletion_leaves_object"),
    ],
    indirect=["reference_app"],
)
def test_reference_app_deletion_defects(
    reference_app: str, defect: str, services: ServiceSettings, schema: None
) -> None:
    client = httpx.Client(base_url=reference_app)
    suffix = uuid4().hex
    original_email = f"{suffix}@example.test"
    user = client.post("/users", json={"email": original_email, "name": "Probe"}).json()
    client.post(
        f"/users/{user['id']}/orders",
        json={"sku": "fixture", "quantity": 1, "total_cents": 1},
    )
    upload = client.post(
        f"/users/{user['id']}/files",
        files={"file": ("sample.txt", b"fixture", "text/plain")},
    )
    object_key = upload.json()["object_key"]
    deleted = client.delete(f"/users/{user['id']}")
    job_id = deleted.json()["job_id"]
    try:
        with psycopg.connect(services.admin_db_url) as conn:
            assert (
                conn.execute("SELECT 1 FROM users WHERE id = %s", (user["id"],)).fetchone() is None
            )
            assert (
                conn.execute("SELECT 1 FROM files WHERE user_id = %s", (user["id"],)).fetchone()
                is None
            )
            order = conn.execute(
                "SELECT customer_email, customer_name FROM orders WHERE original_user_id = %s",
                (user["id"],),
            ).fetchone()
            assert order[0] == (
                original_email if defect == "deletion_retains_email" else "deleted@example.invalid"
            )
            assert order[1] == "Deleted User"
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM audit_events WHERE deletion_job_id = %s", (job_id,)
                ).fetchone()[0]
                == 1
            )
        exists = s3_client(services).head_object(Bucket=services.bucket, Key=object_key)
        assert bool(exists) is True
    except ClientError:
        assert defect != "deletion_leaves_object"
    finally:
        s3 = s3_client(services)
        s3.delete_object(Bucket=services.bucket, Key=object_key)
        cleanup_user(services, user["id"], job_id)


@pytest.mark.parametrize("expected,exit_code", [(1, 0), (2, 1)])
def test_real_database_reports(
    reference_app: str,
    services: ServiceSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    expected: int,
    exit_code: int,
) -> None:
    monkeypatch.setenv("DLP_BASE_URL", reference_app)
    monkeypatch.setenv("DLP_DATABASE_URL", services.readonly_db_url)
    contract_data = {
        "version": 1,
        "name": "integration-report",
        "safety": {
            "allowed_hosts": ["localhost", "127.0.0.1"],
            "environment_check": {
                "url": "{{ base_url }}/health",
                "json_path": "environment",
                "equals": "test",
            },
        },
        "variables": {
            "base_url": "${DLP_BASE_URL}",
            "database_url": "${DLP_DATABASE_URL}",
        },
        "steps": [
            {
                "id": "health",
                "type": "http",
                "request": {"method": "GET", "url": "{{ base_url }}/health"},
                "expect_status": 200,
            },
            {
                "id": "database",
                "type": "postgres_assert",
                "connection": "{{ database_url }}",
                "query": "SELECT 1 AS value",
                "expect": {"path": "0.value", "equals": expected},
            },
        ],
    }
    contract_path = tmp_path / "contract.yml"
    contract_path.write_text(yaml.safe_dump(contract_data), encoding="utf-8")
    output = tmp_path / "runs"
    result = CliRunner().invoke(app, ["run", str(contract_path), "--output", str(output)])
    assert result.exit_code == exit_code
    report_path = next(output.glob("*/report.json"))
    assert report_path.with_name("report.html").exists()
    assert services.readonly_db_url.split(":", 2)[2].split("@", 1)[0] not in result.output

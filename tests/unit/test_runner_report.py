from __future__ import annotations

import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from conftest import FakeClock, FakePostgres, FakeS3
from pydantic import ValidationError
from typer.testing import CliRunner

from data_lifecycle_probe.adapters import postgres as pg
from data_lifecycle_probe.adapters.http_client import ProbeHttpClient
from data_lifecycle_probe.adapters.s3 import S3Adapter
from data_lifecycle_probe.cli import app
from data_lifecycle_probe.config.loader import load_contract
from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.engine.clock import SystemClock
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.engine.runner import Runner
from data_lifecycle_probe.engine.variables import Scope
from data_lifecycle_probe.errors import (
    ContractError,
    ExecutionError,
    SafetyRefusal,
    UnexpectedStatusError,
)
from data_lifecycle_probe.reporting.html_report import render_html_report
from data_lifecycle_probe.reporting.json_report import read_json_report, write_json_report
from data_lifecycle_probe.safety.hosts import HostPolicy
from data_lifecycle_probe.safety.preflight import run_preflight
from data_lifecycle_probe.steps.archive import execute_archive
from data_lifecycle_probe.steps.download import execute_download
from data_lifecycle_probe.steps.http import execute_http, execute_poll
from data_lifecycle_probe.steps.postgres import execute_postgres
from data_lifecycle_probe.steps.s3 import execute_s3


def _contract(steps: list[dict], variables: dict | None = None) -> Contract:
    return Contract.model_validate(
        {
            "version": 1,
            "name": "x",
            "safety": {
                "allowed_hosts": ["localhost"],
                "environment_check": {
                    "url": "http://localhost/health",
                    "json_path": "environment",
                    "equals": "test",
                },
            },
            "variables": variables or {},
            "steps": steps,
        }
    )


def _ctx(
    tmp_path: Path, transport: httpx.BaseTransport, contract: Contract, clock: object | None = None
) -> StepContext:
    redactor = Redactor()
    policy = HostPolicy(["localhost"], lambda _host: ["127.0.0.1"])
    return StepContext(
        Scope({}, now=datetime(2025, 1, 1, tzinfo=UTC)),
        redactor,
        ProbeHttpClient(policy, redactor, transport),
        clock or SystemClock(),
        policy,
        tmp_path / "artifacts",
        tmp_path,
        FakePostgres(),
        FakeS3(),
        {},
    )


def test_model_validation_and_loader_semantic_errors(tmp_path: Path) -> None:
    data = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {"url": "http://localhost", "json_path": "x", "equals": 1},
        },
        "variables": {"base": "x"},
        "steps": [
            {
                "id": "d",
                "type": "download",
                "url": "http://localhost/x",
                "output_name": "x.zip",
            },
            {
                "id": "a",
                "type": "archive_assert",
                "artifact_from": "d",
                "required_entries": ["x"],
            },
        ],
    }
    path = tmp_path / "x.yml"
    import yaml

    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_contract(path).name == "x"
    for bad in ("../x", ".x", "dir/x"):
        data["steps"][0]["output_name"] = bad
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        with pytest.raises(ContractError):
            load_contract(path)
    data["steps"][0]["output_name"] = "x.zip"
    data["steps"][1]["artifact_from"] = "a"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ContractError):
        load_contract(path)


def test_preflight_and_http_failures(tmp_path: Path) -> None:
    contract = _contract(
        [
            {
                "id": "x",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost"},
                "expect_status": 200,
            }
        ]
    )
    context = _ctx(
        tmp_path,
        httpx.MockTransport(lambda _r: httpx.Response(200, json={"environment": "test"})),
        contract,
    )
    with context.http:
        result = run_preflight(
            contract, context.scope, context.http, context.policy, context.redactor
        )
    assert result.status == "passed"
    wrong = _ctx(
        tmp_path,
        httpx.MockTransport(lambda _r: httpx.Response(200, json={"environment": "wrong"})),
        contract,
    )
    with wrong.http:
        assert (
            run_preflight(contract, wrong.scope, wrong.http, wrong.policy, wrong.redactor).status
            == "safety_refused"
        )
    redirect = _ctx(
        tmp_path,
        httpx.MockTransport(lambda _r: httpx.Response(302, headers={"location": "http://other/x"})),
        contract,
    )
    with redirect.http, pytest.raises(SafetyRefusal):
        redirect.http.request("GET", "http://localhost", expect_status=[200], timeout=1)
    status = _ctx(
        tmp_path, httpx.MockTransport(lambda _r: httpx.Response(500, text="token")), contract
    )
    status.redactor.add("token")
    with status.http, pytest.raises(UnexpectedStatusError) as error:
        status.http.request("GET", "http://localhost", expect_status=[200], timeout=1)
    assert "[REDACTED]" in error.value.excerpt


def test_http_poll_and_download_steps(tmp_path: Path) -> None:
    count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        if request.url.path == "/health":
            return httpx.Response(200, json={"environment": "test"})
        return httpx.Response(200, json={"status": "completed", "id": "7"})

    contract = _contract(
        [
            {
                "id": "h",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost/data"},
                "expect_status": 200,
                "capture": {"item": "id"},
            },
            {
                "id": "p",
                "type": "poll",
                "request": {"method": "GET", "url": "http://localhost/data"},
                "until": {"json_path": "status", "equals": "completed"},
            },
        ]
    )
    context = _ctx(
        tmp_path,
        httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"status": "completed", "id": "7"})
        ),
        contract,
        FakeClock(),
    )
    context.artifacts_dir.mkdir()
    with context.http:
        assert execute_http(contract.steps[0], context).captured == {"item": "7"}
        assert execute_poll(contract.steps[1], context).status == "passed"
    download_contract = _contract(
        [{"id": "d", "type": "download", "url": "http://localhost/file", "output_name": "file.bin"}]
    )
    context = _ctx(
        tmp_path,
        httpx.MockTransport(lambda _r: httpx.Response(200, content=b"abc")),
        download_contract,
    )
    context.artifacts_dir.mkdir(exist_ok=True)
    with context.http:
        result = execute_download(download_contract.steps[0], context)
    assert result.artifacts[0].sha256


def test_archive_postgres_s3_steps(tmp_path: Path) -> None:
    archive_path = tmp_path / "artifacts" / "export.zip"
    archive_path.parent.mkdir()
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("profile.json", '{"email":"user@example.test"}')
    contract = _contract(
        [
            {
                "id": "d",
                "type": "download",
                "url": "http://localhost",
                "output_name": "export.zip",
            },
            {
                "id": "a",
                "type": "archive_assert",
                "artifact_from": "d",
                "required_entries": ["profile.json", "missing"],
                "json_assertions": [
                    {"entry": "profile.json", "path": "email", "equals": "user@example.test"}
                ],
            },
        ]
    )
    context = _ctx(tmp_path, httpx.MockTransport(lambda _r: httpx.Response(200)), contract)
    from data_lifecycle_probe.reporting.models import ArtifactInfo

    context.artifacts["d"] = ArtifactInfo(
        name="export.zip",
        path="artifacts/export.zip",
        size_bytes=archive_path.stat().st_size,
        sha256="x",
    )
    result = execute_archive(contract.steps[1], context)
    assert result.status == "failed"
    pg_contract = _contract(
        [
            {
                "id": "p",
                "type": "postgres_assert",
                "connection": "postgresql://user:pw@localhost/db",
                "query": "SELECT count",
                "parameters": {"n": 2},
                "expect": {"path": "0.count", "equals": 0},
            }
        ]
    )
    pgctx = _ctx(tmp_path, httpx.MockTransport(lambda _r: httpx.Response(200)), pg_contract)
    result = execute_postgres(pg_contract.steps[0], pgctx)
    assert result.status == "passed"
    assert pgctx.postgres.calls[0][1] == {"n": 2}
    s3_contract = _contract(
        [
            {
                "id": "s",
                "type": "s3_object_assert",
                "endpoint_url": "http://localhost",
                "access_key": "a",
                "secret_key": "secret",
                "bucket": "b",
                "key": "k",
                "exists": False,
            }
        ]
    )
    s3ctx = _ctx(tmp_path, httpx.MockTransport(lambda _r: httpx.Response(200)), s3_contract)
    assert execute_s3(s3_contract.steps[0], s3ctx).status == "passed"
    assert "secret" in s3ctx.redactor._secrets


def test_adapter_postgres_and_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    class Result:
        def mappings(self) -> Result:
            return self

        def fetchmany(self, _count: int) -> list[dict]:
            return [{"a": Decimal("1.0"), "b": datetime(2025, 1, 1), "c": b"x", "d": UUID(int=0)}]

    class Connection:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            pass

        def begin(self) -> Connection:
            return self

        def execute(self, statement: object, *_args: object) -> Result:
            self.statements.append(str(statement))
            return Result()

    conn = Connection()

    class Engine:
        def connect(self) -> Connection:
            return conn

        def dispose(self) -> None:
            pass

    monkeypatch.setattr(pg, "create_engine", lambda *_args, **_kwargs: Engine())
    rows = pg.PostgresAdapter().fetch_rows("postgresql://u:p@localhost/db", "SELECT 1", {}, 5)
    assert rows.rows[0]["a"] == 1
    assert "SET TRANSACTION READ ONLY" in conn.statements
    with pytest.raises(ContractError):
        pg.PostgresAdapter().fetch_rows("postgresql://u:p@localhost/db", "UPDATE x", {}, 5)

    class Client:
        def __init__(self) -> None:
            self.called = False

        def head_object(self, **_kwargs: object) -> None:
            self.called = True

    client = Client()
    monkeypatch.setattr("data_lifecycle_probe.adapters.s3.boto3.client", lambda *_a, **_k: client)
    assert S3Adapter().object_exists("http://localhost", "a", "s", "us-east-1", "b", "k")
    assert client.called

    def error_client(*_args: object, **_kwargs: object) -> None:
        raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    monkeypatch.setattr("data_lifecycle_probe.adapters.s3.boto3.client", error_client)
    assert not S3Adapter().object_exists("http://localhost", "a", "s", "us-east-1", "b", "k")

    def denied_client(*_args: object, **_kwargs: object) -> None:
        raise ClientError({"Error": {"Code": "403"}}, "HeadObject")

    monkeypatch.setattr("data_lifecycle_probe.adapters.s3.boto3.client", denied_client)
    with pytest.raises(ExecutionError):
        S3Adapter().object_exists("http://localhost", "a", "s", "us-east-1", "b", "k")

    def unavailable_client(*_args: object, **_kwargs: object) -> None:
        raise EndpointConnectionError(endpoint_url="http://localhost")

    monkeypatch.setattr("data_lifecycle_probe.adapters.s3.boto3.client", unavailable_client)
    with pytest.raises(ExecutionError):
        S3Adapter().object_exists("http://localhost", "a", "s", "us-east-1", "b", "k")


def test_runner_reports_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    contract = _contract(
        [
            {
                "id": "ok",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost/x"},
                "expect_status": 200,
            }
        ]
    )
    import data_lifecycle_probe.engine.runner as runner_module
    from data_lifecycle_probe.reporting.models import PreflightResult as Pre

    monkeypatch.setattr(
        runner_module,
        "run_preflight",
        lambda *_args: Pre(status="passed", checks=[]),
    )
    report = Runner(
        contract,
        tmp_path / "contract.yml",
        tmp_path,
        {},
        transport=httpx.MockTransport(lambda _r: httpx.Response(200)),
    ).run()
    assert report.status == "passed"
    html = render_html_report(report)
    assert "<script" not in html
    path = tmp_path / "report.json"
    write_json_report(report, path)
    assert read_json_report(path).schema_version == 1
    result = CliRunner().invoke(app, ["validate", str(tmp_path / "contract.yml")])
    assert result.exit_code == 2
    valid = CliRunner().invoke(app, ["validate", "examples/contracts/reference-lifecycle.yml"])
    assert valid.exit_code == 0
    assert "DLP_DATABASE_URL" in valid.stdout


def test_runner_skip_after_error_and_report_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import data_lifecycle_probe.engine.runner as runner_module
    from data_lifecycle_probe.reporting.models import (
        PreflightResult,
        aggregate_status,
        exit_code_for,
    )

    contract = _contract(
        [
            {
                "id": "bad",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost"},
                "expect_status": 200,
            },
            {
                "id": "later",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost"},
                "expect_status": 200,
            },
        ]
    )
    monkeypatch.setattr(
        runner_module,
        "run_preflight",
        lambda *_args: PreflightResult(status="passed", checks=[]),
    )
    report = Runner(
        contract,
        tmp_path / "contract.yml",
        tmp_path,
        {},
        transport=httpx.MockTransport(lambda _request: httpx.Response(500)),
    ).run()
    assert report.steps[0].status == "error"
    assert report.steps[1].status == "skipped"
    assert "previous step bad" in str(report.steps[1].evidence)
    assert set(type(report).model_fields) == {
        "schema_version",
        "tool",
        "contract",
        "run_id",
        "started_at",
        "finished_at",
        "duration_ms",
        "target",
        "status",
        "preflight",
        "summary",
        "steps",
        "artifacts",
    }
    assert report.model_validate_json(report.model_dump_json()).schema_version == 1
    report.steps[0].evidence["x"] = "<script>alert(1)</script>"
    html = render_html_report(report)
    assert "&lt;script&gt;" in html
    assert "<script" not in html
    assert aggregate_status(PreflightResult(status="passed", checks=[]), report.steps) == "error"
    assert exit_code_for("safety_refused") == 2


def test_failed_assertion_does_not_stop_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import data_lifecycle_probe.engine.runner as runner_module
    from data_lifecycle_probe.reporting.models import PreflightResult

    contract = _contract(
        [
            {
                "id": "assertion",
                "type": "s3_object_assert",
                "endpoint_url": "http://localhost",
                "access_key": "a",
                "secret_key": "s",
                "bucket": "b",
                "key": "k",
                "exists": True,
            },
            {
                "id": "after",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost"},
                "expect_status": 200,
            },
        ]
    )
    monkeypatch.setattr(
        runner_module,
        "run_preflight",
        lambda *_args: PreflightResult(status="passed", checks=[]),
    )
    report = Runner(
        contract,
        tmp_path / "contract.yml",
        tmp_path,
        {},
        transport=httpx.MockTransport(lambda _request: httpx.Response(200)),
        s3=FakeS3(False),
    ).run()
    assert report.steps[0].status == "failed"
    assert report.steps[1].status == "passed"


def test_runner_capture_rollback_after_partial_capture(tmp_path: Path) -> None:
    contract = _contract(
        [
            {
                "id": "poll",
                "type": "poll",
                "request": {"method": "GET", "url": "http://localhost"},
                "until": {"json_path": "status", "equals": "done"},
                "capture": {"first": "first", "second": "missing"},
            }
        ]
    )
    context = _ctx(
        tmp_path,
        httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"status": "done", "first": "x"})
        ),
        contract,
    )
    runner = Runner(contract, tmp_path / "contract.yml", tmp_path, {})
    results = runner._execute_steps(context)
    assert results[0].status == "error"
    assert "first" not in context.scope.values
    assert "second" not in context.scope.values


def test_http_metadata_errors_and_model_limits() -> None:
    policy = HostPolicy(["localhost"], lambda _host: ["127.0.0.1"])

    def length(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "10"}, content=b"x")

    with (
        ProbeHttpClient(policy, Redactor(), httpx.MockTransport(length)) as client,
        pytest.raises(ExecutionError),
    ):
        client.request("GET", "http://localhost", expect_status=[200], timeout=1, max_bytes=2)
    with ProbeHttpClient(
        policy,
        Redactor(),
        httpx.MockTransport(lambda _r: httpx.Response(200, content=b"no json")),
    ) as client:
        response = client.request("GET", "http://localhost", expect_status=[200], timeout=1)
        with pytest.raises(ExecutionError):
            client.json(response)
    with pytest.raises(ValidationError):
        Contract.model_validate(
            {
                "version": 1,
                "name": "x",
                "safety": {
                    "allowed_hosts": ["localhost"],
                    "environment_check": {
                        "url": "http://localhost",
                        "json_path": "",
                        "equals": 1,
                    },
                },
                "steps": [
                    {
                        "id": "x",
                        "type": "archive_assert",
                        "artifact_from": "d",
                        "required_entries": ["x"],
                    }
                ],
            }
        )

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url
from typer.testing import CliRunner

from data_lifecycle_probe.cli import app
from data_lifecycle_probe.reporting.json_report import read_json_report
from tests.conftest import PROJECT_ROOT, ServiceSettings

pytestmark = pytest.mark.e2e


def _run(
    base_url: str,
    output: Path,
    services: ServiceSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[object, Path]:
    monkeypatch.setenv("DLP_BASE_URL", base_url)
    monkeypatch.setenv("DLP_DATABASE_URL", services.readonly_db_url)
    monkeypatch.setenv("DLP_S3_ENDPOINT_URL", services.s3_endpoint)
    monkeypatch.setenv("DLP_S3_ACCESS_KEY", services.s3_readonly_key)
    monkeypatch.setenv("DLP_S3_SECRET_KEY", services.s3_readonly_secret)
    result = CliRunner().invoke(
        app,
        [
            "run",
            str(PROJECT_ROOT / "examples/contracts/reference-lifecycle.yml"),
            "--output",
            str(output),
        ],
    )
    report_path = next(output.glob("*/report.json"))
    return result, report_path


def _assert_secrets_absent(
    result: object,
    report_path: Path,
    services: ServiceSettings,
) -> None:
    password = make_url(services.readonly_db_url).password
    contents = [
        result.output,
        report_path.read_text(encoding="utf-8"),
        report_path.with_name("report.html").read_text(encoding="utf-8"),
    ]
    for content in contents:
        assert services.readonly_db_url not in content
        assert password not in content
        assert services.s3_readonly_secret not in content


@pytest.mark.parametrize(
    "reference_app",
    ["export_missing_attachment,deletion_retains_email,deletion_leaves_object"],
    indirect=True,
)
def test_buggy_reference_lifecycle_exact_failures(
    reference_app: str,
    services: ServiceSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, report_path = _run(reference_app, tmp_path / "buggy", services, monkeypatch)
    report = read_json_report(report_path)
    failed = {
        assertion.id
        for step in report.steps
        for assertion in step.assertions
        if assertion.status == "failed"
    }
    assert result.exit_code == 1
    assert report.status == "failed"
    assert failed == {
        "verify_export:required_entry:attachments/sample-document.txt",
        "verify_order_anonymized:expect",
        "verify_object_deleted:exists",
    }
    assert all(step.status not in {"error", "skipped"} for step in report.steps)
    assert report_path.with_name("report.html").exists()
    _assert_secrets_absent(result, report_path, services)


def test_fixed_reference_lifecycle_and_console_entrypoint(
    reference_app: str,
    services: ServiceSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, report_path = _run(reference_app, tmp_path / "fixed", services, monkeypatch)
    report = read_json_report(report_path)
    assert result.exit_code == 0
    assert report.status == "passed"
    assert all(step.status == "passed" for step in report.steps)
    artifact = next(
        artifact for artifact in report.artifacts if artifact.path == "artifacts/export.zip"
    )
    assert (report_path.parent / artifact.path).exists()
    assert artifact.sha256
    assert report_path.with_name("report.html").exists()
    assert read_json_report(report_path).schema_version == 1
    _assert_secrets_absent(result, report_path, services)

    env = os.environ.copy()
    env.update(
        {
            "DLP_BASE_URL": reference_app,
            "DLP_DATABASE_URL": services.readonly_db_url,
            "DLP_S3_ENDPOINT_URL": services.s3_endpoint,
            "DLP_S3_ACCESS_KEY": services.s3_readonly_key,
            "DLP_S3_SECRET_KEY": services.s3_readonly_secret,
        }
    )
    console_script = Path(sys.executable).with_name(
        "lifecycle-probe" + (".exe" if os.name == "nt" else "")
    )
    subprocess_result = subprocess.run(  # noqa: S603
        [
            str(console_script),
            "run",
            str(PROJECT_ROOT / "examples/contracts/reference-lifecycle.yml"),
            "--output",
            str(tmp_path / "subprocess"),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert subprocess_result.returncode == 0
    subprocess_report = next((tmp_path / "subprocess").glob("*/report.json"))
    assert json.loads(subprocess_report.read_text(encoding="utf-8"))["status"] == "passed"

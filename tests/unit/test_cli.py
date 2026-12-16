from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import build_zip, make_contract, write_contract
from typer.testing import CliRunner

from data_lifecycle_probe.cli import app
from data_lifecycle_probe.engine.runner import Runner


def _run_factory(transport: httpx.BaseTransport, **kwargs: object):
    def factory(contract, contract_path, output, environ):
        return Runner(
            contract,
            contract_path,
            output,
            environ,
            transport=transport,
            **kwargs,
        )

    return factory


def test_cli_help_mentions_output_and_validation_scope() -> None:
    result = CliRunner().invoke(app, ["run", "--help"])
    assert result.exit_code == 0
    assert "Directory that receives one sub-directory per run" in result.stdout
    result = CliRunner().invoke(app, ["validate", "--help"])
    assert "no lifecycle actions are executed" in result.stdout


def test_cli_validate_ok_and_invalid(tmp_path: Path) -> None:
    valid = write_contract(tmp_path, make_contract())
    result = CliRunner().invoke(app, ["validate", str(valid)])
    assert result.exit_code == 0
    assert "Required environment variables: none" in result.output
    invalid = tmp_path / "invalid.yml"
    invalid.write_text("version: [broken\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["validate", str(invalid)])
    assert result.exit_code == 2
    assert "Contract validation failed" in result.output


def test_cli_run_missing_environment_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = make_contract()
    data["variables"] = {"token": "${DLP_TOKEN}"}
    data["steps"][0]["request"]["headers"] = {"Authorization": "Bearer {{ token }}"}
    contract = write_contract(tmp_path, data)
    monkeypatch.delenv("DLP_TOKEN", raising=False)
    result = CliRunner().invoke(app, ["run", str(contract), "--output", str(tmp_path / "runs")])
    assert result.exit_code == 2
    assert "DLP_TOKEN" in result.output
    assert "s3cr3t" not in result.output


def test_cli_passing_and_failing_assertion_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive_bytes = build_zip({"manifest.json": b"{}"})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"environment": "test"})
        if request.url.path == "/export.zip":
            return httpx.Response(200, content=archive_bytes)
        return httpx.Response(200, json={"id": 7, "email": "user@example.test"})

    from data_lifecycle_probe import cli

    monkeypatch.setattr(cli, "_runner_factory", _run_factory(httpx.MockTransport(handler)))
    passing = make_contract(
        steps=[
            {
                "id": "download",
                "type": "download",
                "url": "http://localhost/export.zip",
                "output_name": "export.zip",
            },
            {
                "id": "verify",
                "type": "archive_assert",
                "artifact_from": "download",
                "required_entries": ["manifest.json"],
            },
        ]
    )
    (tmp_path / "pass").mkdir()
    passing_path = write_contract(tmp_path / "pass", passing)
    result = CliRunner().invoke(
        app, ["run", str(passing_path), "--output", str(tmp_path / "pass-runs")]
    )
    assert result.exit_code == 0
    pass_reports = list((tmp_path / "pass-runs").glob("*/report.json"))
    assert len(pass_reports) == 1

    failing = make_contract(
        steps=[
            {
                "id": "download",
                "type": "download",
                "url": "http://localhost/export.zip",
                "output_name": "export.zip",
            },
            {
                "id": "verify",
                "type": "archive_assert",
                "artifact_from": "download",
                "required_entries": ["missing.txt"],
            },
        ]
    )
    (tmp_path / "fail").mkdir()
    failing_path = write_contract(tmp_path / "fail", failing)
    result = CliRunner().invoke(
        app, ["run", str(failing_path), "--output", str(tmp_path / "fail-runs")]
    )
    assert result.exit_code == 1
    assert len(list((tmp_path / "fail-runs").glob("*/report.html"))) == 1


def test_cli_preflight_refusal_writes_reports_and_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"environment": "production"})

    from data_lifecycle_probe import cli

    monkeypatch.setattr(cli, "_runner_factory", _run_factory(httpx.MockTransport(handler)))
    contract = write_contract(tmp_path, make_contract())
    output = tmp_path / "runs"
    result = CliRunner().invoke(app, ["run", str(contract), "--output", str(output)])
    assert result.exit_code == 2
    assert "Preflight refusal" in result.output
    report_path = next(output.glob("*/report.json"))
    html_path = report_path.with_name("report.html")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert html_path.exists()
    assert all(step["status"] == "skipped" for step in report["steps"])


def test_cli_secret_absent_from_outputs_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DLP_TOKEN", "s3cr3t-value-xyz")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"environment": "test"})
        return httpx.Response(200, content=request.content)

    data = make_contract(
        variables={"token": "${DLP_TOKEN}"},
        steps=[
            {
                "id": "echo",
                "type": "http",
                "request": {
                    "method": "POST",
                    "url": "http://localhost/echo",
                    "headers": {"Authorization": "Bearer {{ token }}"},
                    "json": {"token": "{{ token }}"},
                },
                "expect_status": 200,
            }
        ],
    )
    contract = write_contract(tmp_path, data)
    from data_lifecycle_probe import cli

    monkeypatch.setattr(cli, "_runner_factory", _run_factory(httpx.MockTransport(handler)))
    output = tmp_path / "runs"
    result = CliRunner().invoke(app, ["run", str(contract), "--output", str(output)])
    assert result.exit_code == 0
    report_path = next(output.glob("*/report.json"))
    html_path = report_path.with_name("report.html")
    for content in (
        result.output,
        report_path.read_text(encoding="utf-8"),
        html_path.read_text(encoding="utf-8"),
    ):
        assert "s3cr3t-value-xyz" not in content
    assert "[REDACTED]" in report_path.read_text(encoding="utf-8")

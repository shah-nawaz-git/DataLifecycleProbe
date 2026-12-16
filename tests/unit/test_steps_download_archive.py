from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from conftest import build_zip, make_ctx

from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.errors import ExecutionError
from data_lifecycle_probe.reporting.models import ArtifactInfo
from data_lifecycle_probe.steps.archive import execute_archive, inspect_zip
from data_lifecycle_probe.steps.download import execute_download


def archive(path: Path, payload: bytes) -> None:
    path.write_bytes(payload)


@pytest.mark.parametrize("name", ["../x", "a/../../x", "/etc/passwd", "\\x", "C:" + chr(92) + "x"])
def test_archive_names_rejected(tmp_path: Path, name: str) -> None:
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as zipped:
        zipped.writestr(name, b"x")
    path = tmp_path / "bad.zip"
    path.write_bytes(output.getvalue())
    with pytest.raises(ExecutionError):
        inspect_zip(path)


def test_archive_nul_name_rejected() -> None:
    from data_lifecycle_probe.steps.archive import _check_name

    with pytest.raises(ExecutionError):
        _check_name("a\x00b")


def test_archive_limits_and_download_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as zipped:
        zipped.writestr("x", b"1234")
    path = tmp_path / "x.zip"
    path.write_bytes(output.getvalue())
    monkeypatch.setattr("data_lifecycle_probe.steps.archive.ZIP_MAX_ENTRIES", 0)
    with pytest.raises(ExecutionError):
        inspect_zip(path)
    monkeypatch.setattr("data_lifecycle_probe.steps.archive.ZIP_MAX_ENTRIES", 10000)
    monkeypatch.setattr("data_lifecycle_probe.steps.archive.ZIP_MAX_TOTAL_BYTES", 1)
    with pytest.raises(ExecutionError):
        inspect_zip(path)
    monkeypatch.setattr("data_lifecycle_probe.steps.archive.ZIP_MAX_TOTAL_BYTES", 512 * 1024 * 1024)
    monkeypatch.setattr("data_lifecycle_probe.steps.archive.ZIP_MAX_ENTRY_BYTES", 1)
    with pytest.raises(ExecutionError):
        inspect_zip(path)

    data = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
        },
        "steps": [{"id": "d", "type": "download", "url": "http://localhost", "output_name": "x"}],
    }
    contract = Contract.model_validate(data)
    ctx = make_ctx(
        tmp_path, httpx.MockTransport(lambda _request: httpx.Response(200, content=b"1234"))
    )
    ctx.artifacts_dir.mkdir()
    monkeypatch.setattr("data_lifecycle_probe.steps.download.DOWNLOAD_HARD_MAX_BYTES", 2)
    with ctx.http, pytest.raises(ExecutionError):
        execute_download(contract.steps[0], ctx)
    assert not (ctx.artifacts_dir / "x").exists()
    assert not (ctx.artifacts_dir / ".x.partial").exists()


def test_archive_json_error_and_missing_artifact(tmp_path: Path) -> None:
    path = tmp_path / "export.zip"
    path.write_bytes(build_zip({"bad.json": b"not json"}))
    data = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
        },
        "steps": [
            {"id": "d", "type": "download", "url": "http://localhost", "output_name": "x"},
            {
                "id": "a",
                "type": "archive_assert",
                "artifact_from": "d",
                "json_assertions": [
                    {"entry": "bad.json", "path": "x", "equals": 1},
                    {"entry": "missing.json", "path": "x", "equals": 1},
                ],
            },
        ],
    }
    contract = Contract.model_validate(data)
    ctx = make_ctx(tmp_path, httpx.MockTransport(lambda _request: httpx.Response(200)))
    ctx.artifacts["d"] = ArtifactInfo(
        name="x",
        path="export.zip",
        size_bytes=path.stat().st_size,
        sha256="x",
    )
    result = __import__(
        "data_lifecycle_probe.steps.archive", fromlist=["execute_archive"]
    ).execute_archive(contract.steps[1], ctx)
    assert result.status == "failed"
    assert result.assertions[0].id == "a:json:bad.json:x"
    assert result.assertions[0].status == "error"
    assert result.assertions[1].status == "failed"


def test_archive_missing_artifact_and_json_path_missing(tmp_path: Path) -> None:
    from data_lifecycle_probe.steps.archive import execute_archive

    data = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
        },
        "steps": [
            {"id": "d", "type": "download", "url": "http://localhost", "output_name": "x"},
            {
                "id": "a",
                "type": "archive_assert",
                "artifact_from": "d",
                "json_assertions": [{"entry": "x.json", "path": "missing", "equals": 1}],
            },
        ],
    }
    contract = Contract.model_validate(data)
    ctx = make_ctx(tmp_path, httpx.MockTransport(lambda _request: httpx.Response(200)))
    with pytest.raises(ExecutionError, match="artifact"):
        execute_archive(contract.steps[1], ctx)
    archive_path = tmp_path / "export.zip"
    archive_path.write_bytes(build_zip({"x.json": b'{"present": 1}'}))
    ctx.artifacts["d"] = ArtifactInfo(
        name="x", path="export.zip", size_bytes=archive_path.stat().st_size, sha256="x"
    )
    result = execute_archive(contract.steps[1], ctx)
    assert result.assertions[0].status == "failed"


def test_archive_ratio_bomb_and_oversized_json_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("zeros.bin", b"\0" * (1024 * 1024 + 1))
    path = tmp_path / "ratio.zip"
    path.write_bytes(output.getvalue())
    monkeypatch.setattr("data_lifecycle_probe.steps.archive.ZIP_MAX_RATIO", 10)
    with pytest.raises(ExecutionError):
        inspect_zip(path)

    json_path = tmp_path / "large.zip"
    json_path.write_bytes(build_zip({"data.json": b'{"value":"0123456789"}'}))
    data = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
        },
        "steps": [
            {"id": "d", "type": "download", "url": "http://localhost", "output_name": "x"},
            {
                "id": "a",
                "type": "archive_assert",
                "artifact_from": "d",
                "json_assertions": [{"entry": "data.json", "path": "value", "equals": "x"}],
            },
        ],
    }
    contract = Contract.model_validate(data)
    ctx = make_ctx(tmp_path, httpx.MockTransport(lambda _request: httpx.Response(200)))
    ctx.artifacts["d"] = ArtifactInfo(
        name="x", path="large.zip", size_bytes=json_path.stat().st_size, sha256="x"
    )
    monkeypatch.setattr("data_lifecycle_probe.steps.archive.ZIP_MAX_JSON_ENTRY_BYTES", 2)
    result = execute_archive(contract.steps[1], ctx)
    assert result.status == "failed"
    assert result.assertions[0].status == "error"

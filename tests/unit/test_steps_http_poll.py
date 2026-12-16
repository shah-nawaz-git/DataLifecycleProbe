from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from conftest import FakeClock, make_contract, make_ctx

from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.errors import ExecutionError
from data_lifecycle_probe.steps.http import execute_http, execute_poll


def contract_for(step: dict) -> Contract:
    return Contract.model_validate(
        {
            "version": 1,
            "name": "x",
            "safety": {
                "allowed_hosts": ["localhost"],
                "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
            },
            "steps": [step],
        }
    )


def test_http_capture_errors_and_multipart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    step = {
        "id": "h",
        "type": "http",
        "request": {"method": "GET", "url": "http://localhost"},
        "expect_status": 200,
        "capture": {"value": "value"},
    }
    contract = contract_for(step)
    for response in (
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json={"other": 1}),
        httpx.Response(200, json={"value": {"x": 1}}),
        httpx.Response(200, json={"value": "long"}),
    ):
        ctx = make_ctx(tmp_path, httpx.MockTransport(lambda _request, r=response: r))
        if response.content == b'{"value":"long"}':
            monkeypatch.setattr("data_lifecycle_probe.steps.http.CAPTURE_MAX_CHARS", 2)
        with ctx.http, pytest.raises(ExecutionError):
            execute_http(contract.steps[0], ctx)

    fixture = tmp_path / "fixture.txt"
    fixture.write_bytes(b"fixture bytes")
    multipart_step = {
        "id": "upload",
        "type": "http",
        "request": {
            "method": "POST",
            "url": "http://localhost/upload",
            "multipart": {"file": "fixture.txt"},
            "headers": {"Authorization": "Bearer abc"},
        },
        "expect_status": 201,
    }
    multipart_contract = contract_for(multipart_step)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, content=b"secret-body")

    ctx = make_ctx(tmp_path, httpx.MockTransport(handler))
    ctx.redactor.add("secret-body")
    with ctx.http:
        result = execute_http(multipart_contract.steps[0], ctx)
    assert seen[0].headers["content-type"].startswith("multipart/form-data")
    assert b"fixture bytes" in seen[0].content
    assert "Bearer abc" not in str(result.evidence)
    assert "secret-body" not in str(result.evidence)


def test_poll_attempts_timeout_bound_and_final_capture(tmp_path: Path) -> None:
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            200,
            json={"status": "done" if attempts == 3 else "waiting", "id": str(attempts)},
        )

    step = {
        "id": "poll",
        "type": "poll",
        "request": {"method": "GET", "url": "http://localhost"},
        "until": {"json_path": "status", "equals": "done"},
        "interval_seconds": 0.2,
        "timeout_seconds": 1,
        "capture": {"final": "id"},
    }
    contract = contract_for(step)
    clock = FakeClock()
    ctx = make_ctx(tmp_path, httpx.MockTransport(handler), clock)
    with ctx.http:
        result = execute_poll(contract.steps[0], ctx)
    assert result.captured == {"final": "3"}
    assert attempts == 3
    assert clock.current <= 0.4
    assert result.evidence["attempts"] == 3

    timeout_step = dict(step)
    timeout_step["timeout_seconds"] = 0.1
    timeout_step["interval_seconds"] = 0.05
    timeout_contract = contract_for(timeout_step)
    timeout_ctx = make_ctx(
        tmp_path,
        httpx.MockTransport(lambda _request: httpx.Response(200, json={"status": "never"})),
        FakeClock(),
    )
    with timeout_ctx.http, pytest.raises(ExecutionError, match="attempts"):
        execute_poll(timeout_contract.steps[0], timeout_ctx)


def test_http_evidence_redacts_url_query_and_poll_handles_missing_path(
    tmp_path: Path,
) -> None:
    data = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
        },
        "variables": {"token": "secret-query"},
        "steps": [
            {
                "id": "h",
                "type": "http",
                "request": {
                    "method": "GET",
                    "url": "http://localhost/?token={{ token }}",
                },
                "expect_status": 200,
            }
        ],
    }
    contract = Contract.model_validate(data)
    ctx = make_ctx(
        tmp_path,
        httpx.MockTransport(lambda _request: httpx.Response(200, json={"ok": True})),
    )
    ctx.redactor.add("secret-query")
    ctx.scope.add_capture("token", "secret-query")
    with ctx.http:
        result = execute_http(contract.steps[0], ctx)
    assert "[REDACTED]" in result.evidence["url"]
    assert "secret-query" not in str(result.evidence)

    attempts = 0

    def poll_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            200,
            json={"state": "done"} if attempts == 2 else {"other": "waiting"},
        )

    poll_data = {
        **data,
        "variables": {},
        "steps": [
            {
                "id": "poll",
                "type": "poll",
                "request": {"method": "GET", "url": "http://localhost"},
                "until": {"json_path": "state", "equals": "done"},
                "interval_seconds": 0.1,
                "timeout_seconds": 1,
            }
        ],
    }
    poll_contract = Contract.model_validate(poll_data)
    ctx = make_ctx(
        tmp_path,
        httpx.MockTransport(poll_handler),
    )
    with ctx.http:
        result = execute_poll(poll_contract.steps[0], ctx)
    assert result.status == "passed"


def test_poll_unexpected_status_is_execution_error(tmp_path: Path) -> None:
    data = make_contract(
        steps=[
            {
                "id": "poll",
                "type": "poll",
                "request": {"method": "GET", "url": "http://localhost"},
                "until": {"json_path": "state", "equals": "done"},
            }
        ]
    )
    contract = Contract.model_validate(data)
    ctx = make_ctx(
        tmp_path,
        httpx.MockTransport(lambda _request: httpx.Response(500)),
    )
    with ctx.http, pytest.raises(ExecutionError):
        execute_poll(contract.steps[0], ctx)

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from data_lifecycle_probe.adapters.http_client import ProbeHttpClient
from data_lifecycle_probe.adapters.postgres import _json_value
from data_lifecycle_probe.config.loader import (
    load_contract,
    required_environment_variables,
)
from data_lifecycle_probe.config.models import Contract, VariableSpec
from data_lifecycle_probe.engine.jsonpath import Selection, select, validate_path
from data_lifecycle_probe.engine.redaction import Redactor, truncate
from data_lifecycle_probe.engine.variables import (
    Scope,
    Value,
    is_secret_variable,
    render,
    render_tree,
    resolve_variables,
)
from data_lifecycle_probe.errors import (
    ContractError,
    ExecutionError,
    SafetyRefusal,
    VariableError,
)
from data_lifecycle_probe.reporting.models import (
    AssertionResult,
    PreflightResult,
    StepResult,
    aggregate_status,
    exit_code_for,
)
from data_lifecycle_probe.safety.hosts import HostPolicy
from data_lifecycle_probe.steps.archive import inspect_zip


def test_variables_render_and_redact() -> None:
    contract = Contract.model_validate(
        {
            "version": 1,
            "name": "x",
            "safety": {
                "allowed_hosts": ["localhost"],
                "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
            },
            "variables": {
                "base": "${BASE}",
                "literal": 3,
                "public": {"value": "${BASE}", "secret": False},
                "explicit": {"value": "secret", "secret": True},
            },
            "steps": [
                {
                    "id": "s",
                    "type": "http",
                    "request": {"method": "GET", "url": "http://localhost"},
                    "expect_status": 200,
                }
            ],
        }
    )
    values = resolve_variables(contract, {"BASE": "secret"})
    assert values["base"] == Value("secret", True)
    assert values["public"] == Value("secret", False)
    scope = Scope(values, now=datetime(2025, 1, 1, tzinfo=UTC))
    assert render("{{ literal }}", scope) == 3
    assert render("x={{ literal }}", scope) == "x=3"
    with pytest.raises(VariableError):
        render("{{ missing }}", scope)
    assert render_tree({"x": ["{{ literal }}"]}, scope) == {"x": [3]}
    redactor = Redactor(["a", "abcdef"])
    assert redactor.redact_text("abcdef a https://u:p@example.test") == (
        "[REDACTED] [REDACTED] https://u:[REDACTED]@ex[REDACTED]mple.test"
    )
    assert redactor.redact_value({"x": "abcdef"}) == {"x": "[REDACTED]"}
    assert redactor.sensitive_header("Authorization")
    assert redactor.header_names(["z", "A"]) == ["A", "z"]
    assert truncate("abcdef", 3).endswith("…[truncated]")


def test_variables_missing_and_invalid_render() -> None:
    data = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {
                "url": "http://localhost/${NOPE}",
                "json_path": "ok",
                "equals": True,
            },
        },
        "variables": {"a": "${ONE}", "b": "${TWO}"},
        "steps": [
            {
                "id": "s",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost"},
                "expect_status": 200,
            }
        ],
    }
    contract = Contract.model_validate(data)
    with pytest.raises(VariableError, match="ONE, TWO"):
        resolve_variables(contract, {})
    scope = Scope({"none": Value(None, False)})
    with pytest.raises(VariableError):
        render("x{{ none }}", scope)
    with pytest.raises(VariableError):
        render("{{ a|upper }}", scope)


def test_variable_spec_default_secret_and_builtins() -> None:
    contract = Contract.model_validate(
        {
            "version": 1,
            "name": "x",
            "safety": {
                "allowed_hosts": ["localhost"],
                "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
            },
            "variables": {
                "implicit": {"value": "${TOKEN}"},
                "optout": {"value": "${TOKEN}", "secret": False},
                "literal": {"value": "literal", "secret": True},
            },
            "steps": [
                {
                    "id": "x",
                    "type": "http",
                    "request": {"method": "GET", "url": "http://localhost"},
                    "expect_status": 200,
                }
            ],
        }
    )
    values = resolve_variables(contract, {"TOKEN": "secret"})
    assert values["implicit"].secret
    assert not values["optout"].secret
    assert values["literal"].secret
    assert is_secret_variable(VariableSpec(value="${TOKEN}")) is True
    scope = Scope(values)
    assert scope.get("run_id").value
    assert scope.get("started_at").value


def test_jsonpath_and_hosts(private_resolver: object, public_resolver: object) -> None:
    assert select({"items": [{"id": 4}]}, "items.0.id") == Selection(True, 4)
    assert not select({"items": []}, "items.0").found
    assert not select(4, "x").found
    with pytest.raises(ValueError):
        validate_path("items.*")
    private = HostPolicy(["example.test", "127.0.0.1:8080"], private_resolver)  # type: ignore[arg-type]
    private.check_url("http://example.test:8080")
    private.check_url("http://127.0.0.1:8080")
    with pytest.raises(SafetyRefusal):
        private.check_url("http://other.test")
    public = HostPolicy(["example.test"], public_resolver)  # type: ignore[arg-type]
    with pytest.raises(SafetyRefusal):
        public.check_url("http://example.test")
    with pytest.raises(SafetyRefusal):
        private.check_url("ftp://example.test")


def test_loader_semantics(tmp_path: Path) -> None:
    data = {
        "version": 1,
        "name": "valid",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {
                "url": "http://localhost/${ENV}",
                "json_path": "ok",
                "equals": True,
            },
        },
        "variables": {"url": "${BASE}"},
        "steps": [
            {
                "id": "get",
                "type": "http",
                "request": {"method": "GET", "url": "{{ url }}"},
                "expect_status": [200, 201],
            }
        ],
    }
    path = tmp_path / "c.yml"
    import yaml

    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    contract = load_contract(path)
    assert contract.name == "valid"
    assert required_environment_variables(contract) == ["BASE", "ENV"]
    data["steps"][0]["unknown"] = True
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ContractError, match="steps.0.unknown"):
        load_contract(path)


def test_http_client_redirects_limits_and_download(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.url.path == "/start":
            return httpx.Response(303, headers={"location": "/done"})
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    policy = HostPolicy(["localhost"], lambda _host: ["127.0.0.1"])
    with ProbeHttpClient(policy, Redactor(), transport) as client:
        response = client.request("POST", "http://localhost/start", expect_status=[200], timeout=1)
        assert client.json(response) == {"ok": True}
        assert calls == [("POST", "http://localhost/start"), ("GET", "http://localhost/done")]

    def too_big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"12345")

    with (
        ProbeHttpClient(policy, Redactor(), httpx.MockTransport(too_big)) as client,
        pytest.raises(ExecutionError),
    ):
        client.request("GET", "http://localhost", expect_status=[200], timeout=1, max_bytes=4)

    target = tmp_path / "out.bin"
    payload = b"file data"
    with ProbeHttpClient(
        policy,
        Redactor(),
        httpx.MockTransport(lambda _request: httpx.Response(200, content=payload)),
    ) as client:
        info = client.stream_to_file(
            "GET",
            "http://localhost/file",
            headers=None,
            expect_status=[200],
            timeout=1,
            path=target,
            max_bytes=100,
        )
    assert target.read_bytes() == payload
    assert info.sha256 == hashlib.sha256(payload).hexdigest()


def test_archive_inventory(tmp_path: Path) -> None:
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("profile.json", json.dumps({"email": "x"}))
        archive.writestr("nested/item.txt", "ok")
    inventory = inspect_zip(path)
    assert inventory.entries == ["profile.json", "nested/item.txt"]
    assert inventory.total_uncompressed > 0
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not zip")
    with pytest.raises(ExecutionError, match="malformed"):
        inspect_zip(bad)


def test_postgres_conversion_and_reports() -> None:
    assert _json_value(Decimal("2")) == 2
    assert _json_value(datetime(2025, 1, 1)) == "2025-01-01 00:00:00"
    preflight = PreflightResult(status="passed", checks=[])
    failed = StepResult(
        id="x",
        type="http",
        status="failed",
        assertions=[AssertionResult(id="x:a", description="a", status="failed")],
    )
    assert aggregate_status(preflight, [failed]) == "failed"
    assert exit_code_for("passed") == 0
    assert exit_code_for("failed") == 1
    assert exit_code_for("error") == 2

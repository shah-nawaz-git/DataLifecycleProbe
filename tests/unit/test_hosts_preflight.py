from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from conftest import make_contract, make_ctx

from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.errors import ContractError, SafetyRefusal
from data_lifecycle_probe.safety.hosts import HostPolicy, parse_allowed_host
from data_lifecycle_probe.safety.preflight import run_preflight


def test_parse_allowed_hosts_and_resolution_failures() -> None:
    assert parse_allowed_host("localhost") == ("localhost", None)
    assert parse_allowed_host("localhost:8080") == ("localhost", 8080)
    with pytest.raises(ContractError):
        parse_allowed_host("host:99999")
    with pytest.raises(SafetyRefusal):
        HostPolicy(["example.test"], lambda _host: []).check_url("http://example.test")
    with pytest.raises(SafetyRefusal):
        HostPolicy(["example.test"], lambda _host: ["127.0.0.1", "93.184.216.34"]).check_url(
            "http://example.test"
        )
    with pytest.raises(SafetyRefusal):
        HostPolicy(["93.184.216.34"]).check_url("http://93.184.216.34")
    HostPolicy(["127.0.0.1"]).check_url("http://127.0.0.1")
    HostPolicy(["::ffff:127.0.0.1"]).check_host("::ffff:127.0.0.1")


def test_preflight_marker_variants(tmp_path: Path) -> None:
    contract = Contract.model_validate(make_contract())
    for response in (
        httpx.Response(200, json={"environment": "wrong"}),
        httpx.Response(200, content=b"not-json"),
        httpx.Response(404, json={"environment": "test"}),
    ):
        ctx = make_ctx(tmp_path, httpx.MockTransport(lambda _request, r=response: r))
        with ctx.http:
            result = run_preflight(contract, ctx.scope, ctx.http, ctx.policy, ctx.redactor)
        assert result.status == "safety_refused"
        assert result.checks[0].message == "1 allowed host entries"


def test_preflight_does_not_resolve_unused_allowlist_entries(tmp_path: Path) -> None:
    data = make_contract()
    data["safety"]["allowed_hosts"] = ["localhost", "unused.invalid"]
    contract = Contract.model_validate(data)
    ctx = make_ctx(
        tmp_path,
        httpx.MockTransport(lambda _request: httpx.Response(200, json={"environment": "test"})),
    )
    with ctx.http:
        result = run_preflight(contract, ctx.scope, ctx.http, ctx.policy, ctx.redactor)
    assert result.status == "passed"


def test_preflight_missing_path_and_network_error_are_refusals(tmp_path: Path) -> None:
    data = make_contract()
    data["safety"]["environment_check"]["json_path"] = "missing"
    contract = Contract.model_validate(data)
    ctx = make_ctx(
        tmp_path,
        httpx.MockTransport(lambda _request: httpx.Response(200, json={"environment": "test"})),
    )
    with ctx.http:
        result = run_preflight(contract, ctx.scope, ctx.http, ctx.policy, ctx.redactor)
    assert result.status == "safety_refused"

    def network_error(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network-secret")

    ctx = make_ctx(tmp_path, httpx.MockTransport(network_error))
    ctx.redactor.add("network-secret")
    with ctx.http:
        result = run_preflight(contract, ctx.scope, ctx.http, ctx.policy, ctx.redactor)
    assert result.status == "safety_refused"
    assert "network-secret" not in result.checks[-1].message

from __future__ import annotations

from data_lifecycle_probe.adapters.http_client import ProbeHttpClient
from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.engine.jsonpath import select
from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.engine.variables import Scope, render_str
from data_lifecycle_probe.errors import ContractError, SafetyRefusal
from data_lifecycle_probe.reporting.models import PreflightCheck, PreflightResult
from data_lifecycle_probe.safety.hosts import HostPolicy, parse_allowed_host


def run_preflight(
    contract: Contract,
    scope: Scope,
    http: ProbeHttpClient,
    policy: HostPolicy,
    redactor: Redactor,
) -> PreflightResult:
    checks: list[PreflightCheck] = []
    try:
        for entry in contract.safety.allowed_hosts:
            parse_allowed_host(entry)
        checks.append(
            PreflightCheck(
                name="allowed_hosts",
                status="passed",
                message=f"{len(contract.safety.allowed_hosts)} allowed host entries",
            )
        )
    except ContractError as exc:
        checks.append(
            PreflightCheck(
                name="allowed_hosts",
                status="safety_refused",
                message=redactor.redact_text(str(exc)),
            )
        )
        return PreflightResult(status="safety_refused", checks=checks)
    try:
        url = render_str(contract.safety.environment_check.url, scope)
        response = http.request("GET", url, expect_status=[200], timeout=30)
        body = http.json(response)
        selected = select(body, contract.safety.environment_check.json_path)
        if not selected.found or selected.value != contract.safety.environment_check.equals:
            raise SafetyRefusal("environment marker did not match")
        checks.append(
            PreflightCheck(
                name="environment_marker",
                status="passed",
                message="environment marker matched",
            )
        )
    except SafetyRefusal as exc:
        checks.append(
            PreflightCheck(
                name="environment_marker",
                status="safety_refused",
                message=redactor.redact_text(str(exc)),
            )
        )
        return PreflightResult(status="safety_refused", checks=checks)
    except Exception as exc:
        checks.append(
            PreflightCheck(
                name="environment_marker",
                status="safety_refused",
                message=redactor.redact_text(f"{type(exc).__name__}: {exc}"),
            )
        )
        return PreflightResult(status="safety_refused", checks=checks)
    return PreflightResult(status="passed", checks=checks)

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from data_lifecycle_probe.adapters.http_client import ProbeHttpClient, ProbeResponse
from data_lifecycle_probe.config.models import HttpStep, PollStep
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.jsonpath import select
from data_lifecycle_probe.engine.limits import (
    CAPTURE_MAX_CHARS,
    EVIDENCE_BODY_EXCERPT_CHARS,
    MULTIPART_MAX_BYTES,
)
from data_lifecycle_probe.engine.redaction import Redactor, truncate
from data_lifecycle_probe.engine.variables import Scope, render_str, render_tree
from data_lifecycle_probe.errors import ExecutionError
from data_lifecycle_probe.reporting.models import StepResult


def execute_http(step: HttpStep, ctx: StepContext) -> StepResult:
    request = step.request
    url = render_str(request.url, ctx.scope)
    headers = render_tree(request.headers, ctx.scope) if request.headers else None
    body = render_tree(request.json_body, ctx.scope) if request.json_body is not None else None
    form = render_tree(request.form, ctx.scope) if request.form is not None else None
    files = _multipart(request.multipart, ctx)
    response = ctx.http.request(
        request.method,
        url,
        headers=headers,
        json=body,
        data=form,
        files=files,
        expect_status=_statuses(step.expect_status),
        timeout=step.timeout_seconds,
    )
    evidence = _http_evidence(response, request.method, url, ctx.redactor, headers)
    captured = _captures(step.capture, response, ctx.scope, ctx.redactor, ctx.http)
    return StepResult(
        id=step.id, type=step.type, status="passed", evidence=evidence, captured=captured
    )


def execute_poll(step: PollStep, ctx: StepContext) -> StepResult:
    request = step.request
    url = render_str(request.url, ctx.scope)
    headers = render_tree(request.headers, ctx.scope) if request.headers else None
    start = ctx.clock.monotonic()
    deadline = start + step.timeout_seconds
    max_attempts = math.ceil(step.timeout_seconds / step.interval_seconds) + 1
    attempts = 0
    last_observed: Any = None
    response: ProbeResponse | None = None
    body: Any = None
    while attempts < max_attempts:
        attempts += 1
        response = ctx.http.request(
            request.method,
            url,
            headers=headers,
            expect_status=_statuses(step.expect_status),
            timeout=step.timeout_seconds,
        )
        body = ctx.http.json(response)
        selected = select(body, step.until.json_path)
        last_observed = selected.value if selected.found else None
        if selected.found and selected.value == step.until.equals:
            captured = _captures_from_body(step.capture, body, ctx.scope, ctx.redactor)
            return StepResult(
                id=step.id,
                type=step.type,
                status="passed",
                evidence={
                    "attempts": attempts,
                    "elapsed_seconds": round(ctx.clock.monotonic() - start, 3),
                    "last_observed": ctx.redactor.redact_value(last_observed),
                    "url": ctx.redactor.redact_text(url),
                    "status_code": response.status_code,
                },
                captured=captured,
            )
        now = ctx.clock.monotonic()
        if now >= deadline:
            break
        ctx.clock.sleep(min(step.interval_seconds, deadline - now))
    raise ExecutionError(
        f"poll timed out after {attempts} attempts; last observed value: "
        f"{ctx.redactor.redact_text(str(last_observed))}"
    )


def _statuses(value: int | list[int]) -> list[int]:
    return value if isinstance(value, list) else [value]


def _multipart(
    fields: dict[str, str] | None, ctx: StepContext
) -> dict[str, tuple[str, bytes]] | None:
    if not fields:
        return None
    result: dict[str, tuple[str, bytes]] = {}
    for field, relative in fields.items():
        path = Path(relative)
        if path.is_absolute():
            raise ExecutionError("multipart absolute path rejected")
        target = ctx.contract_dir / path
        checked = target.resolve()
        if not checked.is_file() or checked.stat().st_size > MULTIPART_MAX_BYTES:
            raise ExecutionError(f"multipart file invalid: {relative}")
        result[field] = (target.name, checked.read_bytes())
    return result


def _http_evidence(
    response: ProbeResponse,
    method: str,
    url: str,
    redactor: Redactor,
    request_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    excerpt = truncate(response.body.decode("utf-8", errors="replace"), EVIDENCE_BODY_EXCERPT_CHARS)
    return {
        "method": method,
        "url": redactor.redact_text(url),
        "request_header_names": redactor.header_names(request_headers or {}),
        "status_code": response.status_code,
        "response_header_names": redactor.header_names(response.headers),
        "response_bytes": len(response.body),
        "body_excerpt": redactor.redact_text(excerpt),
        "redirects": response.redirects,
    }


def _captures(
    capture: dict[str, str] | None,
    response: ProbeResponse,
    scope: Scope,
    redactor: Redactor,
    client: ProbeHttpClient,
) -> dict[str, str]:
    if not capture:
        return {}
    return _captures_from_body(capture, client.json(response), scope, redactor)


def _captures_from_body(
    capture: dict[str, str] | None, body: Any, scope: Scope, redactor: Redactor
) -> dict[str, str]:
    if not capture:
        return {}
    captured: dict[str, str] = {}
    for name, path in capture.items():
        selected = select(body, path)
        if not selected.found:
            raise ExecutionError(f"capture path not found: {path}")
        value = selected.value
        if not isinstance(value, (str, int, float, bool)) or value is None:
            raise ExecutionError("captured value must be a scalar")
        text = str(value)
        if len(text) > CAPTURE_MAX_CHARS:
            raise ExecutionError("captured value exceeds size limit")
        captured[name] = redactor.redact_text(text)
        scope.add_capture(name, value)
    return captured

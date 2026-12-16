from __future__ import annotations

import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

from data_lifecycle_probe.adapters.http_client import ProbeHttpClient
from data_lifecycle_probe.adapters.postgres import PostgresAdapter
from data_lifecycle_probe.adapters.s3 import S3Adapter
from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.engine.clock import Clock, SystemClock
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.limits import ERROR_MESSAGE_CHARS
from data_lifecycle_probe.engine.redaction import Redactor, truncate
from data_lifecycle_probe.engine.variables import Scope, render_str, resolve_variables
from data_lifecycle_probe.errors import (
    ContractError,
    ExecutionError,
    SafetyRefusal,
    UnexpectedStatusError,
    VariableError,
)
from data_lifecycle_probe.reporting.models import (
    ContractInfo,
    ErrorInfo,
    Report,
    StepResult,
    Summary,
    TargetInfo,
    ToolInfo,
    aggregate_status,
)
from data_lifecycle_probe.safety.hosts import HostPolicy
from data_lifecycle_probe.safety.preflight import run_preflight
from data_lifecycle_probe.steps.archive import execute_archive
from data_lifecycle_probe.steps.download import execute_download
from data_lifecycle_probe.steps.http import execute_http, execute_poll
from data_lifecycle_probe.steps.postgres import execute_postgres
from data_lifecycle_probe.steps.s3 import execute_s3


class Runner:
    def __init__(
        self,
        contract: Contract,
        contract_path: Path,
        output: Path,
        environ: dict[str, str],
        *,
        transport: Any = None,
        clock: Clock | None = None,
        postgres: PostgresAdapter | None = None,
        s3: S3Adapter | None = None,
    ) -> None:
        self.contract = contract
        self.contract_path = contract_path
        self.output = output
        self.environ = environ
        self.transport = transport
        self.clock = clock or SystemClock()
        self.postgres = postgres
        self.s3 = s3

    def run(self) -> Report:
        started = self.clock.now()
        run_id = f"{started:%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"
        run_dir = self.output / run_id
        artifacts_dir = run_dir / "artifacts"
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        values = resolve_variables(self.contract, self.environ)
        scope = Scope(values, now=started, run_id=run_id)
        redactor = Redactor(scope.secret_values())
        policy = HostPolicy(self.contract.safety.allowed_hosts)
        http = ProbeHttpClient(policy, redactor, self.transport)
        ctx = StepContext(
            scope,
            redactor,
            http,
            self.clock,
            policy,
            artifacts_dir,
            self.contract_path.parent,
            self.postgres or PostgresAdapter(redactor),
            self.s3 or S3Adapter(redactor),
            {},
        )
        with http:
            report_preflight = run_preflight(self.contract, scope, http, policy, redactor)
            if report_preflight.status != "passed":
                steps = [
                    StepResult(
                        id=step.id,
                        type=step.type,
                        status="skipped",
                        evidence={
                            "reason": (f"preflight ended with status {report_preflight.status}")
                        },
                    )
                    for step in self.contract.steps
                ]
            else:
                steps = self._execute_steps(ctx)
        finished = self.clock.now()
        status = aggregate_status(report_preflight, steps)
        return Report(
            tool=ToolInfo(),
            contract=ContractInfo(
                name=self.contract.name,
                version=self.contract.version,
                file_name=self.contract_path.name,
            ),
            run_id=run_id,
            started_at=started,
            finished_at=finished,
            duration_ms=max(0, int((finished - started).total_seconds() * 1000)),
            target=TargetInfo(
                allowed_hosts=self.contract.safety.allowed_hosts,
                environment_check_url=redactor.redact_text(
                    render_str(self.contract.safety.environment_check.url, scope)
                ),
                environment_check_path=self.contract.safety.environment_check.json_path,
                environment_check_expected=self.contract.safety.environment_check.equals,
            ),
            status=status,
            preflight=report_preflight,
            summary=_summary(steps),
            steps=steps,
            artifacts=list(ctx.artifacts.values()),
        )

    def _execute_steps(self, ctx: StepContext) -> list[StepResult]:
        dispatch: dict[str, Callable[..., StepResult]] = {
            "http": execute_http,
            "poll": execute_poll,
            "download": execute_download,
            "archive_assert": execute_archive,
            "postgres_assert": execute_postgres,
            "s3_object_assert": execute_s3,
        }
        results: list[StepResult] = []
        stopped_by: StepResult | None = None
        for step in self.contract.steps:
            if stopped_by:
                results.append(
                    StepResult(
                        id=step.id,
                        type=step.type,
                        status="skipped",
                        evidence={
                            "reason": (
                                f"previous step {stopped_by.id} ended with status "
                                f"{stopped_by.status}"
                            )
                        },
                    )
                )
                continue
            before = dict(ctx.scope.values)
            start = ctx.clock.now()
            try:
                result = dispatch[step.type](step, ctx)
            except (SafetyRefusal, ExecutionError, VariableError, ContractError) as exc:
                kind = (
                    "safety"
                    if isinstance(exc, SafetyRefusal)
                    else (
                        "configuration"
                        if isinstance(exc, (VariableError, ContractError))
                        else "execution"
                    )
                )
                result = StepResult(
                    id=step.id,
                    type=step.type,
                    status="safety_refused" if kind == "safety" else "error",
                    evidence=(
                        {
                            "status_code": exc.status_code,
                            "body_excerpt": exc.excerpt,
                        }
                        if isinstance(exc, UnexpectedStatusError)
                        else {}
                    ),
                    error=ErrorInfo(
                        kind=cast(Literal["configuration", "safety", "execution"], kind),
                        message=_safe_error(exc, ctx.redactor),
                    ),
                )
            except Exception as exc:
                result = StepResult(
                    id=step.id,
                    type=step.type,
                    status="error",
                    error=ErrorInfo(
                        kind="execution",
                        message=_safe_error_text(type(exc).__name__, str(exc), ctx.redactor),
                    ),
                )
            if result.status != "passed":
                ctx.scope.values = before
            finished = ctx.clock.now()
            result.started_at = start
            result.finished_at = finished
            result.duration_ms = max(0, int((finished - start).total_seconds() * 1000))
            results.append(result)
            if result.status in {"error", "safety_refused"}:
                stopped_by = result
        return results


def _safe_error(exc: Exception, redactor: Redactor) -> str:
    return _safe_error_text(type(exc).__name__, str(exc), redactor)


def _safe_error_text(kind: str, message: str, redactor: Redactor) -> str:
    return truncate(f"{kind}: {redactor.redact_text(message)}", ERROR_MESSAGE_CHARS)


def _summary(steps: list[StepResult]) -> Summary:
    statuses = {
        name: sum(step.status == name for step in steps)
        for name in ("passed", "failed", "error", "skipped", "safety_refused")
    }
    assertions = [assertion for step in steps for assertion in step.assertions]
    return Summary(
        steps_total=len(steps),
        steps_passed=statuses["passed"],
        steps_failed=statuses["failed"],
        steps_error=statuses["error"],
        steps_skipped=statuses["skipped"],
        steps_safety_refused=statuses["safety_refused"],
        assertions_total=len(assertions),
        assertions_passed=sum(item.status == "passed" for item in assertions),
        assertions_failed=sum(item.status == "failed" for item in assertions),
        assertions_error=sum(item.status == "error" for item in assertions),
    )

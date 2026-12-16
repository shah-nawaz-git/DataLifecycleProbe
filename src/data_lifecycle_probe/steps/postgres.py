from __future__ import annotations

from typing import Any, cast

from sqlalchemy.engine import make_url

from data_lifecycle_probe.config.models import PostgresAssertStep
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.jsonpath import select
from data_lifecycle_probe.engine.limits import EVIDENCE_CELL_CHARS, EVIDENCE_MAX_ROWS
from data_lifecycle_probe.engine.redaction import truncate
from data_lifecycle_probe.engine.variables import render, render_str
from data_lifecycle_probe.errors import ExecutionError
from data_lifecycle_probe.reporting.models import AssertionResult, JsonValue, StepResult


def execute_postgres(step: PostgresAssertStep, ctx: StepContext) -> StepResult:
    connection = render_str(step.connection, ctx.scope)
    try:
        parsed = make_url(connection)
    except Exception as exc:
        raise ExecutionError("invalid PostgreSQL connection URL") from exc
    ctx.redactor.add(connection)
    if parsed.password:
        ctx.redactor.add(parsed.password)
    if not parsed.host:
        raise ExecutionError("invalid PostgreSQL connection URL")
    ctx.policy.check_host(parsed.host, parsed.port)
    parameters = {
        name: render(value, ctx.scope) if isinstance(value, str) else value
        for name, value in step.parameters.items()
    }
    query_result = ctx.postgres.fetch_rows(connection, step.query, parameters, step.max_rows)
    selected = select(query_result.rows, step.expect.path)
    expected = (
        render(step.expect.equals, ctx.scope)
        if isinstance(step.expect.equals, str)
        else step.expect.equals
    )
    passed = selected.found and selected.value == expected
    assertion = AssertionResult(
        id=f"{step.id}:expect",
        description=f"query result contains {step.expect.path}",
        status="passed" if passed else "failed",
        expected=expected,
        actual=selected.value if selected.found else None,
        message=None
        if passed
        else "path not found in result rows"
        if not selected.found
        else "value mismatch",
    )
    return StepResult(
        id=step.id,
        type=step.type,
        status="passed" if passed else "failed",
        assertions=[assertion],
        evidence={
            "host": parsed.host,
            "database": parsed.database,
            "row_count": len(query_result.rows),
            "truncated": query_result.truncated,
            "rows": ctx.redactor.redact_value(
                _truncate_rows(query_result.rows[:EVIDENCE_MAX_ROWS])
            ),
            "query": step.query,
            "parameter_names": cast(list[JsonValue], sorted(parameters)),
        },
    )


def _truncate_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {key: truncate(str(value), EVIDENCE_CELL_CHARS) for key, value in row.items()}
        for row in rows
    ]

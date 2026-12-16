from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from data_lifecycle_probe.engine.limits import POSTGRES_STATEMENT_TIMEOUT_MS
from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.errors import ContractError, ExecutionError


@dataclass(frozen=True)
class QueryResult:
    rows: list[dict[str, Any]]
    truncated: bool


class PostgresAdapter:
    def __init__(self, redactor: Redactor | None = None) -> None:
        self.redactor = redactor or Redactor()

    def fetch_rows(
        self,
        connection_url: str,
        query: str,
        parameters: dict[str, Any],
        max_rows: int,
    ) -> QueryResult:
        if ";" in query or not query.lstrip().upper().startswith(("SELECT", "WITH")):
            raise ContractError("only SELECT/WITH queries without semicolons are allowed")
        try:
            parsed = make_url(connection_url)
        except Exception as exc:
            raise ExecutionError("invalid PostgreSQL connection URL") from exc
        if not parsed.drivername or not parsed.host:
            raise ExecutionError("invalid PostgreSQL connection URL")
        if parsed.drivername not in {"postgresql", "postgresql+psycopg"}:
            raise ExecutionError("only PostgreSQL connections are supported")
        forced = parsed.set(drivername="postgresql+psycopg")
        engine = create_engine(
            forced,
            poolclass=NullPool,
            connect_args={
                "options": (
                    f"-c statement_timeout={POSTGRES_STATEMENT_TIMEOUT_MS} "
                    "-c default_transaction_read_only=on"
                )
            },
        )
        try:
            with engine.connect() as conn, conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                result = conn.execute(text(query), parameters)
                rows = [
                    {key: _json_value(value) for key, value in row.items()}
                    for row in result.mappings().fetchmany(max_rows + 1)
                ]
                return QueryResult(rows[:max_rows], len(rows) > max_rows)
        except SQLAlchemyError as exc:
            raise ExecutionError(self.redactor.redact_text(str(exc))) from exc
        finally:
            engine.dispose()


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date, UUID)):
        return str(value)
    if isinstance(value, (bytes, memoryview)):
        return f"<{len(value)} bytes>"
    return value

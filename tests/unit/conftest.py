from __future__ import annotations

import zipfile
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest

from data_lifecycle_probe.adapters.http_client import ProbeHttpClient
from data_lifecycle_probe.adapters.postgres import QueryResult
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.engine.variables import Scope
from data_lifecycle_probe.safety.hosts import HostPolicy


class FakeClock:
    def __init__(self) -> None:
        self.current = 0.0
        self.started = datetime(2025, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.current += seconds

    def now(self) -> datetime:
        return self.started


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


def make_contract(**overrides: Any) -> dict[str, Any]:
    contract: dict[str, Any] = {
        "version": 1,
        "name": "test-contract",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {
                "url": "http://localhost/health",
                "json_path": "environment",
                "equals": "test",
            },
        },
        "variables": {},
        "steps": [
            {
                "id": "check",
                "type": "http",
                "request": {"method": "GET", "url": "http://localhost/health"},
                "expect_status": 200,
            }
        ],
    }
    for key, value in overrides.items():
        contract[key] = value
    return contract


def write_contract(tmp_path: Path, data: dict[str, Any]) -> Path:
    import yaml

    path = tmp_path / "contract.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


@pytest.fixture
def private_resolver() -> Any:
    return lambda _host: ["127.0.0.1"]


@pytest.fixture
def public_resolver() -> Any:
    return lambda _host: ["93.184.216.34"]


class FakePostgres:
    def __init__(self, rows: list[dict[str, Any]] | None = None, truncated: bool = False) -> None:
        self.rows = rows or [{"count": 0}]
        self.truncated = truncated
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def fetch_rows(
        self, connection: str, query: str, parameters: dict[str, Any], max_rows: int
    ) -> QueryResult:
        self.calls.append((query, parameters))
        return QueryResult(self.rows, self.truncated)


class FakeS3:
    def __init__(self, value: bool = False, error: Exception | None = None) -> None:
        self.value = value
        self.error = error
        self.calls: list[tuple[Any, ...]] = []

    def object_exists(self, *args: Any) -> bool:
        self.calls.append(args)
        if self.error:
            raise self.error
        return self.value


def make_ctx(
    tmp_path: Path,
    transport: httpx.BaseTransport,
    clock: Any | None = None,
    *,
    postgres: Any | None = None,
    s3: Any | None = None,
) -> StepContext:
    redactor = Redactor()
    policy = HostPolicy(["localhost"], lambda _host: ["127.0.0.1"])
    return StepContext(
        Scope({}, now=datetime(2025, 1, 1, tzinfo=UTC)),
        redactor,
        ProbeHttpClient(policy, redactor, transport),
        clock or FakeClock(),
        policy,
        tmp_path / "artifacts",
        tmp_path,
        postgres or FakePostgres(),
        s3 or FakeS3(),
        {},
    )


def build_zip(entries: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return output.getvalue()

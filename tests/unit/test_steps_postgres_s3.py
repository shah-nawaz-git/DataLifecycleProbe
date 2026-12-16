from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from conftest import FakePostgres, FakeS3, make_ctx

from data_lifecycle_probe.adapters.postgres import QueryResult, _json_value
from data_lifecycle_probe.adapters.s3 import S3Adapter
from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.engine.runner import Runner
from data_lifecycle_probe.errors import ContractError, ExecutionError
from data_lifecycle_probe.steps.postgres import execute_postgres


def test_postgres_json_value_conversions_and_query_guards() -> None:
    assert _json_value(Decimal("2")) == 2
    assert _json_value(Decimal("2.5")) == 2.5
    assert _json_value(datetime(2025, 1, 1)).startswith("2025")
    assert _json_value(date(2025, 1, 1)) == "2025-01-01"
    assert _json_value(UUID(int=0)) == "00000000-0000-0000-0000-000000000000"
    assert _json_value(b"abc") == "<3 bytes>"
    assert _json_value(memoryview(b"abc")) == "<3 bytes>"
    assert _json_value("x") == "x"
    assert QueryResult([], False).rows == []
    adapter = __import__(
        "data_lifecycle_probe.adapters.postgres", fromlist=["PostgresAdapter"]
    ).PostgresAdapter()
    with pytest.raises(ContractError):
        adapter.fetch_rows("postgresql://localhost/db", "SELECT 1;", {}, 1)
    with pytest.raises(ContractError):
        adapter.fetch_rows("postgresql://localhost/db", "UPDATE x", {}, 1)
    with pytest.raises(ExecutionError):
        adapter.fetch_rows("mysql://localhost/db", "SELECT 1", {}, 1)
    with pytest.raises(ExecutionError):
        adapter.fetch_rows("not a url", "SELECT 1", {}, 1)


def test_s3_error_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    from botocore.exceptions import ClientError, EndpointConnectionError

    class Stub:
        def __init__(self, error: Exception | None = None) -> None:
            self.error = error
            self.calls: list[str] = []

        def __getattr__(self, name: str):
            self.calls.append(name)
            if name != "head_object":
                raise AssertionError(name)

            def head_object(**_kwargs: object) -> None:
                if self.error:
                    raise self.error

            return head_object

    for code, expected in [("404", False), ("NoSuchKey", False)]:
        stub = Stub(ClientError({"Error": {"Code": code}}, "HeadObject"))
        monkeypatch.setattr(
            "data_lifecycle_probe.adapters.s3.boto3.client",
            lambda *_a, _stub=stub, **_k: _stub,
        )
        assert (
            S3Adapter().object_exists("http://localhost", "a", "s", "us-east-1", "b", "k")
            is expected
        )
        assert stub.calls == ["head_object"]
    for error in (
        ClientError({"Error": {"Code": "403"}}, "HeadObject"),
        ClientError({"Error": {"Code": "500"}}, "HeadObject"),
        EndpointConnectionError(endpoint_url="http://localhost"),
    ):
        stub = Stub(error)
        monkeypatch.setattr(
            "data_lifecycle_probe.adapters.s3.boto3.client",
            lambda *_a, _stub=stub, **_k: _stub,
        )
        with pytest.raises(ExecutionError):
            S3Adapter().object_exists("http://localhost", "a", "s", "us-east-1", "b", "k")


def test_postgres_step_path_mismatch_and_connection_redaction(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = {
        "version": 1,
        "name": "x",
        "safety": {
            "allowed_hosts": ["localhost"],
            "environment_check": {"url": "http://localhost", "json_path": "ok", "equals": True},
        },
        "steps": [
            {
                "id": "query",
                "type": "postgres_assert",
                "connection": "postgresql://user:p%40ss@localhost/db",
                "query": "SELECT count",
                "expect": {"path": "0.count", "equals": 1},
            }
        ],
    }
    contract = Contract.model_validate(base)
    context = make_ctx(
        tmp_path,
        httpx.MockTransport(lambda _request: httpx.Response(200)),
        postgres=FakePostgres([{"other": 2}]),
    )
    result = execute_postgres(contract.steps[0], context)
    assert result.status == "failed"
    assert result.assertions[0].message == "path not found in result rows"
    context = make_ctx(
        tmp_path,
        httpx.MockTransport(lambda _request: httpx.Response(200)),
        postgres=FakePostgres([{"count": 2}]),
    )
    result = execute_postgres(contract.steps[0], context)
    assert result.assertions[0].expected == 1
    assert result.assertions[0].actual == 2

    class RaisingPostgres:
        def fetch_rows(self, connection, query, parameters, max_rows):
            raise ExecutionError(f"failed connecting to {connection}")

    import data_lifecycle_probe.engine.runner as runner_module
    from data_lifecycle_probe.reporting.models import PreflightResult

    monkeypatch.setattr(
        runner_module,
        "run_preflight",
        lambda *_args: PreflightResult(status="passed", checks=[]),
    )
    report = Runner(
        contract,
        tmp_path / "contract.yml",
        tmp_path,
        {},
        postgres=RaisingPostgres(),
    ).run()
    serialized = str(report.model_dump())
    assert "p%40ss" not in serialized
    assert "p@ss" not in serialized


def test_s3_step_error_and_endpoint_safety(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    import data_lifecycle_probe.engine.runner as runner_module
    from data_lifecycle_probe.reporting.models import PreflightResult

    def contract(endpoint: str) -> Contract:
        return Contract.model_validate(
            {
                "version": 1,
                "name": "x",
                "safety": {
                    "allowed_hosts": ["localhost"],
                    "environment_check": {
                        "url": "http://localhost",
                        "json_path": "ok",
                        "equals": True,
                    },
                },
                "steps": [
                    {
                        "id": "object",
                        "type": "s3_object_assert",
                        "endpoint_url": endpoint,
                        "access_key": "a",
                        "secret_key": "secret",
                        "bucket": "b",
                        "key": "k",
                        "exists": False,
                    },
                    {
                        "id": "later",
                        "type": "http",
                        "request": {"method": "GET", "url": "http://localhost"},
                        "expect_status": 200,
                    },
                ],
            }
        )

    monkeypatch.setattr(
        runner_module,
        "run_preflight",
        lambda *_args: PreflightResult(status="passed", checks=[]),
    )
    error_report = Runner(
        contract("http://localhost"),
        tmp_path / "contract.yml",
        tmp_path,
        {},
        transport=httpx.MockTransport(lambda _request: httpx.Response(200)),
        s3=FakeS3(error=ExecutionError("adapter failed")),
    ).run()
    assert error_report.steps[0].status == "error"
    assert error_report.steps[1].status == "skipped"
    safety_report = Runner(
        contract("http://other.invalid"),
        tmp_path / "contract.yml",
        tmp_path,
        {},
        transport=httpx.MockTransport(lambda _request: httpx.Response(200)),
        s3=FakeS3(),
    ).run()
    assert safety_report.steps[0].status == "safety_refused"
    assert safety_report.steps[1].status == "skipped"

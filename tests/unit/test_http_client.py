from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from data_lifecycle_probe.adapters.http_client import ProbeHttpClient
from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.errors import ExecutionError, UnexpectedStatusError
from data_lifecycle_probe.safety.hosts import HostPolicy


def policy() -> HostPolicy:
    return HostPolicy(["localhost"], lambda _host: ["127.0.0.1"])


def test_redirect_limits_methods_and_transport_errors(tmp_path: Path) -> None:
    count = 0

    def many(request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return httpx.Response(302, headers={"location": f"/{count}"})

    with (
        ProbeHttpClient(policy(), Redactor(), httpx.MockTransport(many)) as client,
        pytest.raises(ExecutionError, match="redirect"),
    ):
        client.request("GET", "http://localhost", expect_status=[200], timeout=1)

    observed: list[tuple[str, bytes]] = []

    def preserve(request: httpx.Request) -> httpx.Response:
        observed.append((request.method, request.content))
        return (
            httpx.Response(307, headers={"location": "/next"})
            if len(observed) == 1
            else httpx.Response(200)
        )

    with ProbeHttpClient(policy(), Redactor(), httpx.MockTransport(preserve)) as client:
        client.request("POST", "http://localhost", json={"x": 1}, expect_status=[200], timeout=1)
    assert observed[1][0] == "POST"
    assert b'"x":1' in observed[1][1]

    def transport_error(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    with (
        ProbeHttpClient(policy(), Redactor(), httpx.MockTransport(transport_error)) as client,
        pytest.raises(ExecutionError),
    ):
        client.request("GET", "http://localhost", expect_status=[200], timeout=1)


def test_response_and_stream_limits(tmp_path: Path) -> None:
    def content_length(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "100"}, content=b"x")

    with (
        ProbeHttpClient(policy(), Redactor(), httpx.MockTransport(content_length)) as client,
        pytest.raises(ExecutionError),
    ):
        client.request("GET", "http://localhost", expect_status=[200], timeout=1, max_bytes=2)

    def streamed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"123456")

    with ProbeHttpClient(policy(), Redactor(), httpx.MockTransport(streamed)) as client:
        with pytest.raises(ExecutionError):
            client.request("GET", "http://localhost", expect_status=[200], timeout=1, max_bytes=2)
        target = tmp_path / "file"
        with pytest.raises(ExecutionError):
            client.stream_to_file(
                "GET",
                "http://localhost",
                headers=None,
                expect_status=[200],
                timeout=1,
                path=target,
                max_bytes=2,
            )
        assert not target.exists()
        assert not target.with_name(".file.partial").exists()

    def huge_error(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, content=b"x" * 100_000)

    with (
        ProbeHttpClient(policy(), Redactor(), httpx.MockTransport(huge_error)) as client,
        pytest.raises(UnexpectedStatusError) as error,
    ):
        client.stream_to_file(
            "GET",
            "http://localhost",
            headers=None,
            expect_status=[200],
            timeout=1,
            path=tmp_path / "x",
            max_bytes=100,
        )
    assert len(error.value.excerpt) <= 2100

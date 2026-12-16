from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from data_lifecycle_probe.engine.limits import (
    EVIDENCE_BODY_EXCERPT_CHARS,
    HTTP_CONNECT_TIMEOUT,
    HTTP_MAX_REDIRECTS,
    HTTP_MAX_RESPONSE_BYTES,
    HTTP_POOL_TIMEOUT,
)
from data_lifecycle_probe.engine.redaction import Redactor, truncate
from data_lifecycle_probe.errors import ExecutionError, SafetyRefusal, UnexpectedStatusError
from data_lifecycle_probe.safety.hosts import HostPolicy


@dataclass(frozen=True)
class ProbeResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes
    url: str
    redirects: int


@dataclass(frozen=True)
class DownloadInfo:
    size_bytes: int
    sha256: str
    content_type: str | None
    status_code: int


class ProbeHttpClient:
    def __init__(
        self,
        policy: HostPolicy,
        redactor: Redactor,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.policy = policy
        self.redactor = redactor
        self.transport = transport
        self.client: httpx.Client | None = None

    def __enter__(self) -> ProbeHttpClient:
        self.client = httpx.Client(
            follow_redirects=False,
            timeout=httpx.Timeout(
                connect=HTTP_CONNECT_TIMEOUT, read=30, write=30, pool=HTTP_POOL_TIMEOUT
            ),
            transport=self.transport,
        )
        return self

    def __exit__(self, *_args: object) -> None:
        if self.client:
            self.client.close()
            self.client = None

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: Any = None,
        data: Any = None,
        files: Any = None,
        expect_status: list[int],
        timeout: float,
        max_bytes: int = HTTP_MAX_RESPONSE_BYTES,
    ) -> ProbeResponse:
        if self.client is None:
            raise ExecutionError("HTTP client is not open")
        current_method = method
        current_url = url
        current_json, current_data, current_files = json, data, files
        redirects = 0
        while True:
            self.policy.check_url(current_url)
            try:
                with self.client.stream(
                    current_method,
                    current_url,
                    headers=headers,
                    json=current_json,
                    data=current_data,
                    files=current_files,
                    timeout=httpx.Timeout(
                        connect=HTTP_CONNECT_TIMEOUT,
                        read=timeout,
                        write=timeout,
                        pool=HTTP_POOL_TIMEOUT,
                    ),
                ) as response:
                    location = response.headers.get("location")
                    if response.status_code in {301, 302, 303, 307, 308} and location:
                        next_url = urljoin(current_url, location)
                        old = urlparse(current_url)
                        new = urlparse(next_url)
                        if old.scheme.lower() != new.scheme.lower() or (
                            (old.hostname or "").lower() != (new.hostname or "").lower()
                        ):
                            raise SafetyRefusal("cross-host redirect refused")
                        redirects += 1
                        if redirects > HTTP_MAX_REDIRECTS:
                            raise ExecutionError("too many redirects")
                        current_url = next_url
                        if response.status_code == 303 or (
                            response.status_code in {301, 302} and current_method.upper() == "POST"
                        ):
                            current_method, current_json, current_data, current_files = (
                                "GET",
                                None,
                                None,
                                None,
                            )
                        continue
                    content_length = response.headers.get("content-length")
                    if content_length and int(content_length) > max_bytes:
                        raise ExecutionError("response exceeds size limit")
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise ExecutionError("response exceeds size limit")
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    result = ProbeResponse(
                        response.status_code,
                        dict(response.headers),
                        body,
                        current_url,
                        redirects,
                    )
                    if result.status_code not in expect_status:
                        excerpt = self.redactor.redact_text(
                            truncate(body.decode("utf-8", errors="replace"), 2048)
                        )
                        raise UnexpectedStatusError(result.status_code, excerpt)
                    return result
            except (SafetyRefusal, UnexpectedStatusError, ExecutionError):
                raise
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                raise ExecutionError(self.redactor.redact_text(str(exc))) from exc
            except ValueError as exc:
                raise ExecutionError("invalid response metadata") from exc

    def json(self, response: ProbeResponse) -> Any:
        try:
            return httpx.Response(
                response.status_code, headers=response.headers, content=response.body
            ).json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise ExecutionError("response was not valid JSON") from exc

    def stream_to_file(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None,
        expect_status: list[int],
        timeout: float,
        path: Path,
        max_bytes: int,
    ) -> DownloadInfo:
        if self.client is None:
            raise ExecutionError("HTTP client is not open")
        current_url = url
        redirects = 0
        temp = path.with_name(f".{path.name}.partial")
        try:
            while True:
                self.policy.check_url(current_url)
                with self.client.stream(
                    method,
                    current_url,
                    headers=headers,
                    timeout=httpx.Timeout(
                        connect=HTTP_CONNECT_TIMEOUT,
                        read=timeout,
                        write=timeout,
                        pool=HTTP_POOL_TIMEOUT,
                    ),
                ) as response:
                    location = response.headers.get("location")
                    if response.status_code in {301, 302, 303, 307, 308} and location:
                        next_url = urljoin(current_url, location)
                        old, new = urlparse(current_url), urlparse(next_url)
                        if old.scheme.lower() != new.scheme.lower() or (
                            (old.hostname or "").lower() != (new.hostname or "").lower()
                        ):
                            raise SafetyRefusal("cross-host redirect refused")
                        redirects += 1
                        if redirects > HTTP_MAX_REDIRECTS:
                            raise ExecutionError("too many redirects")
                        current_url = next_url
                        continue
                    if response.status_code not in expect_status:
                        chunks: list[bytes] = []
                        size = 0
                        for chunk in response.iter_bytes():
                            remaining = EVIDENCE_BODY_EXCERPT_CHARS * 4 - size
                            if remaining <= 0:
                                break
                            chunks.append(chunk[:remaining])
                            size += len(chunks[-1])
                        excerpt = self.redactor.redact_text(
                            truncate(
                                b"".join(chunks).decode("utf-8", errors="replace"),
                                EVIDENCE_BODY_EXCERPT_CHARS,
                            )
                        )
                        raise UnexpectedStatusError(response.status_code, excerpt)
                    length = response.headers.get("content-length")
                    if length and int(length) > max_bytes:
                        raise ExecutionError("download exceeds size limit")
                    size = 0
                    digest = hashlib.sha256()
                    with temp.open("wb") as output:
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > max_bytes:
                                raise ExecutionError("download exceeds size limit")
                            digest.update(chunk)
                            output.write(chunk)
                    temp.replace(path)
                    return DownloadInfo(
                        size,
                        digest.hexdigest(),
                        response.headers.get("content-type"),
                        response.status_code,
                    )
        except (SafetyRefusal, UnexpectedStatusError, ExecutionError):
            temp.unlink(missing_ok=True)
            raise
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            temp.unlink(missing_ok=True)
            raise ExecutionError(self.redactor.redact_text(str(exc))) from exc

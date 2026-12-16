from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_ROOT = PROJECT_ROOT / "examples"
if str(EXAMPLES_ROOT) not in sys.path:
    sys.path.insert(0, str(EXAMPLES_ROOT))


@dataclass(frozen=True)
class ServiceSettings:
    admin_db_url: str
    readonly_db_url: str
    s3_endpoint: str
    s3_admin_key: str
    s3_admin_secret: str
    s3_readonly_key: str
    s3_readonly_secret: str
    bucket: str

    @classmethod
    def from_env(cls) -> ServiceSettings:
        return cls(
            admin_db_url=os.getenv(
                "DLP_TEST_DATABASE_ADMIN_URL",
                "postgresql://app:app-fixture-password@localhost:5432/reference",
            ),
            readonly_db_url=os.getenv(
                "DLP_TEST_DATABASE_READONLY_URL",
                "postgresql://probe_readonly:probe-readonly-password@localhost:5432/reference",
            ),
            s3_endpoint=os.getenv("DLP_TEST_S3_ENDPOINT_URL", "http://localhost:9000"),
            s3_admin_key=os.getenv("DLP_TEST_S3_ADMIN_ACCESS_KEY", "minio-fixture-admin"),
            s3_admin_secret=os.getenv("DLP_TEST_S3_ADMIN_SECRET_KEY", "minio-fixture-password"),
            s3_readonly_key=os.getenv("DLP_TEST_S3_READONLY_ACCESS_KEY", "probe-readonly"),
            s3_readonly_secret=os.getenv(
                "DLP_TEST_S3_READONLY_SECRET_KEY", "probe-readonly-password"
            ),
            bucket=os.getenv("DLP_TEST_S3_BUCKET", "lifecycle-fixtures"),
        )


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def services() -> ServiceSettings:
    if os.getenv("DLP_TEST_SERVICES") != "1":
        pytest.skip("set DLP_TEST_SERVICES=1 to run tests requiring local services")
    return ServiceSettings.from_env()


@pytest.fixture(scope="session")
def schema(services: ServiceSettings) -> None:
    from reference_app import db

    db.initialize(services.admin_db_url)


@pytest.fixture
def reference_app(
    request: pytest.FixtureRequest,
    services: ServiceSettings,
    schema: None,
) -> Any:
    defects = request.param if hasattr(request, "param") else ""
    environment = os.environ.copy()
    environment.update(
        {
            "PYTHONPATH": str(EXAMPLES_ROOT),
            "REFERENCE_APP_DATABASE_URL": services.admin_db_url,
            "REFERENCE_APP_S3_ENDPOINT_URL": services.s3_endpoint,
            "REFERENCE_APP_S3_ACCESS_KEY": services.s3_admin_key,
            "REFERENCE_APP_S3_SECRET_KEY": services.s3_admin_secret,
            "REFERENCE_APP_S3_BUCKET": services.bucket,
            "REFERENCE_APP_DEFECTS": defects,
        }
    )
    port = _free_port()
    process = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "uvicorn",
            "reference_app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=PROJECT_ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if process.poll() is not None:
                output = process.stdout.read() if process.stdout else ""
                raise RuntimeError(f"reference app exited during startup:\n{output}")
            try:
                response = httpx.get(f"{base_url}/health", timeout=0.5)
                if response.status_code == 200:
                    yield base_url
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise RuntimeError("reference app did not become healthy within 20 seconds")
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()

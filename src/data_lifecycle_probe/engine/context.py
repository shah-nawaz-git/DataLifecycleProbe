from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from data_lifecycle_probe.adapters.http_client import ProbeHttpClient
from data_lifecycle_probe.adapters.postgres import PostgresAdapter
from data_lifecycle_probe.adapters.s3 import S3Adapter
from data_lifecycle_probe.engine.clock import Clock
from data_lifecycle_probe.engine.redaction import Redactor
from data_lifecycle_probe.engine.variables import Scope
from data_lifecycle_probe.reporting.models import ArtifactInfo
from data_lifecycle_probe.safety.hosts import HostPolicy


@dataclass
class StepContext:
    scope: Scope
    redactor: Redactor
    http: ProbeHttpClient
    clock: Clock
    policy: HostPolicy
    artifacts_dir: Path
    contract_dir: Path
    postgres: PostgresAdapter
    s3: S3Adapter
    artifacts: dict[str, ArtifactInfo]

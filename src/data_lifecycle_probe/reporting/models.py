from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from data_lifecycle_probe import __version__

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type StepStatus = Literal["passed", "failed", "error", "skipped", "safety_refused"]
type RunStatus = Literal["passed", "failed", "error", "safety_refused"]


class ReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssertionResult(ReportModel):
    id: str
    description: str
    status: Literal["passed", "failed", "error"]
    expected: JsonValue = None
    actual: JsonValue = None
    message: str | None = None


class ErrorInfo(ReportModel):
    kind: Literal["configuration", "safety", "execution"]
    message: str


class ArtifactInfo(ReportModel):
    name: str
    path: str
    size_bytes: int
    sha256: str
    content_type: str | None = None


class StepResult(ReportModel):
    id: str
    type: str
    status: StepStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    evidence: dict[str, JsonValue] = Field(default_factory=dict)
    assertions: list[AssertionResult] = Field(default_factory=list)
    captured: dict[str, str] = Field(default_factory=dict)
    error: ErrorInfo | None = None
    artifacts: list[ArtifactInfo] = Field(default_factory=list)


class PreflightCheck(ReportModel):
    name: str
    status: Literal["passed", "failed", "error", "skipped", "safety_refused"]
    message: str


class PreflightResult(ReportModel):
    status: Literal["passed", "safety_refused", "error"]
    checks: list[PreflightCheck] = Field(default_factory=list)


class ToolInfo(ReportModel):
    name: str = "data-lifecycle-probe"
    version: str = __version__


class ContractInfo(ReportModel):
    name: str
    version: int
    file_name: str


class TargetInfo(ReportModel):
    allowed_hosts: list[str]
    environment_check_url: str
    environment_check_path: str
    environment_check_expected: JsonValue


class Summary(ReportModel):
    steps_total: int
    steps_passed: int
    steps_failed: int
    steps_error: int
    steps_skipped: int
    steps_safety_refused: int
    assertions_total: int
    assertions_passed: int
    assertions_failed: int
    assertions_error: int


class Report(ReportModel):
    schema_version: Literal[1] = 1
    tool: ToolInfo
    contract: ContractInfo
    run_id: str
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    target: TargetInfo
    status: RunStatus
    preflight: PreflightResult
    summary: Summary
    steps: list[StepResult]
    artifacts: list[ArtifactInfo] = Field(default_factory=list)


def aggregate_status(preflight: PreflightResult, steps: list[StepResult]) -> RunStatus:
    if preflight.status == "safety_refused" or any(
        step.status == "safety_refused" for step in steps
    ):
        return "safety_refused"
    if preflight.status == "error" or any(step.status == "error" for step in steps):
        return "error"
    if any(
        step.status == "failed"
        or any(assertion.status == "failed" for assertion in step.assertions)
        for step in steps
    ):
        return "failed"
    return "passed"


def exit_code_for(status: RunStatus) -> int:
    return 0 if status == "passed" else 1 if status == "failed" else 2

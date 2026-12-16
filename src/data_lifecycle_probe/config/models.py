from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from data_lifecycle_probe.engine.jsonpath import validate_path

type Scalar = str | int | float | bool | None
type JsonValue = Scalar | list[JsonValue] | dict[str, JsonValue]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VariableSpec(StrictModel):
    value: str | int | float | bool
    secret: bool | None = None


class EnvironmentCheck(StrictModel):
    url: str
    json_path: str
    equals: Scalar

    _valid_path = field_validator("json_path")(validate_path)


class SafetyConfig(StrictModel):
    allowed_hosts: list[str] = Field(min_length=1)
    environment_check: EnvironmentCheck


class HttpRequestSpec(StrictModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]
    url: str
    headers: dict[str, str] | None = None
    json_body: JsonValue | None = Field(default=None, alias="json")
    form: dict[str, str] | None = None
    multipart: dict[str, str] | None = None

    @model_validator(mode="after")
    def one_body(self) -> HttpRequestSpec:
        if sum(value is not None for value in (self.json_body, self.form, self.multipart)) > 1:
            raise ValueError("at most one of json, form, or multipart may be supplied")
        return self


class UntilSpec(StrictModel):
    json_path: str
    equals: Scalar

    _valid_path = field_validator("json_path")(validate_path)


class HttpStep(StrictModel):
    id: str
    type: Literal["http"]
    request: HttpRequestSpec
    expect_status: int | list[int]
    capture: dict[str, str] | None = None
    timeout_seconds: float = Field(default=30, gt=0, le=120)

    @field_validator("expect_status")
    @classmethod
    def valid_status(cls, value: int | list[int]) -> int | list[int]:
        values = value if isinstance(value, list) else [value]
        if any(not 100 <= status <= 599 for status in values):
            raise ValueError("status must be between 100 and 599")
        return value


class PollStep(StrictModel):
    id: str
    type: Literal["poll"]
    request: HttpRequestSpec
    expect_status: int | list[int] = 200
    until: UntilSpec
    interval_seconds: float = Field(default=1.0, ge=0.05, le=60)
    timeout_seconds: float = Field(default=30, gt=0, le=600)
    capture: dict[str, str] | None = None

    @field_validator("expect_status")
    @classmethod
    def valid_status(cls, value: int | list[int]) -> int | list[int]:
        values = value if isinstance(value, list) else [value]
        if any(not 100 <= status <= 599 for status in values):
            raise ValueError("status must be between 100 and 599")
        return value

    @model_validator(mode="after")
    def no_body(self) -> PollStep:
        if (
            self.request.json_body is not None
            or self.request.form is not None
            or self.request.multipart is not None
        ):
            raise ValueError("poll requests cannot contain a body")
        return self


class DownloadStep(StrictModel):
    id: str
    type: Literal["download"]
    url: str
    headers: dict[str, str] | None = None
    expect_status: int | list[int] = 200
    output_name: str
    max_bytes: int = Field(default=50 * 1024 * 1024, ge=1, le=256 * 1024 * 1024)

    @field_validator("expect_status")
    @classmethod
    def valid_status(cls, value: int | list[int]) -> int | list[int]:
        values = value if isinstance(value, list) else [value]
        if any(not 100 <= status <= 599 for status in values):
            raise ValueError("status must be between 100 and 599")
        return value


class JsonAssertion(StrictModel):
    entry: str
    path: str
    equals: Scalar

    _valid_path = field_validator("path")(validate_path)


class ArchiveAssertStep(StrictModel):
    id: str
    type: Literal["archive_assert"]
    artifact_from: str
    required_entries: list[str] = []
    json_assertions: list[JsonAssertion] = []

    @model_validator(mode="after")
    def has_assertions(self) -> ArchiveAssertStep:
        if not self.required_entries and not self.json_assertions:
            raise ValueError("at least one archive assertion is required")
        return self


class PostgresExpect(StrictModel):
    path: str
    equals: Scalar

    _valid_path = field_validator("path")(validate_path)


class PostgresAssertStep(StrictModel):
    id: str
    type: Literal["postgres_assert"]
    connection: str
    query: str
    parameters: dict[str, Scalar] = {}
    expect: PostgresExpect
    max_rows: int = Field(default=100, ge=1, le=1000)


class S3ObjectAssertStep(StrictModel):
    id: str
    type: Literal["s3_object_assert"]
    endpoint_url: str
    access_key: str
    secret_key: str
    bucket: str
    key: str
    region: str = "us-east-1"
    exists: bool


type Step = Annotated[
    HttpStep
    | PollStep
    | DownloadStep
    | ArchiveAssertStep
    | PostgresAssertStep
    | S3ObjectAssertStep,
    Field(discriminator="type"),
]


class Contract(StrictModel):
    version: Literal[1]
    name: str
    safety: SafetyConfig
    variables: dict[str, str | int | float | bool | VariableSpec] = {}
    steps: list[Step] = Field(min_length=1, max_length=200)

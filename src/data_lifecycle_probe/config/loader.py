from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from data_lifecycle_probe.config.models import Contract
from data_lifecycle_probe.engine.jsonpath import validate_path
from data_lifecycle_probe.engine.limits import CONTRACT_MAX_BYTES, MULTIPART_MAX_BYTES
from data_lifecycle_probe.engine.variables import required_env_names
from data_lifecycle_probe.errors import ContractError
from data_lifecycle_probe.safety.hosts import parse_allowed_host

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_CONTRACT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_OUTPUT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}")
_ENV = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
_ENV_ANY = re.compile(r"\$\{([^}]*)\}")
_BUILTINS = {"run_id", "started_at"}


def load_contract(path: Path) -> Contract:
    try:
        if path.stat().st_size > CONTRACT_MAX_BYTES:
            raise ContractError("contract exceeds 1 MiB")
        text = path.read_text(encoding="utf-8")
    except ContractError:
        raise
    except OSError as exc:
        raise ContractError(f"cannot read contract: {exc}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ContractError(f"invalid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ContractError("top level must be a mapping")
    try:
        contract = Contract.model_validate(raw)
    except ValidationError as exc:
        lines = []
        for error in exc.errors():
            location = ".".join(
                str(item)
                for item in error["loc"]
                if item
                not in {
                    "http",
                    "poll",
                    "download",
                    "archive_assert",
                    "postgres_assert",
                    "s3_object_assert",
                }
            )
            lines.append(f"{location}: {error['msg']}")
        raise ContractError("\n".join(lines)) from exc
    validate_semantics(contract, path.parent)
    return contract


def required_environment_variables(contract: Contract) -> list[str]:
    return required_env_names(contract)


def validate_semantics(contract: Contract, contract_dir: Path) -> None:
    problems: list[str] = []
    if not _CONTRACT_NAME.fullmatch(contract.name):
        problems.append("name: must match the contract name pattern")
    seen_ids: set[str] = set()
    declared = set(contract.variables)
    for name in declared:
        if not _NAME.fullmatch(name) or len(name) > 64:
            problems.append(f"variables.{name}: invalid variable name")
        if name in _BUILTINS:
            problems.append(f"variables.{name}: reserved built-in name")
        value = contract.variables[name]
        raw_value = value.value if hasattr(value, "value") else value
        if isinstance(raw_value, str) and "{{" in raw_value:
            problems.append(f"variables.{name}: variables cannot reference other variables")
    captures: set[str] = set()
    for entry in contract.safety.allowed_hosts:
        try:
            parse_allowed_host(entry)
        except ContractError as exc:
            problems.append(f"safety.allowed_hosts: {exc}")
    downloads: dict[str, Any] = {}
    for index, step in enumerate(contract.steps):
        if not _NAME.fullmatch(step.id) or len(step.id) > 64:
            problems.append(f"steps.{index}.id: invalid step id")
        if step.id in seen_ids:
            problems.append(f"steps.{index}.id: duplicate step id {step.id}")
        seen_ids.add(step.id)
        if step.type == "download":
            if not _OUTPUT.fullmatch(step.output_name):
                problems.append(f"steps.{index}.output_name: invalid output name")
            downloads[step.id] = step
        step_captures = getattr(step, "capture", None) or {}
        for capture_name, capture_path in step_captures.items():
            if not _NAME.fullmatch(capture_name) or len(capture_name) > 64:
                problems.append(f"steps.{index}.capture.{capture_name}: invalid capture name")
            if capture_name in declared or capture_name in _BUILTINS:
                problems.append(f"steps.{index}.capture.{capture_name}: collides with variable")
            if capture_name in captures:
                problems.append(f"steps.{index}.capture.{capture_name}: duplicate capture")
            captures.add(capture_name)
            try:
                validate_path(capture_path)
            except ValueError:
                problems.append(f"steps.{index}.capture.{capture_name}: invalid JSON path")
        _scan_env(step.model_dump(), problems)
    _scan_env(contract.model_dump().get("variables", {}), problems)
    output_names = [step.output_name for step in contract.steps if step.type == "download"]
    if len(output_names) != len(set(output_names)):
        problems.append("steps: download output_name values must be unique")
    prior_downloads: set[str] = set()
    for index, step in enumerate(contract.steps):
        if step.type == "archive_assert" and (step.artifact_from not in prior_downloads):
            problems.append(f"steps.{index}.artifact_from: must reference an earlier download step")
        _scan_placeholders(
            step.model_dump(),
            declared,
            set().union(
                *[set(getattr(item, "capture", {}) or {}) for item in contract.steps[:index]]
            ),
            problems,
            f"steps.{index}",
        )
        if step.type == "download":
            prior_downloads.add(step.id)
        if step.type == "postgres_assert":
            query = step.query.lstrip()
            if ";" in step.query or not re.match(r"^(SELECT|WITH)\b", query, re.IGNORECASE):
                problems.append(
                    f"steps.{index}.query: only SELECT/WITH without semicolons is allowed"
                )
        if step.type in {"http", "poll"} and step.request.multipart:
            for field, relative in step.request.multipart.items():
                multipart = Path(relative)
                if multipart.is_absolute():
                    problems.append(
                        f"steps.{index}.request.multipart.{field}: absolute path rejected"
                    )
                    continue
                target = contract_dir / multipart
                try:
                    stat = target.stat()
                except OSError:
                    problems.append(f"steps.{index}.request.multipart.{field}: file does not exist")
                    continue
                if not target.is_file():
                    problems.append(f"steps.{index}.request.multipart.{field}: not a regular file")
                elif stat.st_size > MULTIPART_MAX_BYTES:
                    problems.append(f"steps.{index}.request.multipart.{field}: file exceeds 10 MiB")
    _scan_env(contract.safety.environment_check.model_dump(), problems)
    _scan_placeholders(
        contract.safety.environment_check.model_dump(),
        declared,
        set(),
        problems,
        "safety.environment_check",
        allow_captures=False,
    )
    if problems:
        raise ContractError("\n".join(problems))


def _scan_env(value: Any, problems: list[str]) -> None:
    if isinstance(value, str):
        for match in _ENV_ANY.finditer(value):
            if not _ENV.fullmatch(match.group(0)):
                problems.append(f"unsupported environment placeholder {match.group(0)}")
    elif isinstance(value, dict):
        for item in value.values():
            _scan_env(item, problems)
    elif isinstance(value, list):
        for item in value:
            _scan_env(item, problems)


def _scan_placeholders(
    value: Any,
    declared: set[str],
    available: set[str],
    problems: list[str],
    location: str,
    *,
    allow_captures: bool = True,
) -> None:
    if isinstance(value, str):
        for match in _PLACEHOLDER.finditer(value):
            inner = match.group(1)
            if not re.fullmatch(r"\s*[a-z][a-z0-9_]*\s*", inner):
                problems.append(f"{location}: unsupported placeholder expression {inner!r}")
                continue
            name = inner.strip()
            if (
                name not in declared
                and name not in _BUILTINS
                and (not allow_captures or name not in available)
            ):
                problems.append(f"{location}: unknown or unavailable placeholder {name}")
    elif isinstance(value, dict):
        for key, item in value.items():
            _scan_placeholders(
                item,
                declared,
                available,
                problems,
                f"{location}.{key}",
                allow_captures=allow_captures,
            )
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_placeholders(
                item,
                declared,
                available,
                problems,
                f"{location}.{index}",
                allow_captures=allow_captures,
            )

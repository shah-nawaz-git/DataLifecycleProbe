from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from data_lifecycle_probe.config.models import ArchiveAssertStep
from data_lifecycle_probe.engine.context import StepContext
from data_lifecycle_probe.engine.jsonpath import select
from data_lifecycle_probe.engine.limits import (
    ZIP_MAX_ENTRIES,
    ZIP_MAX_ENTRY_BYTES,
    ZIP_MAX_JSON_ENTRY_BYTES,
    ZIP_MAX_RATIO,
    ZIP_MAX_TOTAL_BYTES,
)
from data_lifecycle_probe.engine.variables import render
from data_lifecycle_probe.errors import ExecutionError
from data_lifecycle_probe.reporting.models import AssertionResult, JsonValue, StepResult


@dataclass(frozen=True)
class ZipInventory:
    entries: list[str]
    total_uncompressed: int


def inspect_zip(path: Path) -> ZipInventory:
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > ZIP_MAX_ENTRIES:
                raise ExecutionError("archive contains too many entries")
            total = 0
            for info in infos:
                _check_name(info.filename)
                if info.file_size > ZIP_MAX_ENTRY_BYTES:
                    raise ExecutionError("archive entry exceeds size limit")
                total += info.file_size
                if total > ZIP_MAX_TOTAL_BYTES:
                    raise ExecutionError("archive exceeds total size limit")
                if (
                    info.file_size > 1024 * 1024
                    and info.compress_size > 0
                    and info.file_size / info.compress_size > ZIP_MAX_RATIO
                ):
                    raise ExecutionError("archive compression ratio exceeds limit")
            return ZipInventory([info.filename for info in infos], total)
    except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise ExecutionError("malformed archive") from exc


def execute_archive(step: ArchiveAssertStep, ctx: StepContext) -> StepResult:
    artifact = ctx.artifacts.get(step.artifact_from)
    if artifact is None:
        raise ExecutionError("artifact not available (download step skipped or failed)")
    path = ctx.artifacts_dir.parent / artifact.path
    inventory = inspect_zip(path)
    assertions: list[AssertionResult] = []
    with zipfile.ZipFile(path) as archive:
        names = set(inventory.entries)
        for entry in step.required_entries:
            present = entry in names
            assertions.append(
                AssertionResult(
                    id=f"{step.id}:required_entry:{entry}",
                    description=f"archive contains {entry}",
                    status="passed" if present else "failed",
                    actual=entry if present else None,
                    message=None if present else "entry missing",
                )
            )
        for item in step.json_assertions:
            assertion_id = f"{step.id}:json:{item.entry}:{item.path}"
            if item.entry not in names:
                assertions.append(
                    AssertionResult(
                        id=assertion_id,
                        description=f"{item.entry} has {item.path}",
                        status="failed",
                        expected=render(item.equals, ctx.scope)
                        if isinstance(item.equals, str)
                        else item.equals,
                        message="entry missing",
                    )
                )
                continue
            try:
                raw = archive.open(item.entry).read(ZIP_MAX_JSON_ENTRY_BYTES + 1)
                if len(raw) > ZIP_MAX_JSON_ENTRY_BYTES:
                    raise ValueError("JSON entry exceeds size limit")
                data = json.loads(raw.decode("utf-8"))
                expected = (
                    render(item.equals, ctx.scope) if isinstance(item.equals, str) else item.equals
                )
                selection = select(data, item.path)
                assertions.append(
                    AssertionResult(
                        id=assertion_id,
                        description=f"{item.entry} has {item.path}",
                        status="passed"
                        if selection.found and selection.value == expected
                        else "failed",
                        expected=expected,
                        actual=selection.value if selection.found else None,
                        message=None
                        if selection.found and selection.value == expected
                        else "value mismatch"
                        if selection.found
                        else "path not found",
                    )
                )
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValueError,
                KeyError,
                IndexError,
            ) as exc:
                assertions.append(
                    AssertionResult(
                        id=assertion_id,
                        description=f"{item.entry} has {item.path}",
                        status="error",
                        message=str(exc),
                    )
                )
    digest = _sha256(path)
    failed = any(item.status == "failed" for item in assertions)
    # Assertion errors intentionally make the step failed, not error, so later checks continue.
    return StepResult(
        id=step.id,
        type=step.type,
        status="failed"
        if failed or any(item.status == "error" for item in assertions)
        else "passed",
        assertions=assertions,
        evidence={
            "entry_count": len(inventory.entries),
            "total_uncompressed_bytes": inventory.total_uncompressed,
            "entries": cast(list[JsonValue], inventory.entries[:200]),
            "archive_sha256": digest,
        },
    )


def _check_name(name: str) -> None:
    if "\x00" in name or name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        raise ExecutionError(f"archive entry rejected: {name}")
    if any(part == ".." for part in re.split(r"[/\\]", name)):
        raise ExecutionError(f"archive entry rejected: {name}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

import re
from dataclasses import dataclass
from typing import Any

_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")


def validate_path(path: str) -> str:
    parts = path.split(".") if path else []
    if not parts or any(not _SEGMENT.fullmatch(part) for part in parts):
        raise ValueError("must be a dotted path with non-empty alphanumeric segments")
    return path


@dataclass(frozen=True)
class Selection:
    found: bool
    value: Any = None


def select(data: Any, path: str) -> Selection:
    current = data
    for segment in path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                return Selection(False)
            current = current[segment]
        elif isinstance(current, list):
            if not segment.isdigit():
                return Selection(False)
            index = int(segment)
            if index >= len(current):
                return Selection(False)
            current = current[index]
        else:
            return Selection(False)
    return Selection(True, current)

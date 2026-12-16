import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from data_lifecycle_probe.config.models import Contract, VariableSpec
from data_lifecycle_probe.errors import VariableError

_ENV = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
_ENV_ANY = re.compile(r"\$\{([^}]*)\}")
_PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}")
_IDENTIFIER = re.compile(r"^\s*[a-z][a-z0-9_]*\s*$")


@dataclass(frozen=True)
class Value:
    value: str | int | float | bool | None
    secret: bool


def is_secret_variable(raw: str | int | float | bool | VariableSpec) -> bool:
    if isinstance(raw, VariableSpec):
        if raw.secret is not None:
            return raw.secret
        return isinstance(raw.value, str) and "${" in raw.value
    return isinstance(raw, str) and "${" in raw


def required_env_names(contract: Contract) -> list[str]:
    names: set[str] = set()
    for value in contract.model_dump().values():
        _collect_env(value, names)
    return sorted(names)


def _collect_env(value: Any, names: set[str]) -> None:
    if isinstance(value, str):
        for match in _ENV_ANY.finditer(value):
            if _ENV.fullmatch(match.group(0)):
                names.add(match.group(1))
    elif isinstance(value, dict):
        for item in value.values():
            _collect_env(item, names)
    elif isinstance(value, list):
        for item in value:
            _collect_env(item, names)


def resolve_variables(contract: Contract, environ: Mapping[str, str]) -> dict[str, Value]:
    missing = set(required_env_names(contract)) - set(environ)
    if missing:
        raise VariableError("missing environment variables: " + ", ".join(sorted(missing)))
    result: dict[str, Value] = {}
    for name, raw in contract.variables.items():
        if isinstance(raw, VariableSpec):
            value: Any = raw.value
        else:
            value = raw
        if isinstance(value, str):
            _reject_bad_env(value)
            value = _ENV.sub(lambda match: environ[match.group(1)], value)
        result[name] = Value(value, is_secret_variable(raw))
    return result


def _reject_bad_env(value: str) -> None:
    for match in _ENV_ANY.finditer(value):
        if not _ENV.fullmatch(match.group(0)):
            raise VariableError(f"unsupported environment placeholder {match.group(0)}")


class Scope:
    def __init__(
        self,
        variables: Mapping[str, Value],
        *,
        now: datetime | None = None,
        run_id: str | None = None,
    ) -> None:
        started = (now or datetime.now(UTC)).replace(microsecond=0)
        self.values = dict(variables)
        self.values["run_id"] = Value(run_id or uuid4().hex, False)
        self.values["started_at"] = Value(started.isoformat().replace("+00:00", "Z"), False)

    def set_run_id(self, run_id: str) -> None:
        self.values["run_id"] = Value(run_id, False)

    def add_capture(self, name: str, value: Any) -> None:
        self.values[name] = Value(value, False)

    def secret_values(self) -> list[str]:
        return [
            str(item.value)
            for item in self.values.values()
            if item.secret and item.value is not None
        ]

    def get(self, name: str) -> Value:
        try:
            return self.values[name]
        except KeyError as exc:
            raise VariableError(f"unknown placeholder {name}") from exc


def _identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise VariableError(f"unsupported placeholder expression {value!r}")
    return value.strip()


def render(template: str, scope: Scope) -> str | int | float | bool | None:
    stripped = template.strip()
    matches = list(_PLACEHOLDER.finditer(template))
    if not matches:
        return template
    if len(matches) == 1 and stripped == matches[0].group(0):
        name = _identifier(matches[0].group(1))
        return scope.get(name).value
    pieces: list[str] = []
    position = 0
    for match in matches:
        pieces.append(template[position : match.start()])
        value = scope.get(_identifier(match.group(1))).value
        if value is None:
            raise VariableError("cannot render None inside a string")
        pieces.append(str(value))
        position = match.end()
    pieces.append(template[position:])
    return "".join(pieces)


def render_str(template: str, scope: Scope) -> str:
    value = render(template, scope)
    return value if isinstance(value, str) else str(value)


def render_tree(obj: Any, scope: Scope) -> Any:
    if isinstance(obj, str):
        return render(obj, scope)
    if isinstance(obj, dict):
        return {key: render_tree(value, scope) for key, value in obj.items()}
    if isinstance(obj, list):
        return [render_tree(value, scope) for value in obj]
    return obj

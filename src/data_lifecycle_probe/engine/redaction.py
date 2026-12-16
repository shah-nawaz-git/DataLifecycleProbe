import re
from collections.abc import Iterable
from typing import Any

_PASSWORD = re.compile(r"(://[^/\s:@]+:)[^@/\s]+(@)")
_SENSITIVE = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "x-amz-security-token",
}


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…[truncated]"


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        for secret in secrets:
            self.add(secret)

    def add(self, secret: str) -> None:
        if secret:
            self._secrets.add(secret)

    def redact_text(self, text: str) -> str:
        if self._secrets:
            pattern = re.compile(
                "|".join(
                    re.escape(secret) for secret in sorted(self._secrets, key=len, reverse=True)
                )
            )
            text = pattern.sub("[REDACTED]", text)
        return _PASSWORD.sub(r"\1[REDACTED]\2", text)

    def redact_value(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.redact_text(obj)
        if isinstance(obj, dict):
            return {key: self.redact_value(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [self.redact_value(value) for value in obj]
        return obj

    @staticmethod
    def sensitive_header(name: str) -> bool:
        lowered = name.lower()
        return lowered in _SENSITIVE or any(
            token in lowered
            for token in {"auth", "token", "secret", "password", "api-key", "apikey", "cookie"}
        )

    @staticmethod
    def header_names(headers: Iterable[str]) -> list[str]:
        return sorted(headers)

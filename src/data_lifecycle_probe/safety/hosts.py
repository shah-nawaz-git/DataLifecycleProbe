import ipaddress
import re
import socket
from collections.abc import Callable
from urllib.parse import urlparse

from data_lifecycle_probe.errors import ContractError, SafetyRefusal


def default_resolver(host: str) -> list[str]:
    try:
        values = {str(item[4][0]) for item in socket.getaddrinfo(host, None)}
    except OSError as exc:
        raise SafetyRefusal(f"host resolution failed for {host}") from exc
    return sorted(values)


class HostPolicy:
    def __init__(
        self,
        allowed_hosts: list[str],
        resolver: Callable[[str], list[str]] = default_resolver,
    ) -> None:
        self.allowed_hosts = allowed_hosts
        self.resolver = resolver

    @staticmethod
    def _ascii(host: str) -> str:
        try:
            return host.rstrip(".").encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise SafetyRefusal(f"invalid host {host}") from exc

    def _allowlist_match(self, host: str, port: int | None) -> bool:
        host_ascii = self._ascii(host)
        for entry in self.allowed_hosts:
            raw_host, raw_port = parse_allowed_host(entry)
            if self._ascii(raw_host) != host_ascii:
                continue
            if raw_port is None or raw_port == port:
                return True
        return False

    def check_url(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise SafetyRefusal("only HTTP and HTTPS URLs are allowed")
        if not parsed.hostname:
            raise SafetyRefusal("URL has no host")
        try:
            port = parsed.port
        except ValueError as exc:
            raise SafetyRefusal("invalid URL port") from exc
        effective = port if port is not None else (443 if parsed.scheme.lower() == "https" else 80)
        if not self._allowlist_match(parsed.hostname, effective):
            raise SafetyRefusal(f"host is not allowed: {parsed.hostname}")
        self.check_host(parsed.hostname, effective)

    def check_host(self, host: str, port: int | None = None) -> None:
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            addresses = self.resolver(host)
            if not addresses:
                raise SafetyRefusal(f"host resolution returned no addresses for {host}") from None
        else:
            addresses = [str(address)]
        for item in addresses:
            try:
                address = ipaddress.ip_address(item)
                if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                    address = address.ipv4_mapped
            except ValueError as exc:
                raise SafetyRefusal(f"invalid resolved address for {host}") from exc
            if not (address.is_loopback or address.is_private or address.is_link_local):
                label = (
                    "global"
                    if address.is_global
                    else "unspecified"
                    if address.is_unspecified
                    else "multicast"
                    if address.is_multicast
                    else "reserved"
                )
                raise SafetyRefusal(f"host {host} resolved to a {label} address")


def parse_allowed_host(entry: str) -> tuple[str, int | None]:
    if not entry or "*" in entry or "/" in entry:
        raise ContractError(f"invalid allowed host entry: {entry}")
    if entry.startswith("["):
        close = entry.find("]")
        if close < 0:
            raise ContractError(f"invalid allowed host entry: {entry}") from None
        host = entry[1:close]
        suffix = entry[close + 1 :]
        if suffix and (not suffix.startswith(":") or not suffix[1:].isdigit()):
            raise ContractError(f"invalid allowed host entry: {entry}") from None
        port = int(suffix[1:]) if suffix else None
    elif entry.count(":") == 1:
        host, port_text = entry.rsplit(":", 1)
        if not port_text.isdigit():
            raise ContractError(f"invalid allowed host entry: {entry}") from None
        port = int(port_text)
    else:
        host, port = entry, None
    if not host or (port is not None and not 1 <= port <= 65535):
        raise ContractError(f"invalid allowed host entry: {entry}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if any(char.isspace() for char in host) or not re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*",
            host,
        ):
            raise ContractError(f"invalid allowed host entry: {entry}") from None
    return host, port

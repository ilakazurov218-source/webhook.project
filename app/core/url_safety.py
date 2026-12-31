from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

DEFAULT_PORTS = {"http": 80, "https": 443}

FORBIDDEN_HOSTNAMES = {"localhost", "localhost.localdomain"}
FORBIDDEN_HOSTNAME_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain")


class UrlNotAllowed(ValueError):
    """Raised when a webhook URL is syntactically invalid or points to a forbidden destination."""


@dataclass(frozen=True)
class ParsedWebhookUrl:
    url: str
    scheme: str
    host: str
    port: int


def parse_webhook_url(url: str) -> ParsedWebhookUrl:
    if not isinstance(url, str):
        raise UrlNotAllowed("URL must be a string")
    raw = url.strip()
    if not raw:
        raise UrlNotAllowed("URL must not be empty")
    if len(raw) > 2048:
        raise UrlNotAllowed("URL is too long (max 2048 characters)")
    if any(ch.isspace() for ch in raw):
        raise UrlNotAllowed("URL must not contain whitespace")

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise UrlNotAllowed("URL scheme must be http or https")
    if parts.username is not None or parts.password is not None:
        raise UrlNotAllowed("URL must not contain credentials")
    if parts.fragment:
        raise UrlNotAllowed("URL must not contain a fragment")
    host = parts.hostname
    if not host:
        raise UrlNotAllowed("URL must include a hostname")
    try:
        port = parts.port
    except ValueError as exc:
        raise UrlNotAllowed("URL has an invalid port") from exc
    if port is None:
        port = 443 if scheme == "https" else 80
    return ParsedWebhookUrl(url=raw, scheme=scheme, host=host, port=port)


def _parse_ip(host: str) -> IPAddress | None:
    candidate = host.strip("[]")
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _is_forbidden_ip(ip: IPAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_forbidden_ip(ip.ipv4_mapped)
    return (not ip.is_global) or ip.is_multicast


def _normalize_host(host: str) -> str:
    return host.lower().rstrip(".")


def _check_hostname_policy(host: str) -> None:
    if host in FORBIDDEN_HOSTNAMES or host.endswith(FORBIDDEN_HOSTNAME_SUFFIXES):
        raise UrlNotAllowed(f"Hostname '{host}' is not allowed (internal host)")


def _validate_addresses(addresses: Iterable[str], host: str) -> None:
    checked = False
    for address in addresses:
        checked = True
        ip = _parse_ip(address.split("%", 1)[0])
        if ip is None:
            raise UrlNotAllowed(f"Invalid IP address returned for hostname '{host}': {address}")
        if _is_forbidden_ip(ip):
            raise UrlNotAllowed(
                f"Hostname '{host}' resolves to a non-public address ({ip}); "
                "private/internal destinations are blocked"
            )
    if not checked:
        raise UrlNotAllowed(f"Could not resolve hostname '{host}'")


def _resolve_sync(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UrlNotAllowed(f"Could not resolve hostname '{host}'") from exc
    return [str(info[4][0]) for info in infos]


def _check_parsed(parsed: ParsedWebhookUrl, allow_private: bool) -> ParsedWebhookUrl:
    if allow_private:
        return parsed
    host = _normalize_host(parsed.host)
    _check_hostname_policy(host)
    literal_ip = _parse_ip(host)
    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            raise UrlNotAllowed(
                f"URL points to a non-public address ({literal_ip}); private/internal destinations are blocked"
            )
        return parsed
    _validate_addresses(_resolve_sync(host, parsed.port), host)
    return parsed


@dataclass(frozen=True)
class PinnedTarget:
    """A validated destination pinned to a concrete IP address.

    ``url`` points at the resolved IP so the HTTP client connects to the exact
    address that passed validation (no DNS rebinding between check and connect).
    ``host_header`` preserves the original Host header and ``sni_hostname``
    carries the original hostname for TLS SNI and certificate verification.
    """

    url: str
    host_header: str
    sni_hostname: str | None


def _ascii_host(host: str) -> str:
    try:
        host.encode("ascii")
        return host
    except UnicodeEncodeError:
        try:
            return host.encode("idna").decode("ascii")
        except UnicodeError:
            return host


def _format_netloc(host: str, port: int, default_port: int) -> str:
    formatted = f"[{host}]" if ":" in host else host
    return formatted if port == default_port else f"{formatted}:{port}"


def _pick_address(addresses: Iterable[str]) -> str:
    parsed: list[IPAddress] = []
    for address in addresses:
        ip = _parse_ip(address.split("%", 1)[0])
        if ip is None:
            raise UrlNotAllowed(f"Invalid IP address returned by DNS: {address}")
        parsed.append(ip)
    if not parsed:
        raise UrlNotAllowed("Could not resolve hostname")
    for ip in parsed:
        if isinstance(ip, ipaddress.IPv4Address):
            return str(ip)
    return str(parsed[0])


async def _resolve_addresses(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UrlNotAllowed(f"Could not resolve hostname '{host}'") from exc
    return [str(info[4][0]) for info in infos]


async def resolve_pinned_target(url: str, *, allow_private: bool = False) -> PinnedTarget:
    """Validate the URL and pin it to a validated IP address (anti-DNS-rebinding)."""
    parsed = parse_webhook_url(url)
    host = _normalize_host(parsed.host)
    default_port = DEFAULT_PORTS[parsed.scheme]
    ascii_host = _ascii_host(host)

    literal_ip = _parse_ip(host)
    if literal_ip is not None:
        if not allow_private:
            _check_hostname_policy(host)
            if _is_forbidden_ip(literal_ip):
                raise UrlNotAllowed(
                    f"URL points to a non-public address ({literal_ip}); "
                    "private/internal destinations are blocked"
                )
        return PinnedTarget(
            url=parsed.url,
            host_header=_format_netloc(ascii_host, parsed.port, default_port),
            sni_hostname=None,
        )

    if not allow_private:
        _check_hostname_policy(host)
    addresses = await _resolve_addresses(host, parsed.port)
    if not allow_private:
        _validate_addresses(addresses, host)
    pinned_ip = _pick_address(addresses)

    parts = urlsplit(parsed.url)
    connect_netloc = _format_netloc(pinned_ip, parsed.port, default_port)
    connect_url = urlunsplit((parsed.scheme, connect_netloc, parts.path or "/", parts.query, ""))
    return PinnedTarget(
        url=connect_url,
        host_header=_format_netloc(ascii_host, parsed.port, default_port),
        sni_hostname=ascii_host if parsed.scheme == "https" else None,
    )


def ensure_url_allowed(url: str, *, allow_private: bool = False) -> ParsedWebhookUrl:
    """Validate URL syntax and (unless allow_private) block private/internal targets."""
    return _check_parsed(parse_webhook_url(url), allow_private=allow_private)


async def ensure_url_allowed_async(url: str, *, allow_private: bool = False) -> ParsedWebhookUrl:
    """Async version used by the delivery worker right before sending."""
    parsed = parse_webhook_url(url)
    if allow_private:
        return parsed
    host = _normalize_host(parsed.host)
    _check_hostname_policy(host)
    literal_ip = _parse_ip(host)
    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            raise UrlNotAllowed(
                f"URL points to a non-public address ({literal_ip}); private/internal destinations are blocked"
            )
        return parsed
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, parsed.port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UrlNotAllowed(f"Could not resolve hostname '{host}'") from exc
    _validate_addresses([str(info[4][0]) for info in infos], host)
    return parsed

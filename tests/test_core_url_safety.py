from __future__ import annotations

import socket

import pytest

from app.core.url_safety import (
    UrlNotAllowed,
    ensure_url_allowed,
    ensure_url_allowed_async,
    parse_webhook_url,
    resolve_pinned_target,
)


def test_parse_valid_urls_and_default_ports():
    parsed = parse_webhook_url("https://example.com/hooks/incoming")
    assert (parsed.scheme, parsed.host, parsed.port) == ("https", "example.com", 443)

    parsed = parse_webhook_url("http://example.com:8080/hook?x=1")
    assert (parsed.scheme, parsed.host, parsed.port) == ("http", "example.com", 8080)

    parsed = parse_webhook_url("  https://example.com/hook  ")
    assert parsed.url == "https://example.com/hook"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "example.com/hook",
        "ftp://example.com/hook",
        "file:///etc/passwd",
        "http://user:pass@example.com/hook",
        "https://example.com/hook#fragment",
        "https://example.com/hook with space",
        "https:///no-host",
        "https://example.com:99999/hook",
        "https://example.com/" + "a" * 2100,
    ],
)
def test_parse_rejects_invalid_urls(url):
    with pytest.raises(UrlNotAllowed):
        parse_webhook_url(url)


def test_private_and_internal_urls_blocked_by_default():
    blocked = [
        "http://127.0.0.1:9000/hook",
        "http://localhost:9000/hook",
        "http://api.localhost/hook",
        "http://10.0.0.5/hook",
        "http://172.16.1.10/hook",
        "http://192.168.1.50/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/hook",
        "http://[::1]/hook",
        "http://[fe80::1]/hook",
        "http://[::ffff:127.0.0.1]/hook",
        "http://service.internal/hook",
    ]
    for url in blocked:
        with pytest.raises(UrlNotAllowed, match=r"blocked|not allowed|non-public"):
            ensure_url_allowed(url, allow_private=False)


def test_public_ip_literal_allowed_without_dns():
    parsed = ensure_url_allowed("https://93.184.216.34/hook", allow_private=False)
    assert parsed.host == "93.184.216.34"
    assert ensure_url_allowed("https://[2606:2800:220:1:248:1893:25c8:1946]/hook", allow_private=False)


def test_private_urls_allowed_when_flag_is_enabled():
    parsed = ensure_url_allowed("http://127.0.0.1:9000/hook", allow_private=True)
    assert parsed.host == "127.0.0.1"
    assert parsed.port == 9000
    assert ensure_url_allowed("http://localhost/hook", allow_private=True)


async def test_async_url_checks():
    with pytest.raises(UrlNotAllowed):
        await ensure_url_allowed_async("http://127.0.0.1:9000/hook", allow_private=False)
    with pytest.raises(UrlNotAllowed):
        await ensure_url_allowed_async("http://localhost/hook", allow_private=False)

    parsed = await ensure_url_allowed_async("http://127.0.0.1:9000/hook", allow_private=True)
    assert parsed.host == "127.0.0.1"

    parsed = await ensure_url_allowed_async("https://93.184.216.34/hook", allow_private=False)
    assert parsed.host == "93.184.216.34"


def _fake_dns(monkeypatch, records):
    calls = []

    def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        calls.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in records]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    return calls


async def test_pinned_target_https_hostname(monkeypatch):
    calls = _fake_dns(monkeypatch, ["93.184.216.34"])
    target = await resolve_pinned_target("https://hooks.example.com/v1/hook?x=1", allow_private=False)
    assert target.url == "https://93.184.216.34/v1/hook?x=1"
    assert target.host_header == "hooks.example.com"
    assert target.sni_hostname == "hooks.example.com"
    assert calls == [("hooks.example.com", 443)]


async def test_pinned_target_keeps_non_default_port(monkeypatch):
    _fake_dns(monkeypatch, ["93.184.216.34"])
    target = await resolve_pinned_target("https://hooks.example.com:8443/hook", allow_private=False)
    assert target.url == "https://93.184.216.34:8443/hook"
    assert target.host_header == "hooks.example.com:8443"
    assert target.sni_hostname == "hooks.example.com"

    target = await resolve_pinned_target("http://hooks.example.com:8080/hook", allow_private=False)
    assert target.url == "http://93.184.216.34:8080/hook"
    assert target.host_header == "hooks.example.com:8080"
    assert target.sni_hostname is None


async def test_pinned_target_prefers_ipv4_and_formats_ipv6(monkeypatch):
    def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:2800:220:1:248:1893:25c8:1946", port, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    target = await resolve_pinned_target("https://hooks.example.com/hook", allow_private=False)
    assert target.url == "https://93.184.216.34/hook"

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, family=0, type=0, proto=0, flags=0: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:2800:220:1:248:1893:25c8:1946", port, 0, 0))
        ],
    )
    target = await resolve_pinned_target("https://hooks.example.com/hook", allow_private=False)
    assert target.url == "https://[2606:2800:220:1:248:1893:25c8:1946]/hook"
    assert target.host_header == "hooks.example.com"
    assert target.sni_hostname == "hooks.example.com"


async def test_pinned_target_blocks_private_resolution_and_dns_failures(monkeypatch):
    _fake_dns(monkeypatch, ["10.0.0.5"])
    with pytest.raises(UrlNotAllowed, match="non-public"):
        await resolve_pinned_target("https://hooks.example.com/hook", allow_private=False)

    def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        raise socket.gaierror("not found")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(UrlNotAllowed, match="Could not resolve"):
        await resolve_pinned_target("https://hooks.example.com/hook", allow_private=False)


async def test_pinned_target_allows_private_hostname_only_with_flag(monkeypatch):
    _fake_dns(monkeypatch, ["172.18.0.5"])
    target = await resolve_pinned_target("http://receiver:9000/hook", allow_private=True)
    assert target.url == "http://172.18.0.5:9000/hook"
    assert target.host_header == "receiver:9000"
    assert target.sni_hostname is None


async def test_pinned_target_literal_ips(monkeypatch):
    target = await resolve_pinned_target("http://127.0.0.1:9/hook", allow_private=True)
    assert target.url == "http://127.0.0.1:9/hook"
    assert target.host_header == "127.0.0.1:9"
    assert target.sni_hostname is None

    target = await resolve_pinned_target("https://[2606:2800:220:1:248:1893:25c8:1946]/hook", allow_private=False)
    assert target.url == "https://[2606:2800:220:1:248:1893:25c8:1946]/hook"
    assert target.host_header == "[2606:2800:220:1:248:1893:25c8:1946]"

    with pytest.raises(UrlNotAllowed):
        await resolve_pinned_target("http://127.0.0.1:9/hook", allow_private=False)

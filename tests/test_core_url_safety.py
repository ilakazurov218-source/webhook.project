from __future__ import annotations

import pytest

from app.core.url_safety import (
    UrlNotAllowed,
    ensure_url_allowed,
    ensure_url_allowed_async,
    parse_webhook_url,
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

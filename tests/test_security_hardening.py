from __future__ import annotations

import json

import httpx


async def test_security_headers_present_on_success_and_error(api):
    response = await api.client.get("/healthz")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert "strict-transport-security" not in response.headers
    assert response.headers["x-request-id"]

    unauth = await api.client.get("/v1/me")
    assert unauth.status_code == 401
    assert unauth.headers["x-content-type-options"] == "nosniff"
    assert unauth.headers["x-frame-options"] == "DENY"
    assert unauth.headers["x-request-id"]


async def test_docs_available_in_development(api):
    assert (await api.client.get("/docs")).status_code == 200
    assert (await api.client.get("/redoc")).status_code == 200
    assert (await api.client.get("/openapi.json")).status_code == 200


async def test_body_size_limit_rejects_large_request(monkeypatch, settings_factory):
    import app.main as main_module

    settings = settings_factory(max_request_body_bytes=128)
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    app = main_module.create_app()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        big = json.dumps({"type": "invoice.paid", "data": {"blob": "x" * 500}})
        response = await client.post(
            "/v1/events", content=big, headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "payload_too_large"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["x-request-id"]

        small = json.dumps({"type": "invoice.paid", "data": {"ok": True}})
        assert len(small) <= 128
        response = await client.post(
            "/v1/events", content=small, headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 401


async def test_body_size_limit_blocks_streamed_body_without_content_length():
    from app.core.middleware import BodySizeLimitMiddleware

    async def inner_app(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] == "http.request" and not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = BodySizeLimitMiddleware(inner_app, max_bytes=10)
    chunks = [
        {"type": "http.request", "body": b"123456", "more_body": True},
        {"type": "http.request", "body": b"789012", "more_body": False},
    ]
    sent: list[dict] = []

    async def receive():
        return chunks.pop(0)

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "http_version": "1.1",
        "scheme": "http",
    }
    await middleware(scope, receive, send)
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"])["error"]["code"] == "payload_too_large"


async def test_docs_disabled_in_production(monkeypatch, settings_factory):
    import app.main as main_module

    settings = settings_factory(environment="production", expose_docs=False)
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    app = main_module.create_app()
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.openapi_url is None

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/redoc")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
        health = await client.get("/healthz")
        assert health.status_code == 200
        assert health.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
        assert health.headers["x-content-type-options"] == "nosniff"


async def test_docs_can_be_explicitly_exposed_in_production(monkeypatch, settings_factory):
    import app.main as main_module

    settings = settings_factory(environment="production", expose_docs=True)
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    app = main_module.create_app()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/docs")).status_code == 200
        assert (await client.get("/openapi.json")).status_code == 200
        health = await client.get("/healthz")
        assert health.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"

from __future__ import annotations

from uuid import UUID

from app.core.security import decrypt_secret
from app.db.models import Endpoint
from tests.helpers import auth_headers, create_tenant_with_key


async def _create_endpoint(client, key: str, **overrides):
    payload = {"name": "Orders", "url": "http://127.0.0.1:9000/hook", "event_types": ["*"]}
    payload.update(overrides)
    return await client.post("/v1/endpoints", json=payload, headers=auth_headers(key))


async def test_missing_and_invalid_api_key(api_factory):
    api = await api_factory()

    response = await api.client.get("/v1/endpoints")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.headers.get("www-authenticate") == "Bearer"

    response = await api.client.get("/v1/endpoints", headers={"Authorization": "Basic abc"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"

    response = await api.client.get("/v1/endpoints", headers=auth_headers("whk_wrong_key_value"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"

    response = await api.client.get("/v1/endpoints", headers=auth_headers("not-a-prefixed-key"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


async def test_me_returns_tenant_and_api_key_info(api_factory):
    api = await api_factory()
    tenant_id, key = await create_tenant_with_key(api.sessionmaker, name="Acme Inc")

    response = await api.client.get("/v1/me", headers=auth_headers(key))
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(tenant_id)
    assert body["name"] == "Acme Inc"
    assert body["api_key"]["key_prefix"] == key[:12]
    assert body["api_key"]["last_used_at"] is not None
    assert body["api_key"]["name"] == "default"


async def test_endpoint_lifecycle(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)

    response = await _create_endpoint(
        api.client,
        key,
        name="Orders",
        url="https://example.com/hooks",
        event_types=["invoice.*", "order.created"],
        description="Main receiver",
    )
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["name"] == "Orders"
    assert created["enabled"] is True
    assert created["event_types"] == ["invoice.*", "order.created"]
    assert created["consecutive_failures"] == 0
    assert created["disabled_at"] is None
    assert created["secret"].startswith("whsec_")
    endpoint_id = created["id"]
    secret = created["secret"]

    async with api.sessionmaker() as session:
        stored = await session.get(Endpoint, UUID(endpoint_id))
        assert stored.secret_encrypted != secret
        assert decrypt_secret(stored.secret_encrypted, api.settings.app_secret) == secret

    response = await api.client.get("/v1/endpoints", headers=headers)
    assert response.status_code == 200
    page = response.json()
    assert page["total"] == 1
    assert page["limit"] == 50
    assert page["offset"] == 0
    item = page["items"][0]
    assert item["id"] == endpoint_id
    assert "secret" not in item
    assert "secret_encrypted" not in item

    response = await api.client.get(f"/v1/endpoints/{endpoint_id}", headers=headers)
    assert response.status_code == 200
    assert "secret" not in response.json()

    response = await api.client.patch(
        f"/v1/endpoints/{endpoint_id}",
        headers=headers,
        json={
            "name": "Orders v2",
            "event_types": ["order.*"],
            "description": None,
            "url": "https://example.com/hooks/v2",
        },
    )
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["name"] == "Orders v2"
    assert updated["event_types"] == ["order.*"]
    assert updated["description"] is None
    assert updated["url"] == "https://example.com/hooks/v2"

    response = await api.client.post(
        f"/v1/endpoints/{endpoint_id}/rotate-secret", headers=headers
    )
    assert response.status_code == 200
    rotated = response.json()
    assert rotated["secret"].startswith("whsec_")
    assert rotated["secret"] != secret
    async with api.sessionmaker() as session:
        stored = await session.get(Endpoint, UUID(endpoint_id))
        assert decrypt_secret(stored.secret_encrypted, api.settings.app_secret) == rotated["secret"]

    response = await api.client.delete(f"/v1/endpoints/{endpoint_id}", headers=headers)
    assert response.status_code == 204

    response = await api.client.get(f"/v1/endpoints/{endpoint_id}", headers=headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"

    response = await api.client.get("/v1/endpoints", headers=headers)
    assert response.json()["total"] == 0


async def test_disable_endpoint_fails_pending_deliveries_and_enable_resets(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)
    endpoint = (await _create_endpoint(api.client, key)).json()

    response = await api.client.post(
        "/v1/events", headers=headers, json={"type": "invoice.paid", "data": {}}
    )
    delivery_id = response.json()["delivery_ids"][0]

    async with api.sessionmaker() as session:
        stored = await session.get(Endpoint, UUID(endpoint["id"]))
        stored.consecutive_failures = 5
        await session.commit()

    response = await api.client.patch(
        f"/v1/endpoints/{endpoint['id']}", headers=headers, json={"enabled": False}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is False
    assert body["disabled_reason"] == "disabled_by_user"
    assert body["disabled_at"] is not None

    response = await api.client.get(f"/v1/deliveries/{delivery_id}", headers=headers)
    delivery = response.json()
    assert delivery["status"] == "failed"
    assert delivery["last_error"] == "endpoint_disabled"
    assert delivery["next_attempt_at"] is None

    response = await api.client.patch(
        f"/v1/endpoints/{endpoint['id']}", headers=headers, json={"enabled": True}
    )
    body = response.json()
    assert body["enabled"] is True
    assert body["disabled_reason"] is None
    assert body["disabled_at"] is None
    assert body["consecutive_failures"] == 0


async def test_endpoint_url_validation_and_private_url_blocking(api_factory):
    api = await api_factory(webhook_allow_private_urls=False)
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)

    for bad_url in (
        "ftp://example.com/hook",
        "example.com/hook",
        "https://user:pass@example.com/hook",
        "https://example.com/hook#frag",
    ):
        response = await _create_endpoint(api.client, key, url=bad_url)
        assert response.status_code == 422, bad_url
        assert response.json()["error"]["code"] == "validation_error"

    for private_url in (
        "http://127.0.0.1:8080/hook",
        "http://localhost:8080/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/hook",
        "http://192.168.0.10/hook",
    ):
        response = await _create_endpoint(api.client, key, url=private_url)
        assert response.status_code == 422, private_url
        assert response.json()["error"]["code"] == "invalid_webhook_url"

    response = await _create_endpoint(api.client, key, url="https://93.184.216.34/hook")
    assert response.status_code == 201

    endpoint = response.json()
    response = await api.client.patch(
        f"/v1/endpoints/{endpoint['id']}",
        headers=headers,
        json={"url": "http://192.168.0.10/hook"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_webhook_url"


async def test_endpoint_pagination_and_enabled_filter(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)

    ids = []
    for index in range(3):
        response = await _create_endpoint(
            api.client, key, name=f"ep{index}", enabled=index != 1
        )
        assert response.status_code == 201
        ids.append(response.json()["id"])

    page = (await api.client.get("/v1/endpoints?limit=2", headers=headers)).json()
    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert page["limit"] == 2

    page = (await api.client.get("/v1/endpoints?limit=2&offset=2", headers=headers)).json()
    assert page["total"] == 3
    assert len(page["items"]) == 1
    assert page["offset"] == 2

    page = (await api.client.get("/v1/endpoints?enabled=false", headers=headers)).json()
    assert page["total"] == 1
    assert page["items"][0]["id"] == ids[1]

    response = await api.client.get("/v1/endpoints?limit=0", headers=headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_tenant_isolation(api_factory):
    api = await api_factory()
    _, key1 = await create_tenant_with_key(api.sessionmaker, name="T1")
    _, key2 = await create_tenant_with_key(api.sessionmaker, name="T2")
    h1, h2 = auth_headers(key1), auth_headers(key2)

    endpoint = (await _create_endpoint(api.client, key1)).json()
    event = (
        await api.client.post(
            "/v1/events", headers=h1, json={"type": "invoice.paid", "data": {}}
        )
    ).json()
    delivery_id = event["delivery_ids"][0]

    assert (await api.client.get("/v1/endpoints", headers=h2)).json()["total"] == 0
    assert (await api.client.get(f"/v1/endpoints/{endpoint['id']}", headers=h2)).status_code == 404
    assert (
        await api.client.patch(f"/v1/endpoints/{endpoint['id']}", headers=h2, json={"name": "hack"})
    ).status_code == 404
    assert (await api.client.delete(f"/v1/endpoints/{endpoint['id']}", headers=h2)).status_code == 404
    assert (
        await api.client.post(f"/v1/endpoints/{endpoint['id']}/rotate-secret", headers=h2)
    ).status_code == 404
    assert (
        await api.client.post(f"/v1/endpoints/{endpoint['id']}/ping", headers=h2)
    ).status_code == 404
    assert (await api.client.get(f"/v1/events/{event['id']}", headers=h2)).status_code == 404
    assert (await api.client.get("/v1/events", headers=h2)).json()["total"] == 0
    assert (await api.client.get(f"/v1/deliveries/{delivery_id}", headers=h2)).status_code == 404
    assert (
        await api.client.post(f"/v1/deliveries/{delivery_id}/replay", headers=h2)
    ).status_code == 404
    assert (await api.client.get("/v1/deliveries", headers=h2)).json()["total"] == 0


async def test_rate_limit_per_api_key(api_factory):
    api = await api_factory(rate_limit_per_minute=2)
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)

    for _ in range(2):
        response = await api.client.get("/v1/me", headers=headers)
        assert response.status_code == 200

    response = await api.client.get("/v1/me", headers=headers)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "rate_limited"
    assert response.headers["x-ratelimit-limit"] == "2"
    assert response.headers["x-ratelimit-remaining"] == "0"
    assert int(response.headers["retry-after"]) >= 1


async def test_health_and_readiness(api_factory):
    api = await api_factory()

    response = await api.client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "Hookstream"
    assert body["environment"] == "test"

    response = await api.client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": "ok", "redis": "ok"}

    class BrokenRedis:
        async def ping(self):
            raise ConnectionError("redis is down")

    api.app.state.redis = BrokenRedis()
    response = await api.client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["redis"].startswith("error: ConnectionError")

    response = await api.client.get("/healthz", headers={"X-Request-ID": "req-123"})
    assert response.headers["x-request-id"] == "req-123"
    response = await api.client.get("/healthz")
    assert len(response.headers["x-request-id"]) == 32

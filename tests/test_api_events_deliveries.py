from __future__ import annotations

from uuid import UUID, uuid4

from app.db.models import Delivery, DeliveryStatus, utcnow
from tests.helpers import auth_headers, create_tenant_with_key


async def _endpoint(client, key: str, **overrides):
    payload = {"name": "ep", "url": "http://127.0.0.1:9000/hook", "event_types": ["*"]}
    payload.update(overrides)
    response = await client.post("/v1/endpoints", json=payload, headers=auth_headers(key))
    assert response.status_code == 201, response.text
    return response.json()


async def test_event_routing_fanout_and_delivery_details(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)

    ep_inv = await _endpoint(
        api.client, key, name="invoices", event_types=["invoice.*"], url="http://127.0.0.1:9001/inv"
    )
    ep_order = await _endpoint(
        api.client, key, name="orders", event_types=["order.created"], url="http://127.0.0.1:9002/orders"
    )

    response = await api.client.post(
        "/v1/events",
        headers=headers,
        json={"type": "invoice.paid", "data": {"id": "in_1", "amount": 500}},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "invoice.paid"
    assert body["data"] == {"id": "in_1", "amount": 500}
    assert body["idempotency_key"] is None
    assert len(body["delivery_ids"]) == 1
    event_id = body["id"]
    delivery_id = body["delivery_ids"][0]

    assert len(api.queue.calls) == 1
    call = api.queue.calls[0]
    assert call["function"] == "deliver_webhook"
    assert call["args"] == (delivery_id,)
    assert call["kwargs"] == {}

    response = await api.client.get(f"/v1/deliveries/{delivery_id}", headers=headers)
    assert response.status_code == 200
    detail = response.json()
    assert detail["status"] == "pending"
    assert detail["endpoint_id"] == ep_inv["id"]
    assert detail["event_id"] == event_id
    assert detail["attempts"] == []
    assert detail["attempt_count"] == 0
    assert detail["max_attempts"] == api.settings.webhook_max_attempts
    assert detail["next_attempt_at"] is not None
    assert detail["event"]["id"] == event_id
    assert detail["event"]["type"] == "invoice.paid"
    assert detail["endpoint"]["name"] == "invoices"
    assert detail["endpoint"]["url"] == "http://127.0.0.1:9001/inv"
    assert detail["endpoint"]["enabled"] is True

    response = await api.client.get(f"/v1/events/{event_id}", headers=headers)
    assert response.status_code == 200
    event_detail = response.json()
    assert [delivery["id"] for delivery in event_detail["deliveries"]] == [delivery_id]

    response = await api.client.post(
        "/v1/events", headers=headers, json={"type": "order.created", "data": {"order": 1}}
    )
    assert response.status_code == 201
    order_delivery_id = response.json()["delivery_ids"][0]
    detail = (
        await api.client.get(f"/v1/deliveries/{order_delivery_id}", headers=headers)
    ).json()
    assert detail["endpoint_id"] == ep_order["id"]

    response = await api.client.post(
        "/v1/events", headers=headers, json={"type": "user.signup", "data": {}}
    )
    assert response.status_code == 201
    assert response.json()["delivery_ids"] == []
    assert len(api.queue.calls) == 2

    await _endpoint(api.client, key, name="all", event_types=["*"], url="http://127.0.0.1:9003/all")
    response = await api.client.post(
        "/v1/events", headers=headers, json={"type": "invoice.paid", "data": {}}
    )
    assert response.status_code == 201
    assert len(response.json()["delivery_ids"]) == 2


async def test_event_idempotency_body_and_header(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)
    await _endpoint(api.client, key)

    payload = {"type": "invoice.paid", "data": {"n": 1}, "idempotency_key": "evt-123"}
    first = await api.client.post("/v1/events", headers=headers, json=payload)
    assert first.status_code == 201
    second = await api.client.post("/v1/events", headers=headers, json=payload)
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["delivery_ids"] == first.json()["delivery_ids"]
    assert second.json()["idempotency_key"] == "evt-123"
    assert len(api.queue.calls) == 1
    assert (await api.client.get("/v1/events", headers=headers)).json()["total"] == 1

    header_headers = {**headers, "Idempotency-Key": "hdr-1"}
    third = await api.client.post(
        "/v1/events", headers=header_headers, json={"type": "invoice.paid", "data": {"n": 2}}
    )
    assert third.status_code == 201
    assert third.json()["idempotency_key"] == "hdr-1"
    fourth = await api.client.post(
        "/v1/events", headers=header_headers, json={"type": "invoice.paid", "data": {"n": 2}}
    )
    assert fourth.status_code == 200
    assert fourth.json()["id"] == third.json()["id"]
    assert len(api.queue.calls) == 2

    fifth = await api.client.post(
        "/v1/events",
        headers=headers,
        json={"type": "invoice.paid", "data": {"n": 1}, "idempotency_key": "evt-456"},
    )
    assert fifth.status_code == 201
    assert fifth.json()["id"] != first.json()["id"]


async def test_explicit_endpoint_ids_and_errors(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)
    ep_order = await _endpoint(api.client, key, name="orders", event_types=["order.created"])
    ep_disabled = await _endpoint(api.client, key, name="off", enabled=False)

    response = await api.client.post(
        "/v1/events",
        headers=headers,
        json={
            "type": "unrelated.event",
            "data": {},
            "endpoint_ids": [ep_order["id"], ep_order["id"]],
        },
    )
    assert response.status_code == 201
    assert len(response.json()["delivery_ids"]) == 1
    detail = (
        await api.client.get(f"/v1/deliveries/{response.json()['delivery_ids'][0]}", headers=headers)
    ).json()
    assert detail["endpoint_id"] == ep_order["id"]

    unknown = str(uuid4())
    response = await api.client.post(
        "/v1/events",
        headers=headers,
        json={"type": "unrelated.event", "data": {}, "endpoint_ids": [unknown]},
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "unknown_endpoints"
    assert error["details"]["missing_endpoint_ids"] == [unknown]

    response = await api.client.post(
        "/v1/events",
        headers=headers,
        json={"type": "unrelated.event", "data": {}, "endpoint_ids": [ep_disabled["id"]]},
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "inactive_endpoints"
    assert error["details"]["disabled_endpoint_ids"] == [ep_disabled["id"]]


async def test_event_validation_and_payload_limit(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)

    for payload in (
        {"type": "Bad Type!", "data": {}},
        {"type": "ok.type", "data": [1, 2]},
        {"type": "ok.type", "data": {}, "endpoint_ids": []},
        {"type": "ok.type", "data": {}, "idempotency_key": "   "},
    ):
        response = await api.client.post("/v1/events", headers=headers, json=payload)
        assert response.status_code == 422, payload
        assert response.json()["error"]["code"] == "validation_error"

    response = await api.client.post(
        "/v1/events", headers={**headers, "Idempotency-Key": "   "}, json={"type": "ok.type", "data": {}}
    )
    assert response.status_code == 422

    small_api = await api_factory(webhook_payload_max_bytes=64)
    response = await small_api.client.post(
        "/v1/events", headers=headers, json={"type": "ok.type", "data": {"blob": "x" * 200}}
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_replay_rules(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)
    endpoint = await _endpoint(api.client, key)

    event = (
        await api.client.post(
            "/v1/events", headers=headers, json={"type": "invoice.paid", "data": {"x": 1}}
        )
    ).json()
    delivery_id = event["delivery_ids"][0]

    response = await api.client.post(f"/v1/deliveries/{delivery_id}/replay", headers=headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "delivery_in_progress"

    async with api.sessionmaker() as session:
        delivery = await session.get(Delivery, UUID(delivery_id))
        delivery.status = DeliveryStatus.SUCCEEDED
        delivery.attempt_count = 1
        delivery.succeeded_at = utcnow()
        await session.commit()

    api.queue.reset()
    response = await api.client.post(f"/v1/deliveries/{delivery_id}/replay", headers=headers)
    assert response.status_code == 201, response.text
    replayed = response.json()
    assert replayed["id"] != delivery_id
    assert replayed["status"] == "pending"
    assert replayed["event_id"] == event["id"]
    assert replayed["endpoint_id"] == endpoint["id"]
    assert replayed["attempt_count"] == 0
    assert len(api.queue.calls) == 1
    assert api.queue.calls[0]["args"] == (replayed["id"],)

    old = (await api.client.get(f"/v1/deliveries/{delivery_id}", headers=headers)).json()
    assert old["status"] == "succeeded"

    response = await api.client.patch(
        f"/v1/endpoints/{endpoint['id']}", headers=headers, json={"enabled": False}
    )
    assert response.status_code == 200
    response = await api.client.post(f"/v1/deliveries/{delivery_id}/replay", headers=headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "endpoint_disabled"

    response = await api.client.post(f"/v1/deliveries/{uuid4()}/replay", headers=headers)
    assert response.status_code == 404


async def test_delivery_and_event_listing_filters(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)
    ep_a = await _endpoint(api.client, key, name="a", event_types=["a.*"], url="http://127.0.0.1:9010/a")
    ep_b = await _endpoint(api.client, key, name="b", event_types=["b.*"], url="http://127.0.0.1:9011/b")

    e1 = (await api.client.post("/v1/events", headers=headers, json={"type": "a.one", "data": {}})).json()
    e2 = (await api.client.post("/v1/events", headers=headers, json={"type": "b.two", "data": {}})).json()
    e3 = (await api.client.post("/v1/events", headers=headers, json={"type": "a.three", "data": {}})).json()
    d1, d2, d3 = e1["delivery_ids"][0], e2["delivery_ids"][0], e3["delivery_ids"][0]

    page = (await api.client.get("/v1/deliveries", headers=headers)).json()
    assert page["total"] == 3
    assert {item["id"] for item in page["items"]} == {d1, d2, d3}

    page = (await api.client.get(f"/v1/deliveries?endpoint_id={ep_a['id']}", headers=headers)).json()
    assert page["total"] == 2
    assert {item["id"] for item in page["items"]} == {d1, d3}

    page = (await api.client.get(f"/v1/deliveries?event_id={e2['id']}", headers=headers)).json()
    assert page["total"] == 1
    assert page["items"][0]["id"] == d2
    assert page["items"][0]["endpoint_id"] == ep_b["id"]

    page = (await api.client.get("/v1/deliveries?status=pending", headers=headers)).json()
    assert page["total"] == 3
    page = (await api.client.get("/v1/deliveries?status=succeeded", headers=headers)).json()
    assert page["total"] == 0

    page = (await api.client.get("/v1/deliveries?limit=2&offset=2", headers=headers)).json()
    assert page["total"] == 3
    assert len(page["items"]) == 1

    page = (await api.client.get("/v1/deliveries?status=nonsense", headers=headers))
    assert page.status_code == 422

    response = await api.client.get("/v1/events?type=a.one", headers=headers)
    page = response.json()
    assert page["total"] == 1
    assert page["items"][0]["id"] == e1["id"]
    assert page["items"][0]["data"] == {}

    page = (await api.client.get("/v1/events", headers=headers)).json()
    assert page["total"] == 3


async def test_ping_endpoint(api_factory):
    api = await api_factory()
    _, key = await create_tenant_with_key(api.sessionmaker)
    headers = auth_headers(key)
    ep = await _endpoint(api.client, key, name="ping-me", event_types=["invoice.*"])
    ep_disabled = await _endpoint(api.client, key, name="off", enabled=False)

    response = await api.client.post(f"/v1/endpoints/{ep['id']}/ping", headers=headers)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "endpoint.ping"
    assert len(body["delivery_ids"]) == 1
    delivery = (
        await api.client.get(f"/v1/deliveries/{body['delivery_ids'][0]}", headers=headers)
    ).json()
    assert delivery["endpoint_id"] == ep["id"]
    assert delivery["event"]["type"] == "endpoint.ping"
    event_detail = (await api.client.get(f"/v1/events/{body['id']}", headers=headers)).json()
    assert event_detail["data"]["endpoint_id"] == ep["id"]
    assert event_detail["data"]["message"] == "Test event from Hookstream"

    response = await api.client.post(f"/v1/endpoints/{ep_disabled['id']}/ping", headers=headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "endpoint_disabled"

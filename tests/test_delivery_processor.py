from __future__ import annotations

import json
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.security import verify_signature
from app.db.models import Delivery, DeliveryAttempt, DeliveryStatus, Endpoint, utcnow
from app.services.delivery_processor import as_utc, process_delivery
from tests.helpers import FakeQueue, seed_event


def make_http(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


async def load_delivery(sessionmaker, delivery_id):
    async with sessionmaker() as session:
        result = await session.execute(
            select(Delivery)
            .options(selectinload(Delivery.attempts))
            .where(Delivery.id == delivery_id)
        )
        return result.scalar_one()


async def load_endpoint(sessionmaker, endpoint_id) -> Endpoint:
    async with sessionmaker() as session:
        return await session.get(Endpoint, endpoint_id)


async def run(db, settings, delivery_id, handler, redis=None, queue=None):
    client = make_http(handler)
    redis = redis if redis is not None else FakeRedis()
    queue = queue if queue is not None else FakeQueue()
    try:
        result = await process_delivery(
            session_factory=db.sessionmaker,
            http=client,
            redis=redis,
            queue=queue,
            settings=settings,
            delivery_id=delivery_id,
        )
    finally:
        await client.aclose()
    return result, queue


async def test_successful_delivery_signs_payload_and_resets_failures(db, settings_factory):
    settings = settings_factory()
    seed = await seed_event(
        db.sessionmaker,
        settings,
        consecutive_failures=7,
        max_attempts=3,
        data={"amount": 4200, "currency": "usd"},
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="ok")

    result, queue = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "succeeded"
    assert queue.calls == []
    assert len(requests) == 1

    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "http://127.0.0.1:9/hook"
    assert request.headers["content-type"] == "application/json"
    assert request.headers["user-agent"] == settings.webhook_user_agent
    assert request.headers["x-webhook-id"] == str(seed.event_id)
    assert request.headers["x-webhook-delivery"] == str(seed.delivery_ids[0])
    assert request.headers["x-webhook-attempt"] == "1"

    timestamp = int(request.headers["x-webhook-timestamp"])
    assert abs(timestamp - int(utcnow().timestamp())) <= 5
    body = json.loads(request.content)
    assert body["id"] == str(seed.event_id)
    assert body["type"] == "invoice.paid"
    assert body["data"] == {"amount": 4200, "currency": "usd"}
    assert "created_at" in body
    expected_body = json.dumps(body, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
    assert request.content == expected_body
    assert verify_signature(
        seed.endpoint_secret, timestamp, request.content, request.headers["x-webhook-signature"]
    )

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    assert delivery.status == DeliveryStatus.SUCCEEDED
    assert delivery.attempt_count == 1
    assert delivery.succeeded_at is not None
    assert delivery.last_attempt_at is not None
    assert delivery.next_attempt_at is None
    assert delivery.last_error is None
    assert len(delivery.attempts) == 1
    attempt = delivery.attempts[0]
    assert attempt.attempt_number == 1
    assert attempt.response_status == 200
    assert attempt.response_body == "ok"
    assert attempt.error is None
    assert attempt.duration_ms is not None and attempt.duration_ms >= 0

    endpoint = await load_endpoint(db.sessionmaker, seed.endpoint_id)
    assert endpoint.consecutive_failures == 0


async def test_failed_attempt_schedules_retry_with_backoff(db, settings_factory):
    settings = settings_factory(
        webhook_max_attempts=3, webhook_backoff_base_seconds=30.0, webhook_backoff_jitter=0.0
    )
    seed = await seed_event(db.sessionmaker, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    result, queue = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "retrying"

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    assert delivery.status == DeliveryStatus.RETRYING
    assert delivery.attempt_count == 1
    assert delivery.last_error == "http_500"
    assert delivery.succeeded_at is None
    assert delivery.last_attempt_at is not None
    assert delivery.next_attempt_at is not None
    delta = (as_utc(delivery.next_attempt_at) - utcnow()).total_seconds()
    assert 25.0 <= delta <= 35.0

    assert len(delivery.attempts) == 1
    attempt = delivery.attempts[0]
    assert attempt.attempt_number == 1
    assert attempt.response_status == 500
    assert attempt.response_body == "server error"
    assert attempt.error == "http_500"

    endpoint = await load_endpoint(db.sessionmaker, seed.endpoint_id)
    assert endpoint.consecutive_failures == 1
    assert endpoint.enabled is True

    assert len(queue.calls) == 1
    call = queue.calls[0]
    assert call["function"] == "deliver_webhook"
    assert call["args"] == (str(seed.delivery_ids[0]),)
    assert call["kwargs"]["_defer_by"] == pytest.approx(30.0)


async def test_not_due_delivery_is_skipped(db, settings_factory):
    settings = settings_factory(
        webhook_max_attempts=3, webhook_backoff_base_seconds=300.0, webhook_backoff_jitter=0.0
    )
    seed = await seed_event(db.sessionmaker, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="nope")

    redis = FakeRedis()
    queue = FakeQueue()
    first, _ = await run(db, settings, seed.delivery_ids[0], handler, redis=redis, queue=queue)
    assert first == "retrying"
    assert len(queue.calls) == 1

    second, _ = await run(db, settings, seed.delivery_ids[0], handler, redis=redis, queue=queue)
    assert second == "not_due"
    assert len(queue.calls) == 1

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    assert delivery.attempt_count == 1
    assert len(delivery.attempts) == 1
    assert delivery.status == DeliveryStatus.RETRYING


async def test_exhausted_retries_and_auto_disable_endpoint(db, settings_factory):
    settings = settings_factory(
        webhook_max_attempts=2,
        webhook_backoff_base_seconds=0.0,
        webhook_backoff_jitter=0.0,
        endpoint_failure_threshold=2,
    )
    seed = await seed_event(db.sessionmaker, settings, deliveries=2)
    first_id, second_id = seed.delivery_ids

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    redis = FakeRedis()
    queue = FakeQueue()

    first, _ = await run(db, settings, first_id, handler, redis=redis, queue=queue)
    assert first == "retrying"
    assert len(queue.calls) == 1
    endpoint = await load_endpoint(db.sessionmaker, seed.endpoint_id)
    assert endpoint.consecutive_failures == 1
    assert endpoint.enabled is True

    second, _ = await run(db, settings, first_id, handler, redis=redis, queue=queue)
    assert second == "failed"
    assert len(queue.calls) == 1

    delivery = await load_delivery(db.sessionmaker, first_id)
    assert delivery.status == DeliveryStatus.FAILED
    assert delivery.attempt_count == 2
    assert delivery.next_attempt_at is None
    assert delivery.last_error == "http_503"
    assert [attempt.attempt_number for attempt in delivery.attempts] == [1, 2]
    assert all(attempt.response_status == 503 for attempt in delivery.attempts)

    other = await load_delivery(db.sessionmaker, second_id)
    assert other.status == DeliveryStatus.FAILED
    assert other.last_error == "endpoint_disabled"
    assert other.next_attempt_at is None
    assert other.attempt_count == 0

    endpoint = await load_endpoint(db.sessionmaker, seed.endpoint_id)
    assert endpoint.enabled is False
    assert endpoint.consecutive_failures == 2
    assert endpoint.disabled_reason == "auto_disabled_after_failures"
    assert endpoint.disabled_at is not None

    third, _ = await run(db, settings, first_id, handler, redis=redis, queue=queue)
    assert third == "skipped"
    assert len(queue.calls) == 1

    delivery = await load_delivery(db.sessionmaker, first_id)
    assert delivery.attempt_count == 2


async def test_connection_error_is_recorded_and_retried(db, settings_factory):
    settings = settings_factory(
        webhook_max_attempts=3, webhook_backoff_base_seconds=30.0, webhook_backoff_jitter=0.0
    )
    seed = await seed_event(db.sessionmaker, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    result, queue = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "retrying"
    assert len(queue.calls) == 1

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    assert delivery.status == DeliveryStatus.RETRYING
    assert delivery.last_error is not None and "ConnectError" in delivery.last_error
    attempt = delivery.attempts[0]
    assert attempt.response_status is None
    assert attempt.response_body is None
    assert attempt.error is not None and "ConnectError" in attempt.error
    assert attempt.duration_ms is not None and attempt.duration_ms >= 0


async def test_redirect_is_treated_as_failure_and_not_followed(db, settings_factory):
    settings = settings_factory(
        webhook_max_attempts=3, webhook_backoff_base_seconds=30.0, webhook_backoff_jitter=0.0
    )
    seed = await seed_event(db.sessionmaker, settings)
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:9/elsewhere"})

    result, _ = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "retrying"
    assert urls == ["http://127.0.0.1:9/hook"]

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    assert delivery.attempts[0].response_status == 302
    assert delivery.attempts[0].error == "http_302"
    assert delivery.last_error == "http_302"


async def test_hostname_destination_is_pinned_to_validated_ip(db, settings_factory, monkeypatch):
    import socket

    settings = settings_factory(
        webhook_allow_private_urls=False, webhook_max_attempts=3, webhook_backoff_jitter=0.0
    )
    seed = await seed_event(
        db.sessionmaker, settings, url="https://hooks.example.com/v1/hook?x=1"
    )

    def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="ok")

    result, _ = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "succeeded"
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://93.184.216.34/v1/hook?x=1"
    assert request.headers["host"] == "hooks.example.com"
    assert request.extensions.get("sni_hostname") == "hooks.example.com"


async def test_hostname_resolving_to_private_ip_is_blocked(db, settings_factory, monkeypatch):
    import socket

    settings = settings_factory(
        webhook_allow_private_urls=False, webhook_max_attempts=3, webhook_backoff_jitter=0.0
    )
    seed = await seed_event(db.sessionmaker, settings, url="https://rebind.example.com/hook")

    def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, text="should not happen")

    result, _ = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "retrying"
    assert sent == []
    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    attempt = delivery.attempts[0]
    assert attempt.response_status is None
    assert attempt.error is not None and attempt.error.startswith("blocked_url")


async def test_private_destination_blocked_at_send_time(db, settings_factory):
    settings = settings_factory(
        webhook_allow_private_urls=False,
        webhook_max_attempts=3,
        webhook_backoff_base_seconds=30.0,
        webhook_backoff_jitter=0.0,
    )
    seed = await seed_event(db.sessionmaker, settings, url="http://127.0.0.1:9/hook")
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, text="should not happen")

    result, queue = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "retrying"
    assert sent == []
    assert len(queue.calls) == 1

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    attempt = delivery.attempts[0]
    assert attempt.response_status is None
    assert attempt.error is not None and attempt.error.startswith("blocked_url")
    assert delivery.last_error is not None and delivery.last_error.startswith("blocked_url")


async def test_disabled_endpoint_marks_delivery_failed_without_attempt(db, settings_factory):
    settings = settings_factory()
    seed = await seed_event(db.sessionmaker, settings, enabled=False)
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    result, queue = await run(db, settings, seed.delivery_ids[0], handler)
    assert result == "endpoint_disabled"
    assert sent == []
    assert queue.calls == []

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    assert delivery.status == DeliveryStatus.FAILED
    assert delivery.last_error == "endpoint_disabled"
    assert delivery.next_attempt_at is None
    assert delivery.attempt_count == 0
    async with db.sessionmaker() as session:
        attempts = (
            await session.execute(
                select(func.count(DeliveryAttempt.id)).where(
                    DeliveryAttempt.delivery_id == seed.delivery_ids[0]
                )
            )
        ).scalar_one()
        assert attempts == 0


async def test_locked_delivery_is_skipped(db, settings_factory):
    settings = settings_factory()
    seed = await seed_event(db.sessionmaker, settings)
    redis = FakeRedis()
    await redis.set(f"lock:delivery:{seed.delivery_ids[0]}", "someone-else", ex=30)
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    result, queue = await run(db, settings, seed.delivery_ids[0], handler, redis=redis)
    assert result == "locked"
    assert sent == []
    assert queue.calls == []

    delivery = await load_delivery(db.sessionmaker, seed.delivery_ids[0])
    assert delivery.status == DeliveryStatus.PENDING
    assert delivery.attempt_count == 0
    lock_value = await redis.get(f"lock:delivery:{seed.delivery_ids[0]}")
    assert lock_value in (b"someone-else", "someone-else")


async def test_missing_delivery_returns_not_found(db, settings_factory):
    settings = settings_factory()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    result, queue = await run(db, settings, uuid4(), handler)
    assert result == "not_found"
    assert queue.calls == []


async def test_worker_task_and_sweep_task_wrappers(db, settings_factory):
    from app.worker.tasks import deliver_webhook, sweep_deliveries

    settings = settings_factory()
    seed = await seed_event(db.sessionmaker, settings)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok")

    client = make_http(handler)
    redis = FakeRedis()
    queue = FakeQueue()
    ctx = {
        "settings": settings,
        "sessionmaker": db.sessionmaker,
        "http": client,
        "redis": redis,
        "queue": queue,
    }
    try:
        result = await deliver_webhook(ctx, str(seed.delivery_ids[0]))
        assert result == "succeeded"

        pending_seed = await seed_event(
            db.sessionmaker, settings, next_attempt_at=utcnow() - timedelta(seconds=5)
        )
        sweep_result = await sweep_deliveries(ctx)
        assert sweep_result["due"] == 1
        assert sweep_result["enqueued"] == 1
        assert queue.calls[-1]["function"] == "deliver_webhook"
        assert queue.calls[-1]["args"] == (str(pending_seed.delivery_ids[0]),)
    finally:
        await client.aclose()

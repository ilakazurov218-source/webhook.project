from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import joinedload

from app.config import Settings
from app.core.backoff import compute_backoff_seconds
from app.core.locks import acquire_lock, release_lock
from app.core.security import decrypt_secret, sign_payload
from app.core.url_safety import PinnedTarget, UrlNotAllowed, resolve_pinned_target
from app.db.models import (
    ACTIVE_STATUSES,
    Delivery,
    DeliveryAttempt,
    DeliveryStatus,
    Endpoint,
    Event,
    utcnow,
)
from app.worker.queue import enqueue_delivery

logger = logging.getLogger(__name__)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(slots=True)
class AttemptOutcome:
    response_status: int | None = None
    response_body: str | None = None
    error: str | None = None
    duration_ms: int = 0

    @property
    def succeeded(self) -> bool:
        return (
            self.error is None
            and self.response_status is not None
            and 200 <= self.response_status < 300
        )


def build_event_body(event: Event) -> bytes:
    """Canonical JSON envelope. Deterministic so signatures are stable."""
    envelope = {
        "id": str(event.id),
        "type": event.event_type,
        "created_at": as_utc(event.created_at).isoformat(),
        "data": event.payload,
    }
    return json.dumps(envelope, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")


def build_delivery_headers(
    *,
    event_id: UUID,
    delivery_id: UUID,
    attempt_number: int,
    secret: str,
    body: bytes,
    timestamp: int,
    user_agent: str,
) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "User-Agent": user_agent,
        "X-Webhook-Id": str(event_id),
        "X-Webhook-Delivery": str(delivery_id),
        "X-Webhook-Attempt": str(attempt_number),
        "X-Webhook-Timestamp": str(timestamp),
        "X-Webhook-Signature": sign_payload(secret, timestamp, body),
    }


async def send_webhook(
    http: httpx.AsyncClient,
    *,
    target: PinnedTarget,
    body: bytes,
    headers: dict[str, str],
    settings: Settings,
) -> AttemptOutcome:
    started = time.perf_counter()
    request_headers = {**headers, "Host": target.host_header}
    extensions = {"sni_hostname": target.sni_hostname} if target.sni_hostname else None
    try:
        response = await http.post(
            target.url, content=body, headers=request_headers, extensions=extensions
        )
        duration_ms = int((time.perf_counter() - started) * 1000)
        response_body = response.content[: settings.webhook_response_body_limit].decode(
            "utf-8", errors="replace"
        )
        error = None if 200 <= response.status_code < 300 else f"http_{response.status_code}"
        return AttemptOutcome(
            response_status=response.status_code,
            response_body=response_body,
            error=error,
            duration_ms=duration_ms,
        )
    except httpx.TimeoutException as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        return AttemptOutcome(error=f"timeout: {type(exc).__name__}", duration_ms=duration_ms)
    except httpx.HTTPError as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        return AttemptOutcome(
            error=f"request_error: {type(exc).__name__}: {exc}"[:500],
            duration_ms=duration_ms,
        )
    except Exception as exc:  # pragma: no cover - defensive
        duration_ms = int((time.perf_counter() - started) * 1000)
        logger.exception("Unexpected error while sending webhook")
        return AttemptOutcome(
            error=f"unexpected_error: {type(exc).__name__}: {exc}"[:500],
            duration_ms=duration_ms,
        )


async def _record_endpoint_disabled(session_factory: async_sessionmaker[AsyncSession], delivery_id: UUID) -> str:
    now = utcnow()
    async with session_factory() as session:
        delivery = await session.get(Delivery, delivery_id)
        if delivery is None:
            return "not_found"
        if delivery.status in ACTIVE_STATUSES:
            delivery.status = DeliveryStatus.FAILED
            delivery.last_error = "endpoint_disabled"
            delivery.next_attempt_at = None
            delivery.updated_at = now
            await session.commit()
    return "endpoint_disabled"


async def process_delivery(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    redis: Any,
    queue: Any,
    settings: Settings,
    delivery_id: UUID,
) -> str:
    """Execute a single delivery attempt with locking, guards and retry scheduling.

    Returns a short status string describing what happened (useful for logs/tests):
    ``succeeded``, ``retrying``, ``failed``, ``skipped``, ``not_due``, ``locked``,
    ``not_found`` or ``endpoint_disabled``.
    """
    lock_key = f"lock:delivery:{delivery_id}"
    token = await acquire_lock(redis, lock_key, ttl_seconds=settings.delivery_lock_ttl_seconds)
    if token is None:
        return "locked"

    try:
        # ---- read phase: never hold a DB transaction while doing network I/O ----
        async with session_factory() as session:
            result = await session.execute(
                select(Delivery)
                .options(joinedload(Delivery.event), joinedload(Delivery.endpoint))
                .where(Delivery.id == delivery_id)
            )
            delivery = result.scalar_one_or_none()
            if delivery is None:
                return "not_found"
            if delivery.status not in ACTIVE_STATUSES:
                return "skipped"

            now = utcnow()
            if delivery.next_attempt_at is not None and as_utc(delivery.next_attempt_at) > now + timedelta(
                milliseconds=250
            ):
                return "not_due"

            endpoint = delivery.endpoint
            event = delivery.event
            if not endpoint.enabled:
                return await _record_endpoint_disabled(session_factory, delivery_id)

            attempt_number = delivery.attempt_count + 1
            body = build_event_body(event)
            secret = decrypt_secret(endpoint.secret_encrypted, settings.app_secret)
            timestamp = int(now.timestamp())
            headers = build_delivery_headers(
                event_id=event.id,
                delivery_id=delivery.id,
                attempt_number=attempt_number,
                secret=secret,
                body=body,
                timestamp=timestamp,
                user_agent=settings.webhook_user_agent,
            )
            destination_url = endpoint.url

        # ---- send phase ----
        blocked_error: str | None = None
        target: PinnedTarget | None = None
        try:
            target = await resolve_pinned_target(
                destination_url, allow_private=settings.webhook_allow_private_urls
            )
        except UrlNotAllowed as exc:
            blocked_error = f"blocked_url: {exc}"[:500]

        if blocked_error is not None or target is None:
            outcome = AttemptOutcome(error=blocked_error or "blocked_url")
        else:
            outcome = await send_webhook(
                http, target=target, body=body, headers=headers, settings=settings
            )

        # ---- write phase ----
        return await _record_outcome(
            session_factory=session_factory,
            queue=queue,
            settings=settings,
            delivery_id=delivery_id,
            attempt_number=attempt_number,
            outcome=outcome,
        )
    finally:
        await release_lock(redis, lock_key, token)


async def _record_outcome(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    queue: Any,
    settings: Settings,
    delivery_id: UUID,
    attempt_number: int,
    outcome: AttemptOutcome,
) -> str:
    now = utcnow()
    retry_delay: float | None = None
    result_status = "failed"

    async with session_factory() as session:
        delivery = (
            await session.execute(select(Delivery).where(Delivery.id == delivery_id).with_for_update())
        ).scalar_one_or_none()
        if delivery is None:
            return "not_found"
        endpoint = (
            await session.execute(
                select(Endpoint).where(Endpoint.id == delivery.endpoint_id).with_for_update()
            )
        ).scalar_one_or_none()
        if endpoint is None:
            return "not_found"

        session.add(
            DeliveryAttempt(
                delivery_id=delivery.id,
                attempt_number=attempt_number,
                response_status=outcome.response_status,
                response_body=outcome.response_body,
                error=outcome.error,
                duration_ms=outcome.duration_ms,
                created_at=now,
            )
        )
        delivery.attempt_count = max(delivery.attempt_count, attempt_number)
        delivery.last_attempt_at = now
        delivery.updated_at = now

        if outcome.succeeded:
            delivery.status = DeliveryStatus.SUCCEEDED
            delivery.succeeded_at = now
            delivery.next_attempt_at = None
            delivery.last_error = None
            endpoint.consecutive_failures = 0
            endpoint.updated_at = now
            await session.commit()
            result_status = "succeeded"
        else:
            delivery.last_error = (outcome.error or f"http_{outcome.response_status}")[:2000]
            endpoint.consecutive_failures += 1
            endpoint.updated_at = now

            auto_disabled = False
            if endpoint.enabled and endpoint.consecutive_failures >= settings.endpoint_failure_threshold:
                endpoint.enabled = False
                endpoint.disabled_at = now
                endpoint.disabled_reason = "auto_disabled_after_failures"
                await session.execute(
                    update(Delivery)
                    .where(
                        Delivery.endpoint_id == endpoint.id,
                        Delivery.id != delivery.id,
                        Delivery.status.in_(ACTIVE_STATUSES),
                    )
                    .values(
                        status=DeliveryStatus.FAILED,
                        last_error="endpoint_disabled",
                        next_attempt_at=None,
                        updated_at=now,
                    )
                )
                auto_disabled = True

            if auto_disabled or attempt_number >= delivery.max_attempts:
                delivery.status = DeliveryStatus.FAILED
                delivery.next_attempt_at = None
                result_status = "failed"
            else:
                retry_delay = compute_backoff_seconds(
                    attempt_number,
                    base_seconds=settings.webhook_backoff_base_seconds,
                    factor=settings.webhook_backoff_factor,
                    max_seconds=settings.webhook_backoff_max_seconds,
                    jitter=settings.webhook_backoff_jitter,
                )
                delivery.status = DeliveryStatus.RETRYING
                delivery.next_attempt_at = now + timedelta(seconds=retry_delay)
                result_status = "retrying"
            await session.commit()

    if retry_delay is not None:
        try:
            await enqueue_delivery(queue, delivery_id, delay_seconds=retry_delay)
        except Exception:
            logger.warning(
                "Failed to enqueue retry for delivery %s; the sweeper will recover it",
                delivery_id,
                exc_info=True,
            )

    logger.info(
        "delivery attempt finished",
        extra={
            "delivery_id": str(delivery_id),
            "attempt": attempt_number,
            "outcome": result_status,
            "status_code": outcome.response_status,
            "duration_ms": outcome.duration_ms,
        },
    )
    return result_status

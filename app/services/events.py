from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.core.errors import AppError
from app.core.matching import event_matches
from app.db.models import Delivery, DeliveryStatus, Endpoint, Event, utcnow
from app.schemas.event import EventCreate
from app.worker.queue import enqueue_delivery

logger = logging.getLogger(__name__)


async def _load_existing_event(
    session: AsyncSession, tenant_id: UUID, idempotency_key: str
) -> Event | None:
    result = await session.execute(
        select(Event)
        .options(selectinload(Event.deliveries))
        .where(Event.tenant_id == tenant_id, Event.idempotency_key == idempotency_key)
    )
    return result.scalar_one_or_none()


async def _select_targets(
    session: AsyncSession, tenant_id: UUID, payload: EventCreate
) -> list[Endpoint]:
    if payload.endpoint_ids is not None:
        ids = list(dict.fromkeys(payload.endpoint_ids))
        result = await session.execute(
            select(Endpoint).where(Endpoint.tenant_id == tenant_id, Endpoint.id.in_(ids))
        )
        found = {endpoint.id: endpoint for endpoint in result.scalars().all()}
        missing = [str(endpoint_id) for endpoint_id in ids if endpoint_id not in found]
        if missing:
            raise AppError(
                422,
                "unknown_endpoints",
                "One or more endpoint_ids do not exist for this tenant",
                details={"missing_endpoint_ids": missing},
            )
        disabled = [str(endpoint_id) for endpoint_id in ids if not found[endpoint_id].enabled]
        if disabled:
            raise AppError(
                422,
                "inactive_endpoints",
                "Cannot deliver to disabled endpoints",
                details={"disabled_endpoint_ids": disabled},
            )
        return [found[endpoint_id] for endpoint_id in ids]

    result = await session.execute(
        select(Endpoint)
        .where(Endpoint.tenant_id == tenant_id, Endpoint.enabled.is_(True))
        .order_by(Endpoint.created_at.asc(), Endpoint.id.asc())
    )
    return [
        endpoint
        for endpoint in result.scalars().all()
        if event_matches(endpoint.event_types, payload.type)
    ]


async def create_event(
    session: AsyncSession, *, settings: Settings, tenant_id: UUID, payload: EventCreate
) -> tuple[Event, list[Delivery], bool]:
    """Create an event and its deliveries.

    Returns ``(event, deliveries, created)``. When ``idempotency_key`` matches an
    existing event, the stored event is returned with ``created=False``.
    """
    key = payload.idempotency_key
    if key:
        existing = await _load_existing_event(session, tenant_id, key)
        if existing is not None:
            return existing, list(existing.deliveries), False

    targets = await _select_targets(session, tenant_id, payload)
    now = utcnow()

    event = Event(
        tenant_id=tenant_id,
        event_type=payload.type,
        payload=payload.data,
        idempotency_key=key,
        created_at=now,
    )
    session.add(event)
    deliveries = [
        Delivery(
            tenant_id=tenant_id,
            event=event,
            endpoint_id=endpoint.id,
            status=DeliveryStatus.PENDING,
            attempt_count=0,
            max_attempts=settings.webhook_max_attempts,
            next_attempt_at=now,
            created_at=now,
            updated_at=now,
        )
        for endpoint in targets
    ]
    session.add_all(deliveries)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        if key:
            existing = await _load_existing_event(session, tenant_id, key)
            if existing is not None:
                return existing, list(existing.deliveries), False
        raise
    return event, deliveries, True


async def enqueue_deliveries_best_effort(queue: Any, deliveries: list[Delivery]) -> int:
    """Enqueue delivery jobs; failures are logged because the sweeper recovers them."""
    enqueued = 0
    for delivery in deliveries:
        try:
            if await enqueue_delivery(queue, delivery.id):
                enqueued += 1
        except Exception:
            logger.warning(
                "Failed to enqueue delivery %s; the sweeper will retry it",
                delivery.id,
                exc_info=True,
            )
    return enqueued

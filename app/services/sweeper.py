from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.locks import acquire_lock, release_lock
from app.db.models import ACTIVE_STATUSES, Delivery, DeliveryStatus, Endpoint, utcnow
from app.worker.queue import enqueue_delivery

logger = logging.getLogger(__name__)

SWEEPER_LOCK_KEY = "lock:sweeper"


async def sweep_due_deliveries(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    queue: Any,
    redis: Any,
    settings: Settings,
) -> dict[str, int]:
    """Recovery sweeper: re-enqueues due deliveries and fails those for disabled endpoints.

    This is the safety net for lost Redis jobs, worker crashes and enqueue
    failures that happen after the DB commit.
    """
    token = await acquire_lock(redis, SWEEPER_LOCK_KEY, ttl_seconds=settings.sweeper_lock_ttl_seconds)
    if token is None:
        return {"skipped": 1, "failed_disabled": 0, "due": 0, "enqueued": 0}

    try:
        now = utcnow()
        async with session_factory() as session:
            disabled_endpoint_ids = select(Endpoint.id).where(Endpoint.enabled.is_(False))
            disabled_result = await session.execute(
                update(Delivery)
                .where(
                    Delivery.status.in_(ACTIVE_STATUSES),
                    Delivery.endpoint_id.in_(disabled_endpoint_ids),
                )
                .values(
                    status=DeliveryStatus.FAILED,
                    last_error="endpoint_disabled",
                    next_attempt_at=None,
                    updated_at=now,
                )
            )
            failed_disabled = disabled_result.rowcount or 0

            due_result = await session.execute(
                select(Delivery.id)
                .join(Endpoint, Delivery.endpoint_id == Endpoint.id)
                .where(
                    Delivery.status.in_(ACTIVE_STATUSES),
                    Delivery.next_attempt_at.is_not(None),
                    Delivery.next_attempt_at <= now,
                    Endpoint.enabled.is_(True),
                )
                .order_by(Delivery.next_attempt_at.asc())
                .limit(settings.sweeper_batch_size)
            )
            due_ids = [row[0] for row in due_result.all()]
            await session.commit()

        enqueued = 0
        for delivery_id in due_ids:
            try:
                if await enqueue_delivery(queue, delivery_id):
                    enqueued += 1
            except Exception:
                logger.warning("Sweeper failed to enqueue delivery %s", delivery_id, exc_info=True)

        if failed_disabled or due_ids:
            logger.info(
                "sweeper pass complete",
                extra={"outcome": f"failed_disabled={failed_disabled} due={len(due_ids)} enqueued={enqueued}"},
            )
        return {
            "skipped": 0,
            "failed_disabled": failed_disabled,
            "due": len(due_ids),
            "enqueued": enqueued,
        }
    finally:
        await release_lock(redis, SWEEPER_LOCK_KEY, token)

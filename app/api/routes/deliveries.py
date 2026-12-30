from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.api.deps import (
    AuthContext,
    Pagination,
    get_auth_context,
    get_queue,
    get_session,
    pagination,
)
from app.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import ACTIVE_STATUSES, Delivery, DeliveryStatus, utcnow
from app.schemas.common import Page
from app.schemas.delivery import DeliveryDetailOut, DeliveryOut
from app.worker.queue import enqueue_delivery

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/deliveries", tags=["Deliveries"])


@router.get("", response_model=Page[DeliveryOut], summary="List deliveries")
async def list_deliveries(
    status_filter: DeliveryStatus | None = Query(default=None, alias="status"),
    endpoint_id: UUID | None = Query(default=None),
    event_id: UUID | None = Query(default=None),
    page: Pagination = Depends(pagination),
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
) -> Page[DeliveryOut]:
    conditions = [Delivery.tenant_id == auth.tenant.id]
    if status_filter is not None:
        conditions.append(Delivery.status == status_filter)
    if endpoint_id is not None:
        conditions.append(Delivery.endpoint_id == endpoint_id)
    if event_id is not None:
        conditions.append(Delivery.event_id == event_id)
    total = (
        await session.execute(select(func.count(Delivery.id)).where(*conditions))
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(Delivery)
                .where(*conditions)
                .order_by(Delivery.created_at.desc(), Delivery.id.desc())
                .limit(page.limit)
                .offset(page.offset)
            )
        )
        .scalars()
        .all()
    )
    return Page[DeliveryOut](
        items=[DeliveryOut.model_validate(delivery) for delivery in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/{delivery_id}",
    response_model=DeliveryDetailOut,
    summary="Get a delivery with attempt history",
)
async def get_delivery(
    delivery_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
) -> DeliveryDetailOut:
    result = await session.execute(
        select(Delivery)
        .options(
            selectinload(Delivery.attempts),
            joinedload(Delivery.event),
            joinedload(Delivery.endpoint),
        )
        .where(Delivery.id == delivery_id, Delivery.tenant_id == auth.tenant.id)
    )
    delivery = result.scalar_one_or_none()
    if delivery is None:
        raise AppError(404, "not_found", "Delivery not found")
    return DeliveryDetailOut.model_validate(delivery)


@router.post(
    "/{delivery_id}/replay",
    status_code=status.HTTP_201_CREATED,
    response_model=DeliveryOut,
    summary="Replay a finished delivery (creates a new delivery for the same event and endpoint)",
)
async def replay_delivery(
    delivery_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    queue: Any = Depends(get_queue),
) -> DeliveryOut:
    result = await session.execute(
        select(Delivery)
        .options(joinedload(Delivery.endpoint))
        .where(Delivery.id == delivery_id, Delivery.tenant_id == auth.tenant.id)
    )
    delivery = result.scalar_one_or_none()
    if delivery is None:
        raise AppError(404, "not_found", "Delivery not found")
    if delivery.status in ACTIVE_STATUSES:
        raise AppError(
            409,
            "delivery_in_progress",
            "Delivery is still pending; wait until it finishes before replaying",
        )
    if not delivery.endpoint.enabled:
        raise AppError(
            409,
            "endpoint_disabled",
            "Endpoint is disabled; enable it before replaying deliveries",
        )

    now = utcnow()
    replayed = Delivery(
        tenant_id=auth.tenant.id,
        event_id=delivery.event_id,
        endpoint_id=delivery.endpoint_id,
        status=DeliveryStatus.PENDING,
        attempt_count=0,
        max_attempts=settings.webhook_max_attempts,
        next_attempt_at=now,
        created_at=now,
        updated_at=now,
    )
    session.add(replayed)
    await session.commit()

    try:
        await enqueue_delivery(queue, replayed.id)
    except Exception:
        logger.warning(
            "Failed to enqueue replay delivery %s; the sweeper will pick it up",
            replayed.id,
            exc_info=True,
        )
    return DeliveryOut.model_validate(replayed)

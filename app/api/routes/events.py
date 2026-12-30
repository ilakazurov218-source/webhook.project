from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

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
from app.db.models import Event
from app.schemas.common import Page
from app.schemas.delivery import DeliveryOut
from app.schemas.event import EventCreate, EventDetail, EventOut, EventWithDeliveries
from app.services import events as events_service

router = APIRouter(prefix="/events", tags=["Events"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=EventWithDeliveries,
    summary="Publish an event",
    responses={
        200: {
            "model": EventWithDeliveries,
            "description": "Idempotent replay: an event with this idempotency key already exists",
        }
    },
)
async def publish_event(
    payload: EventCreate,
    response: Response,
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    queue: Any = Depends(get_queue),
) -> EventWithDeliveries:
    encoded_size = len(
        json.dumps(payload.data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    if encoded_size > settings.webhook_payload_max_bytes:
        raise AppError(
            413,
            "payload_too_large",
            f"Event data is too large ({encoded_size} bytes); limit is {settings.webhook_payload_max_bytes} bytes",
        )

    effective_key = payload.idempotency_key
    if idempotency_key_header is not None:
        cleaned = idempotency_key_header.strip()
        if not cleaned or len(cleaned) > 200:
            raise AppError(422, "validation_error", "Idempotency-Key header must be 1..200 characters")
        effective_key = cleaned
    if effective_key != payload.idempotency_key:
        payload = payload.model_copy(update={"idempotency_key": effective_key})

    event, deliveries, created = await events_service.create_event(
        session=session, settings=settings, tenant_id=auth.tenant.id, payload=payload
    )
    if created:
        await events_service.enqueue_deliveries_best_effort(queue, deliveries)
    else:
        response.status_code = status.HTTP_200_OK

    return EventWithDeliveries(
        **EventOut.model_validate(event).model_dump(),
        delivery_ids=[delivery.id for delivery in deliveries],
    )


@router.get("", response_model=Page[EventOut], summary="List events")
async def list_events(
    event_type: str | None = Query(default=None, alias="type"),
    page: Pagination = Depends(pagination),
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
) -> Page[EventOut]:
    conditions = [Event.tenant_id == auth.tenant.id]
    if event_type is not None:
        conditions.append(Event.event_type == event_type)
    total = (
        await session.execute(select(func.count(Event.id)).where(*conditions))
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(Event)
                .where(*conditions)
                .order_by(Event.created_at.desc(), Event.id.desc())
                .limit(page.limit)
                .offset(page.offset)
            )
        )
        .scalars()
        .all()
    )
    return Page[EventOut](
        items=[EventOut.model_validate(event) for event in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{event_id}", response_model=EventDetail, summary="Get an event with its deliveries")
async def get_event(
    event_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
) -> EventDetail:
    result = await session.execute(
        select(Event)
        .options(selectinload(Event.deliveries))
        .where(Event.id == event_id, Event.tenant_id == auth.tenant.id)
    )
    event = result.scalar_one_or_none()
    if event is None:
        raise AppError(404, "not_found", "Event not found")
    deliveries = sorted(event.deliveries, key=lambda delivery: (delivery.created_at, str(delivery.id)))
    return EventDetail(
        **EventOut.model_validate(event).model_dump(),
        deliveries=[DeliveryOut.model_validate(delivery) for delivery in deliveries],
    )

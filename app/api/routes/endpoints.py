from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.db.models import Endpoint
from app.schemas.common import Page
from app.schemas.endpoint import EndpointCreate, EndpointOut, EndpointUpdate, EndpointWithSecret
from app.schemas.event import EventCreate, EventOut, EventWithDeliveries
from app.services import endpoints as endpoints_service
from app.services import events as events_service

router = APIRouter(prefix="/endpoints", tags=["Endpoints"])


async def _get_owned_endpoint(session: AsyncSession, tenant_id: UUID, endpoint_id: UUID) -> Endpoint:
    endpoint = await session.get(Endpoint, endpoint_id)
    if endpoint is None or endpoint.tenant_id != tenant_id:
        raise AppError(404, "not_found", "Endpoint not found")
    return endpoint


def _with_secret(endpoint: Endpoint, secret: str) -> EndpointWithSecret:
    return EndpointWithSecret(**EndpointOut.model_validate(endpoint).model_dump(), secret=secret)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=EndpointWithSecret,
    summary="Create a webhook endpoint",
)
async def create_endpoint(
    payload: EndpointCreate,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EndpointWithSecret:
    endpoint, secret = await endpoints_service.create_endpoint(
        session, settings, auth.tenant.id, payload
    )
    return _with_secret(endpoint, secret)


@router.get("", response_model=Page[EndpointOut], summary="List webhook endpoints")
async def list_endpoints(
    enabled: bool | None = Query(default=None),
    page: Pagination = Depends(pagination),
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
) -> Page[EndpointOut]:
    conditions = [Endpoint.tenant_id == auth.tenant.id]
    if enabled is not None:
        conditions.append(Endpoint.enabled.is_(enabled))
    total = (
        await session.execute(select(func.count(Endpoint.id)).where(*conditions))
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(Endpoint)
                .where(*conditions)
                .order_by(Endpoint.created_at.desc(), Endpoint.id.desc())
                .limit(page.limit)
                .offset(page.offset)
            )
        )
        .scalars()
        .all()
    )
    return Page[EndpointOut](
        items=[EndpointOut.model_validate(endpoint) for endpoint in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{endpoint_id}", response_model=EndpointOut, summary="Get a webhook endpoint")
async def get_endpoint(
    endpoint_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
) -> EndpointOut:
    endpoint = await _get_owned_endpoint(session, auth.tenant.id, endpoint_id)
    return EndpointOut.model_validate(endpoint)


@router.patch("/{endpoint_id}", response_model=EndpointOut, summary="Update a webhook endpoint")
async def update_endpoint(
    endpoint_id: UUID,
    payload: EndpointUpdate,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EndpointOut:
    endpoint = await _get_owned_endpoint(session, auth.tenant.id, endpoint_id)
    endpoint = await endpoints_service.update_endpoint(session, settings, endpoint, payload)
    return EndpointOut.model_validate(endpoint)


@router.delete(
    "/{endpoint_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete a webhook endpoint (its deliveries are removed too)",
)
async def delete_endpoint(
    endpoint_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
) -> Response:
    endpoint = await _get_owned_endpoint(session, auth.tenant.id, endpoint_id)
    await session.delete(endpoint)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{endpoint_id}/rotate-secret",
    response_model=EndpointWithSecret,
    summary="Rotate the signing secret (the old secret stops working immediately)",
)
async def rotate_endpoint_secret(
    endpoint_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EndpointWithSecret:
    endpoint = await _get_owned_endpoint(session, auth.tenant.id, endpoint_id)
    secret = await endpoints_service.rotate_endpoint_secret(session, settings, endpoint)
    return _with_secret(endpoint, secret)


@router.post(
    "/{endpoint_id}/ping",
    status_code=status.HTTP_201_CREATED,
    response_model=EventWithDeliveries,
    summary="Send a test event to a single endpoint",
)
async def ping_endpoint(
    endpoint_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    queue: Any = Depends(get_queue),
) -> EventWithDeliveries:
    endpoint = await _get_owned_endpoint(session, auth.tenant.id, endpoint_id)
    if not endpoint.enabled:
        raise AppError(409, "endpoint_disabled", "Endpoint is disabled; enable it before sending a test event")
    payload = EventCreate(
        type="endpoint.ping",
        data={"message": "Test event from Hookstream", "endpoint_id": str(endpoint.id)},
        endpoint_ids=[endpoint.id],
    )
    event, deliveries, created = await events_service.create_event(
        session=session, settings=settings, tenant_id=auth.tenant.id, payload=payload
    )
    if created:
        await events_service.enqueue_deliveries_best_effort(queue, deliveries)
    return EventWithDeliveries(
        **EventOut.model_validate(event).model_dump(),
        delivery_ids=[delivery.id for delivery in deliveries],
    )

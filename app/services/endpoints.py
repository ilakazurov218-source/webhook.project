from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.errors import AppError
from app.core.security import encrypt_secret, generate_webhook_secret
from app.core.url_safety import UrlNotAllowed, ensure_url_allowed_async
from app.db.models import ACTIVE_STATUSES, Delivery, DeliveryStatus, Endpoint, utcnow
from app.schemas.endpoint import EndpointCreate, EndpointUpdate


async def _enforce_url_policy(url: str, settings: Settings) -> None:
    try:
        await ensure_url_allowed_async(url, allow_private=settings.webhook_allow_private_urls)
    except UrlNotAllowed as exc:
        raise AppError(422, "invalid_webhook_url", str(exc)) from exc


async def fail_active_deliveries(
    session: AsyncSession, endpoint_id: UUID, *, reason: str, now: datetime
) -> int:
    result = await session.execute(
        update(Delivery)
        .where(Delivery.endpoint_id == endpoint_id, Delivery.status.in_(ACTIVE_STATUSES))
        .values(
            status=DeliveryStatus.FAILED,
            last_error=reason,
            next_attempt_at=None,
            updated_at=now,
        )
    )
    return result.rowcount or 0


async def create_endpoint(
    session: AsyncSession, settings: Settings, tenant_id: UUID, data: EndpointCreate
) -> tuple[Endpoint, str]:
    await _enforce_url_policy(data.url, settings)
    secret = generate_webhook_secret(settings.webhook_secret_prefix)
    now = utcnow()
    endpoint = Endpoint(
        tenant_id=tenant_id,
        name=data.name,
        url=data.url,
        description=data.description,
        event_types=list(data.event_types),
        secret_encrypted=encrypt_secret(secret, settings.app_secret),
        enabled=data.enabled,
        consecutive_failures=0,
        disabled_at=None if data.enabled else now,
        disabled_reason=None if data.enabled else "disabled_by_user",
        created_at=now,
        updated_at=now,
    )
    session.add(endpoint)
    await session.commit()
    await session.refresh(endpoint)
    return endpoint, secret


async def update_endpoint(
    session: AsyncSession, settings: Settings, endpoint: Endpoint, data: EndpointUpdate
) -> Endpoint:
    changes = data.model_dump(exclude_unset=True)
    now = utcnow()

    if changes.get("url") is not None:
        await _enforce_url_policy(changes["url"], settings)
        endpoint.url = changes["url"]
    if changes.get("name") is not None:
        endpoint.name = changes["name"]
    if "description" in changes:
        endpoint.description = changes["description"]
    if changes.get("event_types") is not None:
        endpoint.event_types = list(changes["event_types"])
    if changes.get("enabled") is not None:
        enabled = bool(changes["enabled"])
        if enabled and not endpoint.enabled:
            endpoint.enabled = True
            endpoint.consecutive_failures = 0
            endpoint.disabled_at = None
            endpoint.disabled_reason = None
        elif not enabled and endpoint.enabled:
            endpoint.enabled = False
            endpoint.consecutive_failures = 0
            endpoint.disabled_at = now
            endpoint.disabled_reason = "disabled_by_user"
            await fail_active_deliveries(session, endpoint.id, reason="endpoint_disabled", now=now)

    endpoint.updated_at = now
    await session.commit()
    await session.refresh(endpoint)
    return endpoint


async def rotate_endpoint_secret(session: AsyncSession, settings: Settings, endpoint: Endpoint) -> str:
    secret = generate_webhook_secret(settings.webhook_secret_prefix)
    endpoint.secret_encrypted = encrypt_secret(secret, settings.app_secret)
    endpoint.updated_at = utcnow()
    await session.commit()
    await session.refresh(endpoint)
    return secret

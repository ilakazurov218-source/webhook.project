from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from uuid import UUID

from app.config import Settings
from app.core.security import (
    api_key_prefix,
    encrypt_secret,
    generate_api_key,
    generate_webhook_secret,
    hash_api_key,
)
from app.db.models import ApiKey, Delivery, DeliveryStatus, Endpoint, Event, Tenant, utcnow


class FakeQueue:
    """Records enqueue_job calls instead of talking to ARQ/Redis."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def enqueue_job(self, function: str, *args, **kwargs):
        self.calls.append({"function": function, "args": args, "kwargs": kwargs})
        return SimpleNamespace(function=function, args=args)

    def reset(self) -> None:
        self.calls.clear()


def auth_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


async def create_tenant_with_key(
    sessionmaker, name: str = "Test Tenant", key_name: str = "default"
) -> tuple[UUID, str]:
    async with sessionmaker() as session:
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.flush()
        raw_key = generate_api_key("whk_")
        session.add(
            ApiKey(
                tenant_id=tenant.id,
                name=key_name,
                key_prefix=api_key_prefix(raw_key),
                key_hash=hash_api_key(raw_key),
            )
        )
        await session.commit()
        return tenant.id, raw_key


@dataclass
class Seed:
    tenant_id: UUID
    endpoint_id: UUID
    endpoint_secret: str
    event_id: UUID
    delivery_ids: list[UUID]


async def seed_event(
    sessionmaker,
    settings: Settings,
    *,
    url: str = "http://127.0.0.1:9/hook",
    event_types: tuple[str, ...] = ("*",),
    event_type: str = "invoice.paid",
    data: dict | None = None,
    deliveries: int = 1,
    status: DeliveryStatus = DeliveryStatus.PENDING,
    enabled: bool = True,
    consecutive_failures: int = 0,
    max_attempts: int | None = None,
    next_attempt_at: datetime | None = None,
    tenant_id: UUID | None = None,
    name: str = "Test endpoint",
) -> Seed:
    now = utcnow()
    secret = generate_webhook_secret("whsec_")
    async with sessionmaker() as session:
        if tenant_id is None:
            tenant = Tenant(name="Worker Tenant")
            session.add(tenant)
            await session.flush()
            tenant_id = tenant.id

        endpoint = Endpoint(
            tenant_id=tenant_id,
            name=name,
            url=url,
            description=None,
            event_types=list(event_types),
            secret_encrypted=encrypt_secret(secret, settings.app_secret),
            enabled=enabled,
            consecutive_failures=consecutive_failures,
            disabled_at=None if enabled else now,
            disabled_reason=None if enabled else "disabled_by_user",
            created_at=now,
            updated_at=now,
        )
        session.add(endpoint)
        await session.flush()

        event = Event(
            tenant_id=tenant_id,
            event_type=event_type,
            payload=data if data is not None else {"amount": 1000, "currency": "usd"},
            created_at=now,
        )
        session.add(event)
        await session.flush()

        delivery_rows = []
        for _ in range(deliveries):
            delivery = Delivery(
                tenant_id=tenant_id,
                event_id=event.id,
                endpoint_id=endpoint.id,
                status=status,
                attempt_count=0,
                max_attempts=max_attempts or settings.webhook_max_attempts,
                next_attempt_at=next_attempt_at if next_attempt_at is not None else now,
                created_at=now,
                updated_at=now,
            )
            session.add(delivery)
            delivery_rows.append(delivery)
        await session.commit()

        return Seed(
            tenant_id=tenant_id,
            endpoint_id=endpoint.id,
            endpoint_secret=secret,
            event_id=event.id,
            delivery_ids=[delivery.id for delivery in delivery_rows],
        )

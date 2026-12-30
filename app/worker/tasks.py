from __future__ import annotations

from typing import Any
from uuid import UUID

from app.services.delivery_processor import process_delivery
from app.services.sweeper import sweep_due_deliveries


async def deliver_webhook(ctx: dict[str, Any], delivery_id: str) -> str:
    """ARQ task: attempt to deliver a single webhook delivery."""
    return await process_delivery(
        session_factory=ctx["sessionmaker"],
        http=ctx["http"],
        redis=ctx["redis"],
        queue=ctx.get("queue") or ctx["redis"],
        settings=ctx["settings"],
        delivery_id=UUID(delivery_id),
    )


async def sweep_deliveries(ctx: dict[str, Any]) -> dict[str, int]:
    """ARQ cron task: recover due deliveries and clean up disabled endpoints."""
    return await sweep_due_deliveries(
        session_factory=ctx["sessionmaker"],
        queue=ctx.get("queue") or ctx["redis"],
        redis=ctx["redis"],
        settings=ctx["settings"],
    )

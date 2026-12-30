from __future__ import annotations

from typing import Any
from uuid import UUID

DELIVER_JOB = "deliver_webhook"


async def enqueue_delivery(queue: Any, delivery_id: UUID, *, delay_seconds: float = 0.0) -> bool:
    """Enqueue a delivery job. Returns True when a job was created."""
    if queue is None:
        return False
    kwargs: dict[str, Any] = {}
    if delay_seconds and delay_seconds > 0:
        kwargs["_defer_by"] = delay_seconds
    job = await queue.enqueue_job(DELIVER_JOB, str(delivery_id), **kwargs)
    return job is not None

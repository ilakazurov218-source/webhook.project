from __future__ import annotations

import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)


def _decode(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return value


async def acquire_lock(redis: Any, key: str, *, ttl_seconds: int) -> str | None:
    """SET NX with a TTL. Returns the lock token when acquired, None otherwise."""
    token = uuid.uuid4().hex
    acquired = await redis.set(key, token, nx=True, ex=max(1, int(ttl_seconds)))
    return token if acquired else None


async def release_lock(redis: Any, key: str, token: str) -> None:
    """Release a lock only if we still own it (best-effort)."""
    try:
        current = await redis.get(key)
        if current is not None and _decode(current) == token:
            await redis.delete(key)
    except Exception:
        logger.warning("Failed to release lock %s", key, exc_info=True)

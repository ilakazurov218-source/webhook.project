from __future__ import annotations

import hmac
import logging
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.errors import AppError
from app.core.security import api_key_prefix, hash_api_key
from app.db.models import ApiKey, Tenant, utcnow
from app.db.session import get_session

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Tenant API key, e.g. `Authorization: Bearer whk_...`",
)


@dataclass(slots=True)
class AuthContext:
    tenant: Tenant
    api_key: ApiKey


async def get_auth_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> AuthContext:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(
            401,
            "unauthorized",
            "Missing API key. Provide 'Authorization: Bearer <api_key>'",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials.strip()
    if not token.startswith(settings.api_key_prefix):
        raise AppError(
            401,
            "invalid_api_key",
            "Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    prefix = api_key_prefix(token)
    token_hash = hash_api_key(token)
    result = await session.execute(
        select(ApiKey).where(ApiKey.key_prefix == prefix, ApiKey.revoked_at.is_(None))
    )
    match = next(
        (api_key for api_key in result.scalars().all() if hmac.compare_digest(api_key.key_hash, token_hash)),
        None,
    )
    if match is None:
        raise AppError(
            401,
            "invalid_api_key",
            "Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    match.last_used_at = utcnow()
    await session.commit()
    return AuthContext(tenant=match.tenant, api_key=match)


def get_redis(request: Request) -> Any | None:
    return getattr(request.app.state, "redis", None)


def get_queue(request: Request) -> Any | None:
    return getattr(request.app.state, "queue", None)


async def rate_limit(
    auth: AuthContext = Depends(get_auth_context),
    redis: Any | None = Depends(get_redis),
    settings: Settings = Depends(get_settings),
) -> None:
    limit = settings.rate_limit_per_minute
    if limit <= 0 or redis is None:
        return
    now = int(time.time())
    window = now // 60
    key = f"ratelimit:{auth.api_key.id}:{window}"
    try:
        count = int(await redis.incr(key))
        if count == 1:
            await redis.expire(key, 65)
    except Exception:
        logger.warning("Rate limiter unavailable; allowing the request", exc_info=True)
        return
    if count > limit:
        retry_after = max(1, 60 - (now % 60))
        raise AppError(
            429,
            "rate_limited",
            "Rate limit exceeded. Try again later.",
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
            },
        )


@dataclass(slots=True)
class Pagination:
    limit: int
    offset: int


def pagination(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> Pagination:
    return Pagination(limit=limit, offset=offset)

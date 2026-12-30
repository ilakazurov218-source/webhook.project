from __future__ import annotations

import logging
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.core.logging import setup_logging
from app.db.session import create_engine, create_sessionmaker

logger = logging.getLogger(__name__)


def build_worker_ctx(settings: Settings) -> dict[str, Any]:
    """Base ARQ context (ARQ injects ``redis`` itself; tests can inject fakes)."""
    return {"settings": settings}


async def worker_startup(ctx: dict[str, Any]) -> None:
    settings: Settings = ctx.get("settings") or get_settings()
    ctx["settings"] = settings
    setup_logging(settings.log_level)

    engine: AsyncEngine = create_engine(settings, pool_size=10, max_overflow=20)
    ctx["engine"] = engine
    ctx["sessionmaker"]: async_sessionmaker[AsyncSession] = create_sessionmaker(engine)
    ctx["http"] = httpx.AsyncClient(
        timeout=httpx.Timeout(
            timeout=settings.webhook_timeout_read,
            connect=settings.webhook_timeout_connect,
        ),
        follow_redirects=False,
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        headers={"User-Agent": settings.webhook_user_agent},
    )
    logger.info("worker started", extra={"environment": settings.environment})


async def worker_shutdown(ctx: dict[str, Any]) -> None:
    http: httpx.AsyncClient | None = ctx.get("http")
    if http is not None:
        await http.aclose()
        ctx["http"] = None
    engine: AsyncEngine | None = ctx.get("engine")
    if engine is not None:
        await engine.dispose()
        ctx["engine"] = None
    logger.info("worker stopped")

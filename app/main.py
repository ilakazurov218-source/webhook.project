from __future__ import annotations

import logging
from contextlib import asynccontextmanager, suppress

from arq.connections import RedisSettings, create_pool
from fastapi import APIRouter, Depends, FastAPI

from app import __version__
from app.api import health
from app.api.deps import rate_limit
from app.api.routes import account, deliveries, endpoints, events
from app.config import get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import setup_logging
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from app.db import session as db_session
from app.worker.embedded import EmbeddedWorker

logger = logging.getLogger(__name__)

OPENAPI_TAGS = [
    {"name": "Account", "description": "Tenant and API key information"},
    {"name": "Endpoints", "description": "Manage webhook destinations and signing secrets"},
    {"name": "Events", "description": "Publish events; they are fanned out to matching endpoints"},
    {"name": "Deliveries", "description": "Inspect attempts and replay deliveries"},
    {"name": "Health", "description": "Liveness and readiness probes"},
]


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        redis_settings = RedisSettings.from_dsn(settings.redis_url)
        pool = await create_pool(redis_settings, default_queue_name=settings.queue_name)
        app.state.redis = pool
        app.state.queue = pool
        app.state.engine = db_session.engine

        embedded: EmbeddedWorker | None = None
        if settings.embedded_worker:
            embedded = EmbeddedWorker(settings)
            await embedded.start()
        app.state.embedded_worker = embedded
        logger.info("api started", extra={"environment": settings.environment})
        try:
            yield
        finally:
            if embedded is not None:
                await embedded.stop()
            with suppress(Exception):
                await pool.aclose(close_connection_pool=True)
            await db_session.engine.dispose()
            logger.info("api stopped")

    docs_enabled = settings.expose_docs or not settings.is_production
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "Webhook delivery platform: publish events, deliver them asynchronously with "
            "signed payloads, automatic retries with exponential backoff, full attempt "
            "history, dead-letter inspection, replay and auto-disable of failing endpoints."
        ),
        lifespan=lifespan,
        openapi_tags=OPENAPI_TAGS,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    # add_middleware wraps previously added middleware, so the last one is outermost.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.is_production)
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    app.include_router(health.router)

    v1 = APIRouter(prefix="/v1", dependencies=[Depends(rate_limit)])
    v1.include_router(account.router)
    v1.include_router(endpoints.router)
    v1.include_router(events.router)
    v1.include_router(deliveries.router)
    app.include_router(v1)

    return app


app = create_app()

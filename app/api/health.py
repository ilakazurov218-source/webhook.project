from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import text

from app import __version__
from app.config import Settings, get_settings

router = APIRouter(tags=["Health"])


@router.get("/healthz", summary="Liveness probe")
async def healthz(settings: Settings = Depends(get_settings)) -> dict[str, str]:
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": __version__,
        "environment": settings.environment,
    }


@router.get("/readyz", summary="Readiness probe (database + redis)")
async def readyz(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    checks: dict[str, str] = {}
    ready = True

    engine = getattr(request.app.state, "engine", None)
    try:
        if engine is None:
            raise RuntimeError("database engine is not initialised")
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        ready = False
        checks["database"] = f"error: {type(exc).__name__}: {exc}"[:200]

    redis = getattr(request.app.state, "redis", None)
    try:
        if redis is None:
            raise RuntimeError("redis client is not initialised")
        await redis.ping()
        checks["redis"] = "ok"
    except Exception as exc:
        ready = False
        checks["redis"] = f"error: {type(exc).__name__}: {exc}"[:200]

    if not ready:
        response.status_code = 503
    return {"status": "ready" if ready else "not_ready", "service": settings.app_name, "checks": checks}

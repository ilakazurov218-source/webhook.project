from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
import pytest_asyncio

os.environ.setdefault("APP_SECRET", "test-secret-0123456789abcdef")
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6399/0")
os.environ.setdefault("WEBHOOK_ALLOW_PRIVATE_URLS", "true")
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "0")
os.environ.setdefault("WEBHOOK_BACKOFF_JITTER", "0")
os.environ.setdefault("LOG_LEVEL", "WARNING")

import httpx
from fakeredis.aioredis import FakeRedis
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.helpers import FakeQueue


@pytest.fixture
def settings_factory():
    from app.config import Settings

    def _make(**overrides):
        values = {
            "environment": "test",
            "app_secret": "test-secret-0123456789abcdef",
            "database_url": "sqlite+aiosqlite:///:memory:",
            "redis_url": "redis://localhost:6399/0",
            "webhook_allow_private_urls": True,
            "rate_limit_per_minute": 0,
            "webhook_max_attempts": 3,
            "webhook_backoff_base_seconds": 10.0,
            "webhook_backoff_factor": 2.0,
            "webhook_backoff_max_seconds": 3600.0,
            "webhook_backoff_jitter": 0.0,
            "endpoint_failure_threshold": 3,
            "delivery_lock_ttl_seconds": 30,
            "sweeper_batch_size": 200,
            "sweeper_lock_ttl_seconds": 25,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)

    return _make


@pytest_asyncio.fixture
async def db(tmp_path):
    from app.db import models  # noqa: F401
    from app.db.base import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    yield SimpleNamespace(engine=engine, sessionmaker=sessionmaker)
    await engine.dispose()


@pytest_asyncio.fixture
async def api_factory(db, settings_factory):
    from app.api.deps import get_queue, get_redis
    from app.config import get_settings
    from app.db.session import get_session
    from app.main import create_app

    clients = []

    def _override_session():
        async def _get_session():
            async with db.sessionmaker() as session:
                yield session

        return _get_session

    async def _make(**overrides):
        settings = settings_factory(**overrides)
        fake_redis = FakeRedis()
        fake_queue = FakeQueue()
        app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_session] = _override_session()
        app.dependency_overrides[get_redis] = lambda: fake_redis
        app.dependency_overrides[get_queue] = lambda: fake_queue
        app.state.engine = db.engine
        app.state.redis = fake_redis
        app.state.queue = fake_queue
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )
        clients.append(client)
        return SimpleNamespace(
            client=client,
            app=app,
            queue=fake_queue,
            redis=fake_redis,
            settings=settings,
            sessionmaker=db.sessionmaker,
            engine=db.engine,
        )

    yield _make
    for client in clients:
        await client.aclose()


@pytest_asyncio.fixture
async def api(api_factory):
    return await api_factory()

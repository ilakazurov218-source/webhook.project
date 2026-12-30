from __future__ import annotations

from datetime import timedelta

from fakeredis.aioredis import FakeRedis

from app.db.models import Delivery, DeliveryStatus, utcnow
from app.services.sweeper import SWEEPER_LOCK_KEY, sweep_due_deliveries
from tests.helpers import FakeQueue, seed_event


async def test_sweeper_enqueues_due_and_fails_deliveries_of_disabled_endpoints(db, settings_factory):
    settings = settings_factory()
    now = utcnow()
    due = await seed_event(db.sessionmaker, settings, next_attempt_at=now - timedelta(seconds=30))
    future = await seed_event(
        db.sessionmaker,
        settings,
        status=DeliveryStatus.RETRYING,
        next_attempt_at=now + timedelta(seconds=600),
    )
    disabled = await seed_event(
        db.sessionmaker, settings, enabled=False, next_attempt_at=now - timedelta(seconds=30)
    )

    redis = FakeRedis()
    queue = FakeQueue()
    result = await sweep_due_deliveries(
        session_factory=db.sessionmaker, queue=queue, redis=redis, settings=settings
    )
    assert result == {"skipped": 0, "failed_disabled": 1, "due": 1, "enqueued": 1}
    assert len(queue.calls) == 1
    assert queue.calls[0]["function"] == "deliver_webhook"
    assert queue.calls[0]["args"] == (str(due.delivery_ids[0]),)
    assert await redis.get(SWEEPER_LOCK_KEY) is None

    async with db.sessionmaker() as session:
        d_due = await session.get(Delivery, due.delivery_ids[0])
        assert d_due.status == DeliveryStatus.PENDING
        assert d_due.next_attempt_at is not None

        d_future = await session.get(Delivery, future.delivery_ids[0])
        assert d_future.status == DeliveryStatus.RETRYING
        assert d_future.last_error is None

        d_disabled = await session.get(Delivery, disabled.delivery_ids[0])
        assert d_disabled.status == DeliveryStatus.FAILED
        assert d_disabled.last_error == "endpoint_disabled"
        assert d_disabled.next_attempt_at is None


async def test_sweeper_respects_batch_size(db, settings_factory):
    settings = settings_factory(sweeper_batch_size=2)
    for _ in range(3):
        await seed_event(
            db.sessionmaker, settings, next_attempt_at=utcnow() - timedelta(seconds=10)
        )

    queue = FakeQueue()
    result = await sweep_due_deliveries(
        session_factory=db.sessionmaker, queue=queue, redis=FakeRedis(), settings=settings
    )
    assert result["due"] == 2
    assert result["enqueued"] == 2
    assert len(queue.calls) == 2


async def test_sweeper_skips_when_lock_is_held(db, settings_factory):
    settings = settings_factory()
    await seed_event(
        db.sessionmaker, settings, next_attempt_at=utcnow() - timedelta(seconds=10)
    )
    redis = FakeRedis()
    await redis.set(SWEEPER_LOCK_KEY, "someone-else", ex=30)
    queue = FakeQueue()

    result = await sweep_due_deliveries(
        session_factory=db.sessionmaker, queue=queue, redis=redis, settings=settings
    )
    assert result == {"skipped": 1, "failed_disabled": 0, "due": 0, "enqueued": 0}
    assert queue.calls == []
    assert await redis.get(SWEEPER_LOCK_KEY) in (b"someone-else", "someone-else")


async def test_sweeper_counts_enqueue_failures(db, settings_factory):
    settings = settings_factory()
    await seed_event(
        db.sessionmaker, settings, next_attempt_at=utcnow() - timedelta(seconds=10)
    )

    class FailingQueue:
        async def enqueue_job(self, *args, **kwargs):
            raise ConnectionError("redis publisher is down")

    result = await sweep_due_deliveries(
        session_factory=db.sessionmaker,
        queue=FailingQueue(),
        redis=FakeRedis(),
        settings=settings,
    )
    assert result["due"] == 1
    assert result["enqueued"] == 0
    assert result["failed_disabled"] == 0

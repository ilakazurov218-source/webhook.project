from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from arq import Worker

from app.config import Settings
from app.worker.context import worker_shutdown, worker_startup

logger = logging.getLogger(__name__)


class EmbeddedWorker:
    """Runs the ARQ worker inside the API process.

    Useful for single-service deployments (e.g. Render free tier where a
    separate background worker service is not available). For real workloads
    run a dedicated worker with ``arq app.worker.settings.WorkerSettings``.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._worker: Worker | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        from app.worker.settings import WorkerSettings

        worker = Worker(
            functions=WorkerSettings.functions,
            cron_jobs=WorkerSettings.cron_jobs,
            redis_settings=WorkerSettings.redis_settings,
            queue_name=self._settings.queue_name,
            on_startup=worker_startup,
            on_shutdown=worker_shutdown,
            ctx={"settings": self._settings},
            handle_signals=False,
            max_jobs=self._settings.worker_max_jobs,
            job_timeout=self._settings.worker_job_timeout,
            max_tries=1,
            keep_result=300,
            poll_delay=0.5,
            health_check_interval=30,
        )
        self._worker = worker
        self._task = asyncio.create_task(worker.async_run(), name="embedded-arq-worker")
        logger.info("embedded worker started")

    async def stop(self) -> None:
        worker, task = self._worker, self._task
        self._worker = None
        self._task = None
        if worker is None:
            return
        with suppress(Exception):
            await worker.close()
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        logger.info("embedded worker stopped")

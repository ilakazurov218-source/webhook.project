from __future__ import annotations

from arq import cron
from arq.connections import RedisSettings

from app.config import get_settings
from app.worker.context import worker_shutdown, worker_startup
from app.worker.tasks import deliver_webhook, sweep_deliveries

_settings = get_settings()


class WorkerSettings:
    """Entry point for ``arq app.worker.settings.WorkerSettings``."""

    functions = [deliver_webhook]
    cron_jobs = [
        cron(
            sweep_deliveries,
            second={0, 30},
            run_at_startup=True,
            unique=True,
            timeout=30,
            keep_result=0,
        )
    ]

    redis_settings = RedisSettings.from_dsn(_settings.redis_url)
    queue_name = _settings.queue_name
    on_startup = worker_startup
    on_shutdown = worker_shutdown
    max_jobs = _settings.worker_max_jobs
    job_timeout = _settings.worker_job_timeout
    max_tries = 1
    keep_result = 300
    health_check_interval = 30
    poll_delay = 0.5

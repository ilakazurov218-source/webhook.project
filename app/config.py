from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WEAK_SECRETS = {"change-me", "dev-secret", "dev-secret-change-me", "secret", "changeme"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Hookstream"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://webhooks:webhooks@localhost:5432/webhooks"
    redis_url: str = "redis://localhost:6379/0"
    app_secret: str = "dev-secret-change-me"

    api_key_prefix: str = "whk_"
    webhook_secret_prefix: str = "whsec_"

    webhook_signature_tolerance_seconds: int = 300
    webhook_user_agent: str = "Hookstream-Webhooks/1.0"
    webhook_max_attempts: int = 6
    webhook_backoff_base_seconds: float = 10.0
    webhook_backoff_factor: float = 2.0
    webhook_backoff_max_seconds: float = 3600.0
    webhook_backoff_jitter: float = 0.25
    webhook_timeout_connect: float = 5.0
    webhook_timeout_read: float = 10.0
    webhook_response_body_limit: int = 2048
    webhook_allow_private_urls: bool = False
    webhook_payload_max_bytes: int = 262_144

    endpoint_failure_threshold: int = 20
    delivery_lock_ttl_seconds: int = 90

    # Swagger UI / OpenAPI are always off in production unless explicitly enabled.
    expose_docs: bool = False
    # Global request body limit (0 disables the check); JSON overhead fits comfortably.
    max_request_body_bytes: int = 1_048_576

    rate_limit_per_minute: int = 120

    queue_name: str = "arq:queue"
    worker_max_jobs: int = 50
    worker_job_timeout: int = 60
    sweeper_batch_size: int = 200
    sweeper_lock_ttl_seconds: int = 25
    embedded_worker: bool = False

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]
        url = url.replace("sslmode=require", "ssl=require")
        self.database_url = url

        self.webhook_backoff_base_seconds = max(0.0, self.webhook_backoff_base_seconds)
        if self.webhook_backoff_factor < 1.0:
            raise ValueError("WEBHOOK_BACKOFF_FACTOR must be >= 1.0")
        if not 0.0 <= self.webhook_backoff_jitter <= 1.0:
            raise ValueError("WEBHOOK_BACKOFF_JITTER must be between 0 and 1")
        if self.webhook_max_attempts < 1:
            raise ValueError("WEBHOOK_MAX_ATTEMPTS must be >= 1")
        if self.endpoint_failure_threshold < 1:
            raise ValueError("ENDPOINT_FAILURE_THRESHOLD must be >= 1")
        if self.max_request_body_bytes < 0:
            raise ValueError("MAX_REQUEST_BODY_BYTES must be >= 0")

        if self.environment.lower() == "production" and (
            len(self.app_secret) < 16 or self.app_secret in WEAK_SECRETS
        ):
            raise ValueError(
                "APP_SECRET must be a strong random value (>= 16 chars) in production. "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()

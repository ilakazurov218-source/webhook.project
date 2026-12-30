from __future__ import annotations

from uuid import UUID

from pydantic import Field, field_validator

from app.core.matching import is_valid_event_pattern
from app.core.url_safety import UrlNotAllowed, parse_webhook_url
from app.schemas.common import APIModel, UTCDateTime


def _check_url_syntax(value: str) -> str:
    try:
        parsed = parse_webhook_url(value)
    except UrlNotAllowed as exc:
        raise ValueError(str(exc)) from exc
    return parsed.url


def _check_name(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("name must not be blank")
    return cleaned


def _check_event_types(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    if not values:
        raise ValueError("event_types must contain at least one pattern (use ['*'] to match everything)")
    if len(values) > 50:
        raise ValueError("event_types must contain at most 50 patterns")
    cleaned: list[str] = []
    for pattern in values:
        stripped = pattern.strip()
        if not is_valid_event_pattern(stripped):
            raise ValueError(
                f"Invalid event pattern {pattern!r}. Allowed characters: letters, digits, '_', '.', '-', '*'; max 100 chars"
            )
        cleaned.append(stripped)
    return list(dict.fromkeys(cleaned))


class EndpointCreate(APIModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=500)
    event_types: list[str] = Field(default_factory=lambda: ["*"])
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _check_name(value)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _check_url_syntax(value)

    @field_validator("event_types")
    @classmethod
    def _validate_event_types(cls, value: list[str]) -> list[str]:
        checked = _check_event_types(value)
        assert checked is not None
        return checked


class EndpointUpdate(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=500)
    event_types: list[str] | None = None
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return _check_name(value) if value is not None else None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str | None) -> str | None:
        return _check_url_syntax(value) if value is not None else None

    @field_validator("event_types")
    @classmethod
    def _validate_event_types(cls, value: list[str] | None) -> list[str] | None:
        return _check_event_types(value)


class EndpointOut(APIModel):
    id: UUID
    name: str
    url: str
    description: str | None
    event_types: list[str]
    enabled: bool
    consecutive_failures: int
    disabled_at: UTCDateTime | None
    disabled_reason: str | None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class EndpointWithSecret(EndpointOut):
    secret: str

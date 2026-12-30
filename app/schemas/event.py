from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import AliasChoices, Field, field_validator

from app.core.matching import is_valid_event_type
from app.schemas.common import APIModel, UTCDateTime
from app.schemas.delivery import DeliveryOut


class EventCreate(APIModel):
    type: str = Field(min_length=1, max_length=100)
    data: dict[str, Any]
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)
    endpoint_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("type")
    @classmethod
    def _validate_type(cls, value: str) -> str:
        if not is_valid_event_type(value):
            raise ValueError(
                "type must start with a letter or digit and contain only letters, digits, '_', '.', '-' (max 100 chars)"
            )
        return value

    @field_validator("idempotency_key")
    @classmethod
    def _validate_idempotency_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("idempotency_key must not be blank")
        return cleaned

    @field_validator("endpoint_ids")
    @classmethod
    def _dedupe_endpoint_ids(cls, value: list[UUID] | None) -> list[UUID] | None:
        if value is None:
            return None
        return list(dict.fromkeys(value))


class EventOut(APIModel):
    id: UUID
    type: str = Field(validation_alias=AliasChoices("type", "event_type"))
    data: dict[str, Any] = Field(validation_alias=AliasChoices("data", "payload"))
    idempotency_key: str | None
    created_at: UTCDateTime


class EventWithDeliveries(EventOut):
    delivery_ids: list[UUID]


class EventDetail(EventOut):
    deliveries: list[DeliveryOut]

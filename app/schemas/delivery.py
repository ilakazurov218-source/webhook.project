from __future__ import annotations

from uuid import UUID

from app.db.models import DeliveryStatus
from app.schemas.common import APIModel, EndpointSummary, EventSummary, UTCDateTime


class AttemptOut(APIModel):
    id: UUID
    attempt_number: int
    response_status: int | None
    response_body: str | None
    error: str | None
    duration_ms: int | None
    created_at: UTCDateTime


class DeliveryOut(APIModel):
    id: UUID
    event_id: UUID
    endpoint_id: UUID
    status: DeliveryStatus
    attempt_count: int
    max_attempts: int
    next_attempt_at: UTCDateTime | None
    last_attempt_at: UTCDateTime | None
    succeeded_at: UTCDateTime | None
    last_error: str | None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class DeliveryDetailOut(DeliveryOut):
    attempts: list[AttemptOut]
    event: EventSummary
    endpoint: EndpointSummary

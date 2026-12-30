from __future__ import annotations

from uuid import UUID

from app.schemas.common import APIModel, UTCDateTime


class ApiKeyInfo(APIModel):
    id: UUID
    name: str
    key_prefix: str
    last_used_at: UTCDateTime | None
    created_at: UTCDateTime


class TenantMe(APIModel):
    id: UUID
    name: str
    created_at: UTCDateTime
    api_key: ApiKeyInfo

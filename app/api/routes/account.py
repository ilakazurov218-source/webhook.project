from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import AuthContext, get_auth_context
from app.schemas.tenant import ApiKeyInfo, TenantMe

router = APIRouter(tags=["Account"])


@router.get("/me", response_model=TenantMe, summary="Current tenant and API key info")
async def get_me(auth: AuthContext = Depends(get_auth_context)) -> TenantMe:
    return TenantMe(
        id=auth.tenant.id,
        name=auth.tenant.name,
        created_at=auth.tenant.created_at,
        api_key=ApiKeyInfo.model_validate(auth.api_key),
    )

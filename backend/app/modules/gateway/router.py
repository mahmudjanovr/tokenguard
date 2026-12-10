"""Gateway API key management REST endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.network import resolve_client_ip
from app.db.models import GatewayKey, User
from app.modules.auth.dependencies import get_current_user
from app.modules.gateway.schemas import (
    GatewayKeyCreateRequest,
    GatewayKeyCreateResponse,
    GatewayKeyResponse,
)
from app.modules.gateway.service import (
    GatewayKeyNotFoundError,
    create_gateway_key,
    list_gateway_keys,
    revoke_gateway_key,
)

router = APIRouter(prefix="/gateway-keys", tags=["gateway-keys"])


def _client_ip(request: Request) -> str | None:
    return resolve_client_ip(request)


@router.post(
    "",
    response_model=GatewayKeyCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new gateway API key",
)
async def create_key(
    payload: GatewayKeyCreateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GatewayKeyCreateResponse:
    """Issue a new virtual gateway API key and return the raw key once."""
    key, raw_key = await create_gateway_key(
        db,
        user_id=current_user.id,
        payload=payload,
        ip_address=_client_ip(request),
    )
    return GatewayKeyCreateResponse(
        id=key.id,
        name=key.name,
        key_prefix=key.key_prefix,
        scopes=key.scopes,
        is_active=key.is_active,
        expires_at=key.expires_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
        created_at=key.created_at,
        raw_key=raw_key,
    )


@router.get(
    "",
    response_model=list[GatewayKeyResponse],
    summary="List gateway API keys for the current user",
)
async def list_keys(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[GatewayKey]:
    """List all gateway API keys (masked prefixes only)."""
    return await list_gateway_keys(db, user_id=current_user.id)


@router.post(
    "/{key_id}/revoke",
    response_model=GatewayKeyResponse,
    summary="Revoke a gateway API key",
)
async def revoke_key(
    key_id: uuid.UUID,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> GatewayKey:
    """Revoke a gateway API key owned by the authenticated user."""
    try:
        return await revoke_gateway_key(
            db,
            user_id=current_user.id,
            key_id=key_id,
            ip_address=_client_ip(request),
        )
    except GatewayKeyNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Gateway key not found",
        ) from exc

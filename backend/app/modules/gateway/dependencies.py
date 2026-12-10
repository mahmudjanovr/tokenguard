"""FastAPI dependencies for Central AI Gateway authentication and infrastructure."""

from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import CacheBackend, get_cache_client
from app.db.models import GatewayKey, User
from app.modules.auth.service import get_user_by_id
from app.modules.gateway.service import verify_gateway_key

_gateway_bearer = HTTPBearer(auto_error=False)
_REQUIRED_SCOPE = "gateway:invoke"


@dataclass(frozen=True)
class GatewayAuthContext:
    """Validated virtual gateway key and its active owning user."""

    gateway_key: GatewayKey
    user: User


async def get_gateway_key_context(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_gateway_bearer)],
    db: Annotated[AsyncSession, Depends(get_db)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> GatewayAuthContext:
    """Authenticate a client request using a virtual TokenGuard gateway API key."""
    raw_key: str | None = None
    if credentials is not None and credentials.scheme.lower() == "bearer":
        raw_key = credentials.credentials.strip()
    elif x_api_key is not None and x_api_key.strip():
        raw_key = x_api_key.strip()

    if not raw_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Gateway API key required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    gateway_key = await verify_gateway_key(db, raw_key)
    if gateway_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked gateway API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = await get_user_by_id(db, gateway_key.user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Gateway key owner account is inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if _REQUIRED_SCOPE not in (gateway_key.scopes or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Gateway key missing required scope: {_REQUIRED_SCOPE}",
        )

    return GatewayAuthContext(gateway_key=gateway_key, user=user)


def get_gateway_cache() -> CacheBackend:
    """Provide the configured cache backend (overridable in tests)."""
    return get_cache_client()


def get_provider_http_client() -> httpx.AsyncClient | None:
    """Provide an optional shared httpx.AsyncClient (overridable in tests)."""
    return None

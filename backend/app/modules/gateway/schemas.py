"""Pydantic schemas for Gateway API key management."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class GatewayKeyCreateRequest(BaseModel):
    """Request payload to issue a new virtual gateway API key."""

    name: str = Field(min_length=1, max_length=120)
    scopes: list[str] = Field(default_factory=lambda: ["gateway:invoke"])
    expires_at: datetime | None = None


class GatewayKeyResponse(BaseModel):
    """Public metadata for a gateway API key (never exposes raw key or hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    key_prefix: str
    scopes: list[str]
    is_active: bool
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class GatewayKeyCreateResponse(GatewayKeyResponse):
    """Returned once upon key creation; raw_key cannot be retrieved again."""

    raw_key: str

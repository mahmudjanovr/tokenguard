"""Pydantic schemas for Gateway API key management."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.providers.base import ProviderChatMessage, ProviderName, TokenUsage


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


class GatewayChatRequest(BaseModel):
    """Normalized Central AI Gateway chat completion request."""

    provider: ProviderName
    model: str = Field(min_length=1, max_length=128)
    messages: list[ProviderChatMessage] = Field(min_length=1)
    max_tokens: int | None = Field(default=None, ge=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    credential_id: uuid.UUID | None = None


class GatewayChatResponse(BaseModel):
    """Normalized Central AI Gateway chat completion response with usage & cost telemetry."""

    provider: str
    model: str
    content: str
    finish_reason: str | None = None
    usage: TokenUsage
    usage_log_id: uuid.UUID
    cost_amount: Decimal | None = None
    cost_status: str
    currency: str | None = None
    latency_ms: int
    provider_request_id: str | None = None

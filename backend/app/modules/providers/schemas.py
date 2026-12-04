"""Pydantic schemas for provider credentials and model catalog."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.modules.providers.base import ProviderName


class ProviderCredentialCreateRequest(BaseModel):
    """Request to store an encrypted upstream provider API key."""

    provider: ProviderName
    label: str = Field(min_length=1, max_length=120)
    api_key: str = Field(min_length=1, max_length=512)


class ProviderCredentialUpdateRequest(BaseModel):
    """Request to rotate an API key or update label/active state."""

    label: str | None = Field(default=None, min_length=1, max_length=120)
    api_key: str | None = Field(default=None, min_length=1, max_length=512)
    is_active: bool | None = None


class ProviderCredentialResponse(BaseModel):
    """Public credential metadata (never exposes encrypted or raw API key)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    label: str
    key_hint: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ProviderCredentialValidateResponse(BaseModel):
    """Result of validating a stored provider credential against the provider API."""

    credential_id: uuid.UUID
    provider: str
    valid: bool


class ProviderModelResponse(BaseModel):
    """Stored provider model catalog entry (no pricing)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    model_id: str
    display_name: str | None
    context_window: int | None
    capabilities: list[str]
    is_active: bool

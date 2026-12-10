"""Pydantic schemas for RPM/TPM rate-limit rule management."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RateLimitRuleCreateRequest(BaseModel):
    """Payload to create an account-wide or gateway-key-scoped RPM/TPM rule."""

    name: str = Field(min_length=1, max_length=120)
    gateway_key_id: uuid.UUID | None = None
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1)
    is_active: bool = True

    @model_validator(mode="after")
    def validate_at_least_one_limit(self) -> "RateLimitRuleCreateRequest":
        if self.rpm_limit is None and self.tpm_limit is None:
            raise ValueError("At least one of rpm_limit or tpm_limit must be specified")
        return self


class RateLimitRuleUpdateRequest(BaseModel):
    """Payload to update an existing rate-limit rule."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1)
    is_active: bool | None = None


class RateLimitRuleResponse(BaseModel):
    """Public representation of a rate-limit rule."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    gateway_key_id: uuid.UUID | None
    name: str
    rpm_limit: int | None
    tpm_limit: int | None
    is_active: bool
    created_at: datetime
    updated_at: datetime

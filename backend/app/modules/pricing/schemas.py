"""Pydantic schemas for dynamic model pricing management."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelPricingCreateRequest(BaseModel):
    """Admin payload to create a model pricing record."""

    provider: str = Field(min_length=1, max_length=32)
    model_name: str = Field(min_length=1, max_length=128)
    input_cost_per_million: Decimal = Field(ge=Decimal("0"))
    output_cost_per_million: Decimal = Field(ge=Decimal("0"))
    cached_input_cost_per_million: Decimal | None = Field(default=None, ge=Decimal("0"))
    currency: str = Field(default="USD", min_length=3, max_length=3)
    pricing_unit: Literal["per_1m_tokens"] = "per_1m_tokens"
    effective_from: datetime
    effective_to: datetime | None = None
    source_url: str | None = Field(default=None, max_length=512)
    last_verified_at: datetime | None = None
    is_active: bool = True

    @model_validator(mode="after")
    def validate_dates(self) -> "ModelPricingCreateRequest":
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be strictly greater than effective_from")
        return self


class ModelPricingUpdateRequest(BaseModel):
    """Admin payload to version rates or update metadata for a pricing record."""

    input_cost_per_million: Decimal | None = Field(default=None, ge=Decimal("0"))
    output_cost_per_million: Decimal | None = Field(default=None, ge=Decimal("0"))
    cached_input_cost_per_million: Decimal | None = Field(default=None, ge=Decimal("0"))
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    source_url: str | None = Field(default=None, max_length=512)
    last_verified_at: datetime | None = None
    is_active: bool | None = None


class ModelPricingResponse(BaseModel):
    """Public model pricing representation."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    model_name: str
    input_cost_per_million: Decimal
    output_cost_per_million: Decimal
    cached_input_cost_per_million: Decimal | None
    currency: str
    pricing_unit: str
    effective_from: datetime
    effective_to: datetime | None
    source_url: str | None
    last_verified_at: datetime | None
    is_active: bool
    created_at: datetime
    updated_at: datetime

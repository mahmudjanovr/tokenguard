"""Pydantic schemas for usage recording, pagination, and multi-currency analytics."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class UsageRecordInput(BaseModel):
    """Input DTO for recording a token usage event."""

    user_id: uuid.UUID
    provider: str = Field(min_length=1, max_length=32)
    model_name: str = Field(min_length=1, max_length=128)
    provider_credential_id: uuid.UUID | None = None
    gateway_key_id: uuid.UUID | None = None
    request_id: str | None = Field(default=None, max_length=128)
    idempotency_key: str | None = Field(default=None, max_length=128)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    usage_source: Literal["provider_reported", "estimated", "missing"] = "missing"
    request_status: str = Field(default="success", max_length=32)
    status_code: int | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    input_includes_cached: bool = True
    created_at: datetime | None = None


class UsageLogResponse(BaseModel):
    """Public usage log entry."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: str
    model_name: str
    provider_credential_id: uuid.UUID | None
    request_id: str | None
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    total_tokens: int | None
    usage_source: str
    request_status: str
    pricing_id: uuid.UUID | None
    pricing_snapshot: dict[str, Any] | None
    cost_amount: Decimal | None
    cost_status: str
    currency: str | None
    status_code: int | None
    latency_ms: int | None
    created_at: datetime


class PaginatedUsageResponse(BaseModel):
    """Paginated usage logs."""

    items: list[UsageLogResponse]
    total: int
    limit: int
    offset: int


class CurrencyCostTotal(BaseModel):
    """Monetary total for a single explicit currency."""

    currency: str
    known_cost_total: Decimal
    complete_cost_requests: int


class UsageSummaryResponse(BaseModel):
    """Aggregated usage and currency-separated cost summary."""

    total_requests: int
    complete_cost_requests: int
    incomplete_cost_requests: int
    has_incomplete_costs: bool
    missing_usage_requests: int
    known_input_tokens: int
    known_output_tokens: int
    known_cached_input_tokens: int
    known_total_tokens: int
    known_cost_total: Decimal | None = None
    currency: str | None = None
    costs_by_currency: list[CurrencyCostTotal] = Field(default_factory=list)


class UsageByProviderItem(BaseModel):
    """Usage aggregation grouped by provider and currency."""

    provider: str
    currency: str | None = None
    total_requests: int
    complete_cost_requests: int
    incomplete_cost_requests: int
    has_incomplete_costs: bool
    known_input_tokens: int
    known_output_tokens: int
    known_cached_input_tokens: int
    known_total_tokens: int
    known_cost_total: Decimal


class UsageByModelItem(BaseModel):
    """Usage aggregation grouped by provider, model, and currency."""

    provider: str
    model_name: str
    currency: str | None = None
    total_requests: int
    complete_cost_requests: int
    incomplete_cost_requests: int
    has_incomplete_costs: bool
    known_input_tokens: int
    known_output_tokens: int
    known_cached_input_tokens: int
    known_total_tokens: int
    known_cost_total: Decimal


class UsageTimelinePoint(BaseModel):
    """Daily UTC usage aggregation point grouped by date and currency."""

    date: str
    currency: str | None = None
    total_requests: int
    complete_cost_requests: int
    incomplete_cost_requests: int
    has_incomplete_costs: bool
    known_input_tokens: int
    known_output_tokens: int
    known_total_tokens: int
    known_cost_total: Decimal

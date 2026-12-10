"""Pydantic schemas for budget management and live spend status."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

BudgetPeriod = Literal["daily", "weekly", "monthly"]
BudgetStatus = Literal["ok", "warning", "exceeded"]


class BudgetCreateRequest(BaseModel):
    """Payload to create an account-wide or gateway-key-scoped spending budget."""

    name: str = Field(min_length=1, max_length=120)
    gateway_key_id: uuid.UUID | None = None
    period: BudgetPeriod
    limit_amount: Decimal = Field(gt=Decimal("0"))
    soft_alert_ratio: Decimal = Field(
        default=Decimal("0.8000"),
        gt=Decimal("0"),
        le=Decimal("1"),
    )
    hard_stop: bool = True
    is_active: bool = True


class BudgetUpdateRequest(BaseModel):
    """Payload to update an existing spending budget."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    period: BudgetPeriod | None = None
    limit_amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    soft_alert_ratio: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("1"))
    hard_stop: bool | None = None
    is_active: bool | None = None


class BudgetResponse(BaseModel):
    """Public budget representation enriched with live UTC period spend."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    gateway_key_id: uuid.UUID | None
    name: str
    period: str
    limit_amount: Decimal
    soft_alert_ratio: Decimal
    hard_stop: bool
    is_active: bool
    current_spend: Decimal
    remaining_amount: Decimal
    utilization_ratio: Decimal
    status: BudgetStatus
    created_at: datetime
    updated_at: datetime

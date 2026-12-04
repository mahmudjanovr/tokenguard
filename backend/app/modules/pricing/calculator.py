"""Decimal-exclusive token cost calculation service."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

_ONE_MILLION = Decimal("1000000")
_COST_QUANTUM = Decimal("0.00000001")
_SUPPORTED_PRICING_UNITS = ("per_1m_tokens",)


class InvalidUsageCostInputError(ValueError):
    """Raised when token counts, pricing rates, units, or currencies are invalid."""


@dataclass(frozen=True)
class PricingRates:
    """Normalized pricing rates per 1M tokens."""

    input_cost_per_million: Decimal
    output_cost_per_million: Decimal
    cached_input_cost_per_million: Decimal | None
    currency: str = "USD"
    pricing_unit: str = "per_1m_tokens"


@dataclass(frozen=True)
class CostCalculationResult:
    """Result of calculating usage cost without fabricating missing values."""

    cost_amount: Decimal | None
    cost_status: Literal["complete", "incomplete"]
    currency: str | None
    billable_input_tokens: int | None
    incomplete_reason: str | None = None


def _validate_pricing(pricing: PricingRates, expected_currency: str | None) -> None:
    if pricing.pricing_unit not in _SUPPORTED_PRICING_UNITS:
        raise InvalidUsageCostInputError(f"Unsupported pricing_unit: {pricing.pricing_unit}")
    if len(pricing.currency) != 3 or not pricing.currency.isalpha():
        raise InvalidUsageCostInputError(f"Invalid currency code: {pricing.currency}")
    if expected_currency is not None and pricing.currency.upper() != expected_currency.upper():
        raise InvalidUsageCostInputError(
            f"Currency mismatch: expected {expected_currency.upper()}, got {pricing.currency}"
        )
    if pricing.input_cost_per_million < Decimal("0"):
        raise InvalidUsageCostInputError("input_cost_per_million cannot be negative")
    if pricing.output_cost_per_million < Decimal("0"):
        raise InvalidUsageCostInputError("output_cost_per_million cannot be negative")
    if (
        pricing.cached_input_cost_per_million is not None
        and pricing.cached_input_cost_per_million < Decimal("0")
    ):
        raise InvalidUsageCostInputError("cached_input_cost_per_million cannot be negative")


def calculate_usage_cost(
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None,
    pricing: PricingRates | None,
    input_includes_cached: bool = True,
    expected_currency: str | None = None,
) -> CostCalculationResult:
    """Calculate exact Decimal cost from token counts and per-1M pricing rates.

    - Negative token counts, negative prices, unsupported pricing_unit, currency mismatches,
      and cached_input_tokens > input_tokens (when input_includes_cached=True) raise
      InvalidUsageCostInputError instead of clamping or fabricating values.
    - Missing token counts, missing pricing, or missing cached pricing when cached tokens > 0
      return cost_status="incomplete" and cost_amount=None.
    - When input_includes_cached is True, billable_input_tokens = input - cached
      so cached tokens are never double-counted.
    """
    if input_tokens is not None and input_tokens < 0:
        raise InvalidUsageCostInputError("input_tokens cannot be negative")
    if output_tokens is not None and output_tokens < 0:
        raise InvalidUsageCostInputError("output_tokens cannot be negative")
    if cached_input_tokens is not None and cached_input_tokens < 0:
        raise InvalidUsageCostInputError("cached_input_tokens cannot be negative")
    if (
        input_includes_cached
        and input_tokens is not None
        and cached_input_tokens is not None
        and cached_input_tokens > input_tokens
    ):
        raise InvalidUsageCostInputError(
            "cached_input_tokens cannot exceed input_tokens when input_includes_cached is True"
        )

    if pricing is None:
        return CostCalculationResult(
            cost_amount=None,
            cost_status="incomplete",
            currency=None,
            billable_input_tokens=None,
            incomplete_reason="missing_pricing",
        )

    _validate_pricing(pricing, expected_currency)

    if input_tokens is None or output_tokens is None:
        return CostCalculationResult(
            cost_amount=None,
            cost_status="incomplete",
            currency=pricing.currency.upper(),
            billable_input_tokens=None,
            incomplete_reason="missing_token_usage",
        )

    effective_cached = cached_input_tokens or 0
    if effective_cached > 0 and pricing.cached_input_cost_per_million is None:
        return CostCalculationResult(
            cost_amount=None,
            cost_status="incomplete",
            currency=pricing.currency.upper(),
            billable_input_tokens=None,
            incomplete_reason="missing_cached_input_pricing",
        )

    billable_input = input_tokens - effective_cached if input_includes_cached else input_tokens

    input_cost = (Decimal(billable_input) * pricing.input_cost_per_million) / _ONE_MILLION
    output_cost = (Decimal(output_tokens) * pricing.output_cost_per_million) / _ONE_MILLION
    cached_rate = pricing.cached_input_cost_per_million or Decimal("0")
    cached_cost = (Decimal(effective_cached) * cached_rate) / _ONE_MILLION

    total = (input_cost + output_cost + cached_cost).quantize(
        _COST_QUANTUM,
        rounding=ROUND_HALF_UP,
    )
    return CostCalculationResult(
        cost_amount=total,
        cost_status="complete",
        currency=pricing.currency.upper(),
        billable_input_tokens=billable_input,
    )

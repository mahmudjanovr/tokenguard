"""Budget CRUD, UTC period spend calculation, and atomic pre-flight reservations."""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from weakref import WeakValueDictionary

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Budget, BudgetReservation, GatewayKey, UsageLog
from app.modules.audit.service import record_audit_event
from app.modules.budgets.schemas import (
    BudgetCreateRequest,
    BudgetResponse,
    BudgetStatus,
    BudgetUpdateRequest,
)
from app.modules.pricing.calculator import PricingRates, calculate_usage_cost
from app.modules.pricing.service import get_applicable_pricing
from app.modules.providers.base import ProviderChatMessage

_COST_QUANTUM = Decimal("0.00000001")
_RATIO_QUANTUM = Decimal("0.0001")
_SUPPORTED_BUDGET_CURRENCY = "USD"
_SQLITE_USER_LOCKS: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()


class BudgetNotFoundError(ValueError):
    """Raised when a budget does not exist or is not owned by the user."""


class BudgetOwnershipError(ValueError):
    """Raised when a referenced gateway key does not belong to the user."""


class UnsupportedBudgetCurrencyError(ValueError):
    """Raised when non-USD pricing is evaluated under the USD-only budget accounting contract."""


class BudgetExceededError(Exception):
    """Raised when a hard-stop spending budget has been reached or exceeded."""

    def __init__(
        self,
        *,
        budget_id: uuid.UUID,
        budget_name: str,
        period: str,
        limit_amount: Decimal,
        current_spend: Decimal,
    ) -> None:
        super().__init__(
            f"Hard-stop budget '{budget_name}' ({period}) exceeded: "
            f"{current_spend} / {limit_amount}"
        )
        self.budget_id = budget_id
        self.budget_name = budget_name
        self.period = period
        self.limit_amount = limit_amount
        self.current_spend = current_spend


@dataclass(frozen=True)
class BudgetWarning:
    """Soft-alert or soft-exceeded warning emitted on gateway responses."""

    budget_id: uuid.UUID
    budget_name: str
    period: str
    limit_amount: Decimal
    current_spend: Decimal
    utilization_ratio: Decimal
    exceeded_soft: bool


@dataclass(frozen=True)
class BudgetCheckResult:
    """Result of evaluating all applicable active budgets before an AI request."""

    budgets_checked: int
    warnings: list[BudgetWarning]


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def get_period_start_utc(period: str, now: datetime | None = None) -> datetime:
    """Compute the UTC start timestamp for a daily, weekly (ISO Monday), or monthly budget."""
    ref = _ensure_utc(now) if now is not None else datetime.now(UTC)
    day_start = ref.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "daily":
        return day_start
    if period == "weekly":
        return day_start - timedelta(days=day_start.weekday())
    if period == "monthly":
        return day_start.replace(day=1)
    raise ValueError(f"Unsupported budget period: {period}")


def _to_decimal(val: object) -> Decimal:
    if val is None:
        return Decimal("0").quantize(_COST_QUANTUM)
    dec = val if isinstance(val, Decimal) else Decimal(str(val))
    return dec.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)


async def get_budget_spend(
    db: AsyncSession,
    budget: Budget,
    *,
    now: datetime | None = None,
) -> Decimal:
    """Calculate exact Decimal spend for a budget's current UTC period."""
    period_start = get_period_start_utc(budget.period, now)
    clauses = [
        UsageLog.user_id == budget.user_id,
        UsageLog.cost_status == "complete",
        UsageLog.cost_amount.is_not(None),
        UsageLog.currency == _SUPPORTED_BUDGET_CURRENCY,
        UsageLog.created_at >= period_start,
    ]
    if budget.gateway_key_id is not None:
        clauses.append(UsageLog.gateway_key_id == budget.gateway_key_id)

    raw_sum = await db.scalar(select(func.sum(UsageLog.cost_amount)).where(*clauses))
    return _to_decimal(raw_sum)


def build_budget_response(budget: Budget, current_spend: Decimal) -> BudgetResponse:
    """Enrich a Budget ORM object with live spend, remaining amount, ratio, and status."""
    limit_amt = _to_decimal(budget.limit_amount)
    spend = _to_decimal(current_spend)
    remaining = max(Decimal("0").quantize(_COST_QUANTUM), limit_amt - spend)
    ratio = (
        (spend / limit_amt).quantize(_RATIO_QUANTUM, rounding=ROUND_HALF_UP)
        if limit_amt > Decimal("0")
        else Decimal("0.0000")
    )
    if spend >= limit_amt:
        status_label: BudgetStatus = "exceeded"
    elif ratio >= budget.soft_alert_ratio:
        status_label = "warning"
    else:
        status_label = "ok"

    return BudgetResponse(
        id=budget.id,
        user_id=budget.user_id,
        gateway_key_id=budget.gateway_key_id,
        name=budget.name,
        period=budget.period,
        limit_amount=limit_amt,
        soft_alert_ratio=budget.soft_alert_ratio,
        hard_stop=budget.hard_stop,
        is_active=budget.is_active,
        current_spend=spend,
        remaining_amount=remaining,
        utilization_ratio=ratio,
        status=status_label,
        created_at=budget.created_at,
        updated_at=budget.updated_at,
    )


async def _verify_gateway_key_ownership(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID | None,
) -> None:
    if gateway_key_id is None:
        return
    key = await db.scalar(
        select(GatewayKey.id).where(
            GatewayKey.id == gateway_key_id,
            GatewayKey.user_id == user_id,
        )
    )
    if key is None:
        raise BudgetOwnershipError("Gateway key not found for user")


async def create_budget(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    payload: BudgetCreateRequest,
    ip_address: str | None = None,
) -> BudgetResponse:
    """Create a user-owned budget and return its initial spend status."""
    await _verify_gateway_key_ownership(
        db,
        user_id=user_id,
        gateway_key_id=payload.gateway_key_id,
    )
    budget = Budget(
        user_id=user_id,
        gateway_key_id=payload.gateway_key_id,
        name=payload.name.strip(),
        period=payload.period,
        limit_amount=payload.limit_amount.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP),
        soft_alert_ratio=payload.soft_alert_ratio.quantize(_RATIO_QUANTUM, rounding=ROUND_HALF_UP),
        hard_stop=payload.hard_stop,
        is_active=payload.is_active,
    )
    db.add(budget)
    await db.flush()
    await record_audit_event(
        db,
        event_type="budget.created",
        user_id=user_id,
        resource_type="budget",
        resource_id=str(budget.id),
        ip_address=ip_address,
        metadata={
            "name": budget.name,
            "period": budget.period,
            "limit_amount": str(budget.limit_amount),
            "hard_stop": budget.hard_stop,
        },
    )
    await db.commit()
    await db.refresh(budget)
    spend = await get_budget_spend(db, budget)
    return build_budget_response(budget, spend)


async def list_budgets(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> list[BudgetResponse]:
    """List all budgets owned by the user with live period spend."""
    budgets = list(
        (
            await db.scalars(
                select(Budget)
                .where(Budget.user_id == user_id)
                .order_by(Budget.created_at.desc())
            )
        ).all()
    )
    responses: list[BudgetResponse] = []
    for budget in budgets:
        spend = await get_budget_spend(db, budget, now=now)
        responses.append(build_budget_response(budget, spend))
    return responses


async def _get_budget_model(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    budget_id: uuid.UUID,
) -> Budget:
    budget = await db.scalar(
        select(Budget).where(Budget.id == budget_id, Budget.user_id == user_id)
    )
    if budget is None:
        raise BudgetNotFoundError("Budget not found")
    return budget


async def get_budget(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    budget_id: uuid.UUID,
    now: datetime | None = None,
) -> BudgetResponse:
    """Fetch a single user-owned budget with live spend status."""
    budget = await _get_budget_model(db, user_id=user_id, budget_id=budget_id)
    spend = await get_budget_spend(db, budget, now=now)
    return build_budget_response(budget, spend)


async def update_budget(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    budget_id: uuid.UUID,
    payload: BudgetUpdateRequest,
    ip_address: str | None = None,
) -> BudgetResponse:
    """Update mutable settings on a user-owned budget."""
    budget = await _get_budget_model(db, user_id=user_id, budget_id=budget_id)
    fields_set = payload.model_fields_set

    if "name" in fields_set and payload.name is not None:
        budget.name = payload.name.strip()
    if "period" in fields_set and payload.period is not None:
        budget.period = payload.period
    if "limit_amount" in fields_set and payload.limit_amount is not None:
        budget.limit_amount = payload.limit_amount.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)
    if "soft_alert_ratio" in fields_set and payload.soft_alert_ratio is not None:
        budget.soft_alert_ratio = payload.soft_alert_ratio.quantize(
            _RATIO_QUANTUM, rounding=ROUND_HALF_UP
        )
    if "hard_stop" in fields_set and payload.hard_stop is not None:
        budget.hard_stop = payload.hard_stop
    if "is_active" in fields_set and payload.is_active is not None:
        budget.is_active = payload.is_active

    await record_audit_event(
        db,
        event_type="budget.updated",
        user_id=user_id,
        resource_type="budget",
        resource_id=str(budget.id),
        ip_address=ip_address,
        metadata={
            "name": budget.name,
            "period": budget.period,
            "limit_amount": str(budget.limit_amount),
            "hard_stop": budget.hard_stop,
            "is_active": budget.is_active,
        },
    )
    await db.commit()
    await db.refresh(budget)
    spend = await get_budget_spend(db, budget)
    return build_budget_response(budget, spend)


async def delete_budget(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    budget_id: uuid.UUID,
    ip_address: str | None = None,
) -> None:
    """Delete a user-owned budget."""
    budget = await _get_budget_model(db, user_id=user_id, budget_id=budget_id)
    budget_id_str = str(budget.id)
    budget_name = budget.name
    await db.delete(budget)
    await record_audit_event(
        db,
        event_type="budget.deleted",
        user_id=user_id,
        resource_type="budget",
        resource_id=budget_id_str,
        ip_address=ip_address,
        metadata={"name": budget_name},
    )
    await db.commit()


async def evaluate_budgets_preflight(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID | None,
    now: datetime | None = None,
    ip_address: str | None = None,
) -> BudgetCheckResult:
    """Evaluate active budgets before dispatching an upstream AI call."""
    scope_clause = (
        or_(Budget.gateway_key_id.is_(None), Budget.gateway_key_id == gateway_key_id)
        if gateway_key_id is not None
        else Budget.gateway_key_id.is_(None)
    )
    budgets = list(
        (
            await db.scalars(
                select(Budget)
                .where(
                    Budget.user_id == user_id,
                    Budget.is_active.is_(True),
                    scope_clause,
                )
                .order_by(Budget.created_at.asc())
            )
        ).all()
    )
    if not budgets:
        return BudgetCheckResult(budgets_checked=0, warnings=[])

    warnings: list[BudgetWarning] = []
    audit_added = False

    for budget in budgets:
        spend = await get_budget_spend(db, budget, now=now)
        limit_amt = _to_decimal(budget.limit_amount)
        ratio = (
            (spend / limit_amt).quantize(_RATIO_QUANTUM, rounding=ROUND_HALF_UP)
            if limit_amt > Decimal("0")
            else Decimal("0.0000")
        )

        if spend >= limit_amt and budget.hard_stop:
            await record_audit_event(
                db,
                event_type="budget.hard_stop_blocked",
                user_id=user_id,
                resource_type="budget",
                resource_id=str(budget.id),
                ip_address=ip_address,
                metadata={
                    "budget_name": budget.name,
                    "period": budget.period,
                    "current_spend": str(spend),
                    "limit_amount": str(limit_amt),
                },
            )
            await db.commit()
            raise BudgetExceededError(
                budget_id=budget.id,
                budget_name=budget.name,
                period=budget.period,
                limit_amount=limit_amt,
                current_spend=spend,
            )

        if ratio >= budget.soft_alert_ratio or spend >= limit_amt:
            exceeded_soft = spend >= limit_amt
            warnings.append(
                BudgetWarning(
                    budget_id=budget.id,
                    budget_name=budget.name,
                    period=budget.period,
                    limit_amount=limit_amt,
                    current_spend=spend,
                    utilization_ratio=ratio,
                    exceeded_soft=exceeded_soft,
                )
            )
            await record_audit_event(
                db,
                event_type="budget.exceeded_soft" if exceeded_soft else "budget.soft_alert",
                user_id=user_id,
                resource_type="budget",
                resource_id=str(budget.id),
                ip_address=ip_address,
                metadata={
                    "budget_name": budget.name,
                    "period": budget.period,
                    "current_spend": str(spend),
                    "limit_amount": str(limit_amt),
                    "utilization_ratio": str(ratio),
                },
            )
            audit_added = True

    if audit_added:
        await db.commit()

    return BudgetCheckResult(budgets_checked=len(budgets), warnings=warnings)


@dataclass(frozen=True)
class BudgetReservationResult:
    """Result of atomically reserving estimated spend across applicable budgets."""

    budgets_checked: int
    warnings: list[BudgetWarning]
    reservation_ids: list[uuid.UUID]
    request_token: str
    estimated_cost: Decimal


def _is_postgresql(db: AsyncSession) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _get_sqlite_user_lock(user_id: uuid.UUID) -> asyncio.Lock:
    lock = _SQLITE_USER_LOCKS.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _SQLITE_USER_LOCKS[user_id] = lock
    return lock


async def estimate_request_cost(
    db: AsyncSession,
    *,
    provider: str,
    model_name: str,
    messages: Sequence[ProviderChatMessage],
    max_tokens: int | None = None,
    now: datetime | None = None,
) -> Decimal:
    """Estimate exact Decimal pre-flight request cost from configured ModelPricing.

    Uses integer character heuristics for prompt tokens and max_tokens (or configured
    default output tokens) for completion tokens. Returns 0 when no pricing row exists.
    """
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    pricing = await get_applicable_pricing(
        db,
        provider=provider.strip().lower(),
        model_name=model_name.strip(),
        at_time=ref_now,
    )
    if pricing is None:
        return Decimal("0").quantize(_COST_QUANTUM)
    if pricing.currency.strip().upper() != _SUPPORTED_BUDGET_CURRENCY:
        raise UnsupportedBudgetCurrencyError(
            f"Unsupported pricing currency '{pricing.currency}': "
            f"only {_SUPPORTED_BUDGET_CURRENCY} is supported for budget accounting"
        )

    total_chars = sum(len(msg.content) for msg in messages)
    estimated_input_tokens = max(1, (total_chars + 3) // 4) + (4 * len(messages))
    estimated_output_tokens = (
        max_tokens
        if max_tokens is not None
        else max(0, settings.BUDGET_DEFAULT_ESTIMATED_OUTPUT_TOKENS)
    )
    rates = PricingRates(
        input_cost_per_million=pricing.input_cost_per_million,
        output_cost_per_million=pricing.output_cost_per_million,
        cached_input_cost_per_million=pricing.cached_input_cost_per_million,
        currency=pricing.currency,
        pricing_unit=pricing.pricing_unit,
    )
    calc = calculate_usage_cost(
        input_tokens=estimated_input_tokens,
        output_tokens=estimated_output_tokens,
        cached_input_tokens=0,
        pricing=rates,
        input_includes_cached=(provider.strip().lower() != "anthropic"),
    )
    if calc.cost_amount is None:
        return Decimal("0").quantize(_COST_QUANTUM)
    return _to_decimal(calc.cost_amount)


async def get_budget_reserved_spend(
    db: AsyncSession,
    budget: Budget,
    *,
    now: datetime | None = None,
) -> Decimal:
    """Return exact Decimal sum of unexpired active and unresolved uncertain reservations."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    period_start = get_period_start_utc(budget.period, ref_now)
    raw_sum = await db.scalar(
        select(func.sum(BudgetReservation.reserved_amount)).where(
            BudgetReservation.budget_id == budget.id,
            BudgetReservation.period_start == period_start,
            or_(
                and_(
                    BudgetReservation.status == "active",
                    BudgetReservation.expires_at > ref_now,
                ),
                BudgetReservation.status == "uncertain",
            ),
        )
    )
    return _to_decimal(raw_sum)


async def _reserve_budgets_locked(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID | None,
    estimated_cost: Decimal,
    ref_now: datetime,
    ip_address: str | None,
    request_token: str,
    lease_seconds: int,
) -> BudgetReservationResult:
    scope_clause = (
        or_(Budget.gateway_key_id.is_(None), Budget.gateway_key_id == gateway_key_id)
        if gateway_key_id is not None
        else Budget.gateway_key_id.is_(None)
    )
    # Deterministic ORDER BY Budget.id ASC prevents cross-budget deadlocks under FOR UPDATE.
    stmt = (
        select(Budget)
        .where(
            Budget.user_id == user_id,
            Budget.is_active.is_(True),
            scope_clause,
        )
        .order_by(Budget.id.asc())
    )
    if _is_postgresql(db):
        stmt = stmt.with_for_update()

    budgets = list((await db.scalars(stmt)).all())
    if not budgets:
        if db.in_transaction():
            await db.rollback()
        return BudgetReservationResult(
            budgets_checked=0,
            warnings=[],
            reservation_ids=[],
            request_token=request_token,
            estimated_cost=estimated_cost,
        )

    expires_at = ref_now + timedelta(seconds=lease_seconds)
    warnings: list[BudgetWarning] = []
    created_reservations: list[BudgetReservation] = []

    for budget in budgets:
        period_start = get_period_start_utc(budget.period, ref_now)

        # Expire ONLY provably un-dispatched stale reservations; dispatched leases become uncertain.
        await db.execute(
            update(BudgetReservation)
            .where(
                BudgetReservation.budget_id == budget.id,
                BudgetReservation.period_start == period_start,
                BudgetReservation.status == "active",
                BudgetReservation.dispatched_at.is_(None),
                BudgetReservation.expires_at <= ref_now,
            )
            .values(
                status="expired",
                release_reason="lease_expired",
                updated_at=ref_now,
            )
        )
        await db.execute(
            update(BudgetReservation)
            .where(
                BudgetReservation.budget_id == budget.id,
                BudgetReservation.period_start == period_start,
                BudgetReservation.status == "active",
                BudgetReservation.dispatched_at.is_not(None),
                BudgetReservation.expires_at <= ref_now,
            )
            .values(
                status="uncertain",
                release_reason="dispatched_lease_expired",
                updated_at=ref_now,
            )
        )

        recorded_spend = await get_budget_spend(db, budget, now=ref_now)
        reserved_spend = await get_budget_reserved_spend(db, budget, now=ref_now)
        effective_spend = _to_decimal(recorded_spend + reserved_spend)
        projected_spend = _to_decimal(effective_spend + estimated_cost)
        limit_amt = _to_decimal(budget.limit_amount)

        if budget.hard_stop and (effective_spend >= limit_amt or projected_spend > limit_amt):
            budget_id = budget.id
            budget_name = budget.name
            budget_period = budget.period
            # Discard any tentative reservations added for earlier budgets in this loop.
            await db.rollback()
            await record_audit_event(
                db,
                event_type="budget.hard_stop_blocked",
                user_id=user_id,
                resource_type="budget",
                resource_id=str(budget_id),
                ip_address=ip_address,
                metadata={
                    "budget_name": budget_name,
                    "period": budget_period,
                    "current_spend": str(effective_spend),
                    "estimated_cost": str(estimated_cost),
                    "limit_amount": str(limit_amt),
                },
            )
            await db.commit()
            raise BudgetExceededError(
                budget_id=budget_id,
                budget_name=budget_name,
                period=budget_period,
                limit_amount=limit_amt,
                current_spend=effective_spend,
            )

        ratio = (
            (effective_spend / limit_amt).quantize(_RATIO_QUANTUM, rounding=ROUND_HALF_UP)
            if limit_amt > Decimal("0")
            else Decimal("0.0000")
        )
        exceeded_soft = effective_spend >= limit_amt or projected_spend > limit_amt
        if ratio >= budget.soft_alert_ratio or exceeded_soft:
            warnings.append(
                BudgetWarning(
                    budget_id=budget.id,
                    budget_name=budget.name,
                    period=budget.period,
                    limit_amount=limit_amt,
                    current_spend=effective_spend,
                    utilization_ratio=ratio,
                    exceeded_soft=exceeded_soft,
                )
            )
            await record_audit_event(
                db,
                event_type="budget.exceeded_soft" if exceeded_soft else "budget.soft_alert",
                user_id=user_id,
                resource_type="budget",
                resource_id=str(budget.id),
                ip_address=ip_address,
                metadata={
                    "budget_name": budget.name,
                    "period": budget.period,
                    "current_spend": str(effective_spend),
                    "estimated_cost": str(estimated_cost),
                    "limit_amount": str(limit_amt),
                    "utilization_ratio": str(ratio),
                },
            )

        reservation = BudgetReservation(
            budget_id=budget.id,
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            request_token=request_token,
            period=budget.period,
            period_start=period_start,
            reserved_amount=estimated_cost,
            status="active",
            expires_at=expires_at,
            created_at=ref_now,
            updated_at=ref_now,
        )
        db.add(reservation)
        created_reservations.append(reservation)

    await db.commit()
    return BudgetReservationResult(
        budgets_checked=len(budgets),
        warnings=warnings,
        reservation_ids=[res.id for res in created_reservations],
        request_token=request_token,
        estimated_cost=estimated_cost,
    )


async def reserve_budgets_preflight(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID | None,
    estimated_cost: Decimal,
    now: datetime | None = None,
    ip_address: str | None = None,
    request_token: str | None = None,
    lease_seconds: int | None = None,
) -> BudgetReservationResult:
    """Atomically check and reserve estimated spend across all applicable active budgets.

    PostgreSQL uses row-level SELECT ... FOR UPDATE on locked Budget rows ordered by id.
    The transaction commits before returning so locks are never held across provider calls.
    """
    if estimated_cost < Decimal("0"):
        raise ValueError("estimated_cost cannot be negative")
    quantized_cost = _to_decimal(estimated_cost)
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    token = request_token or uuid.uuid4().hex
    ttl = (
        lease_seconds
        if lease_seconds is not None
        else max(1, settings.BUDGET_RESERVATION_LEASE_SECONDS)
    )

    if _is_postgresql(db):
        return await _reserve_budgets_locked(
            db,
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            estimated_cost=quantized_cost,
            ref_now=ref_now,
            ip_address=ip_address,
            request_token=token,
            lease_seconds=ttl,
        )

    # SQLite does not support SELECT ... FOR UPDATE; serialize per user in-process for tests.
    async with _get_sqlite_user_lock(user_id):
        return await _reserve_budgets_locked(
            db,
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            estimated_cost=quantized_cost,
            ref_now=ref_now,
            ip_address=ip_address,
            request_token=token,
            lease_seconds=ttl,
        )


async def finalize_budget_reservations(
    db: AsyncSession,
    *,
    reservation_ids: Sequence[uuid.UUID],
    usage_log_id: uuid.UUID,
    actual_cost: Decimal | None,
    commit: bool = True,
    now: datetime | None = None,
) -> int:
    """Finalize active/uncertain reservations idempotently without overwriting terminal states."""
    if not reservation_ids:
        return 0
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    actual_val = _to_decimal(actual_cost) if actual_cost is not None else None
    result = await db.execute(
        update(BudgetReservation)
        .where(
            BudgetReservation.id.in_(list(reservation_ids)),
            BudgetReservation.status.in_(("active", "uncertain")),
        )
        .values(
            status="finalized",
            usage_log_id=usage_log_id,
            actual_amount=actual_val,
            finalized_at=ref_now,
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def release_budget_reservations(
    db: AsyncSession,
    *,
    reservation_ids: Sequence[uuid.UUID],
    reason: str,
    commit: bool = True,
    now: datetime | None = None,
) -> int:
    """Release active reservations idempotently without overwriting terminal states."""
    if not reservation_ids:
        return 0
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    result = await db.execute(
        update(BudgetReservation)
        .where(
            BudgetReservation.id.in_(list(reservation_ids)),
            BudgetReservation.status == "active",
        )
        .values(
            status="released",
            release_reason=reason[:64],
            released_at=ref_now,
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def mark_budget_reservations_dispatched(
    db: AsyncSession,
    *,
    reservation_ids: Sequence[uuid.UUID],
    commit: bool = True,
    now: datetime | None = None,
) -> int:
    """Persist dispatched_at on active reservations before upstream provider network I/O."""
    if not reservation_ids:
        return 0
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    result = await db.execute(
        update(BudgetReservation)
        .where(
            BudgetReservation.id.in_(list(reservation_ids)),
            BudgetReservation.status == "active",
            BudgetReservation.dispatched_at.is_(None),
        )
        .values(
            dispatched_at=ref_now,
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def mark_budget_reservations_uncertain(
    db: AsyncSession,
    *,
    reservation_ids: Sequence[uuid.UUID],
    reason: str,
    commit: bool = True,
    now: datetime | None = None,
) -> int:
    """Transition active reservations to uncertain so reserved capacity remains held."""
    if not reservation_ids:
        return 0
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    result = await db.execute(
        update(BudgetReservation)
        .where(
            BudgetReservation.id.in_(list(reservation_ids)),
            BudgetReservation.status == "active",
        )
        .values(
            status="uncertain",
            release_reason=reason[:64],
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def reconcile_stale_budget_reservations(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> tuple[int, int]:
    """Expire un-dispatched stale reservations and mark dispatched stale leases uncertain.

    Returns (expired_pre_dispatch_count, marked_uncertain_post_dispatch_count).
    Never automatically expires or releases reservations that have dispatched_at IS NOT NULL.
    """
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    expired_res = await db.execute(
        update(BudgetReservation)
        .where(
            BudgetReservation.status == "active",
            BudgetReservation.dispatched_at.is_(None),
            BudgetReservation.expires_at <= ref_now,
        )
        .values(
            status="expired",
            release_reason="lease_expired",
            updated_at=ref_now,
        )
    )
    uncertain_res = await db.execute(
        update(BudgetReservation)
        .where(
            BudgetReservation.status == "active",
            BudgetReservation.dispatched_at.is_not(None),
            BudgetReservation.expires_at <= ref_now,
        )
        .values(
            status="uncertain",
            release_reason="dispatched_lease_expired",
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return (
        int(expired_res.rowcount or 0),  # type: ignore[attr-defined]
        int(uncertain_res.rowcount or 0),  # type: ignore[attr-defined]
    )


async def expire_stale_budget_reservations(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> int:
    """Expire un-dispatched stale reservations (and preserve dispatched ones as uncertain)."""
    expired_count, _ = await reconcile_stale_budget_reservations(db, now=now, commit=commit)
    return expired_count

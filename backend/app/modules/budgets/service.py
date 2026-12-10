"""Budget CRUD, UTC period spend calculation, and pre-flight enforcement."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Budget, GatewayKey, UsageLog
from app.modules.audit.service import record_audit_event
from app.modules.budgets.schemas import (
    BudgetCreateRequest,
    BudgetResponse,
    BudgetStatus,
    BudgetUpdateRequest,
)

_COST_QUANTUM = Decimal("0.00000001")
_RATIO_QUANTUM = Decimal("0.0001")


class BudgetNotFoundError(ValueError):
    """Raised when a budget does not exist or is not owned by the user."""


class BudgetOwnershipError(ValueError):
    """Raised when a referenced gateway key does not belong to the user."""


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

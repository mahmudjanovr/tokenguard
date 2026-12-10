"""Usage recording (idempotent, ownership-checked, snapshotted) and analytics service."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import GatewayKey, ProviderCredential, UsageLog
from app.modules.pricing.calculator import PricingRates, calculate_usage_cost
from app.modules.pricing.service import build_pricing_snapshot, get_applicable_pricing
from app.modules.usage.schemas import (
    CurrencyCostTotal,
    UsageByModelItem,
    UsageByProviderItem,
    UsageRecordInput,
    UsageSummaryResponse,
    UsageTimelinePoint,
)


class UsageOwnershipError(ValueError):
    """Raised when a usage record references an invalid, inactive, or unowned resource."""


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def _validate_usage_references(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    provider_credential_id: uuid.UUID | None,
    gateway_key_id: uuid.UUID | None,
) -> None:
    if provider_credential_id is not None:
        cred = await db.scalar(
            select(ProviderCredential).where(
                ProviderCredential.id == provider_credential_id,
                ProviderCredential.user_id == user_id,
            )
        )
        if cred is None:
            raise UsageOwnershipError("Provider credential not found for user")
        if not cred.is_active:
            raise UsageOwnershipError("Provider credential is inactive")

    if gateway_key_id is not None:
        gw_key = await db.scalar(
            select(GatewayKey).where(
                GatewayKey.id == gateway_key_id,
                GatewayKey.user_id == user_id,
            )
        )
        if gw_key is None:
            raise UsageOwnershipError("Gateway key not found for user")
        if not gw_key.is_active or gw_key.revoked_at is not None:
            raise UsageOwnershipError("Gateway key is inactive or revoked")


async def record_usage(
    db: AsyncSession,
    payload: UsageRecordInput,
    *,
    commit: bool = True,
) -> UsageLog:
    """Record a token usage event idempotently with ownership checks and pricing snapshot."""
    if payload.idempotency_key is not None:
        existing = await db.scalar(
            select(UsageLog).where(
                UsageLog.user_id == payload.user_id,
                UsageLog.idempotency_key == payload.idempotency_key,
            )
        )
        if existing is not None:
            return existing

    await _validate_usage_references(
        db,
        user_id=payload.user_id,
        provider_credential_id=payload.provider_credential_id,
        gateway_key_id=payload.gateway_key_id,
    )

    event_time = _ensure_utc(payload.created_at) if payload.created_at else datetime.now(UTC)
    provider = payload.provider.strip().lower()
    model_name = payload.model_name.strip()

    pricing = await get_applicable_pricing(
        db,
        provider=provider,
        model_name=model_name,
        at_time=event_time,
    )
    rates = (
        PricingRates(
            input_cost_per_million=pricing.input_cost_per_million,
            output_cost_per_million=pricing.output_cost_per_million,
            cached_input_cost_per_million=pricing.cached_input_cost_per_million,
            currency=pricing.currency,
            pricing_unit=pricing.pricing_unit,
        )
        if pricing is not None
        else None
    )
    calc = calculate_usage_cost(
        input_tokens=payload.input_tokens,
        output_tokens=payload.output_tokens,
        cached_input_tokens=payload.cached_input_tokens,
        pricing=rates,
        input_includes_cached=payload.input_includes_cached,
    )

    entry = UsageLog(
        user_id=payload.user_id,
        gateway_key_id=payload.gateway_key_id,
        provider_credential_id=payload.provider_credential_id,
        provider=provider,
        model_name=model_name,
        request_id=payload.request_id,
        idempotency_key=payload.idempotency_key,
        input_tokens=payload.input_tokens,
        output_tokens=payload.output_tokens,
        cached_input_tokens=payload.cached_input_tokens,
        total_tokens=payload.total_tokens,
        usage_source=payload.usage_source,
        request_status=payload.request_status,
        pricing_id=pricing.id if pricing is not None else None,
        pricing_snapshot=build_pricing_snapshot(pricing) if pricing is not None else None,
        cost_amount=calc.cost_amount,
        cost_status=calc.cost_status,
        currency=calc.currency,
        status_code=payload.status_code,
        latency_ms=payload.latency_ms,
        created_at=event_time,
    )
    db.add(entry)
    try:
        if commit:
            await db.commit()
        else:
            await db.flush()
    except IntegrityError:
        await db.rollback()
        if payload.idempotency_key is not None:
            existing = await db.scalar(
                select(UsageLog).where(
                    UsageLog.user_id == payload.user_id,
                    UsageLog.idempotency_key == payload.idempotency_key,
                )
            )
            if existing is not None:
                return existing
        raise
    if commit:
        await db.refresh(entry)
    return entry


def _usage_filter_clauses(
    *,
    user_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    provider: str | None = None,
    model_name: str | None = None,
) -> list[ColumnElement[bool]]:
    clauses: list[ColumnElement[bool]] = [UsageLog.user_id == user_id]
    if start_date is not None:
        clauses.append(UsageLog.created_at >= _ensure_utc(start_date))
    if end_date is not None:
        clauses.append(UsageLog.created_at <= _ensure_utc(end_date))
    if provider is not None:
        clauses.append(UsageLog.provider == provider.strip().lower())
    if model_name is not None:
        clauses.append(UsageLog.model_name == model_name.strip())
    return clauses


async def list_usage_logs(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    provider: str | None = None,
    model_name: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[UsageLog], int]:
    """Return deterministically paginated user-owned usage logs and total count."""
    clauses = _usage_filter_clauses(
        user_id=user_id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
        model_name=model_name,
    )
    total = int((await db.scalar(select(func.count(UsageLog.id)).where(*clauses))) or 0)

    items_stmt = (
        select(UsageLog)
        .where(*clauses)
        .order_by(UsageLog.created_at.desc(), UsageLog.id.desc())
        .limit(limit)
        .offset(offset)
    )
    items = list((await db.scalars(items_stmt)).all())
    return items, total


def _to_decimal(val: object) -> Decimal:
    if val is None:
        return Decimal("0")
    return val if isinstance(val, Decimal) else Decimal(str(val))


async def get_usage_summary(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    provider: str | None = None,
    model_name: str | None = None,
) -> UsageSummaryResponse:
    """Compute aggregated token and currency-separated cost summary for a user."""
    clauses = _usage_filter_clauses(
        user_id=user_id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
        model_name=model_name,
    )
    stmt = select(
        func.count(UsageLog.id).label("total_requests"),
        func.sum(case((UsageLog.cost_status == "complete", 1), else_=0)).label("complete_cnt"),
        func.sum(case((UsageLog.cost_status != "complete", 1), else_=0)).label(
            "incomplete_cnt"
        ),
        func.sum(case((UsageLog.usage_source == "missing", 1), else_=0)).label(
            "missing_usage_cnt"
        ),
        func.coalesce(func.sum(UsageLog.input_tokens), 0).label("input_sum"),
        func.coalesce(func.sum(UsageLog.output_tokens), 0).label("output_sum"),
        func.coalesce(func.sum(UsageLog.cached_input_tokens), 0).label("cached_sum"),
        func.coalesce(func.sum(UsageLog.total_tokens), 0).label("total_sum"),
    ).where(*clauses)
    row = (await db.execute(stmt)).one()

    currency_stmt = (
        select(
            UsageLog.currency.label("currency"),
            func.count(UsageLog.id).label("complete_cnt"),
            func.sum(UsageLog.cost_amount).label("cost_sum"),
        )
        .where(
            *clauses,
            UsageLog.cost_status == "complete",
            UsageLog.currency.is_not(None),
        )
        .group_by(UsageLog.currency)
        .order_by(UsageLog.currency)
    )
    currency_rows = (await db.execute(currency_stmt)).all()
    costs_by_currency = [
        CurrencyCostTotal(
            currency=str(c.currency),
            known_cost_total=_to_decimal(c.cost_sum),
            complete_cost_requests=int(c.complete_cnt or 0),
        )
        for c in currency_rows
    ]

    single_currency: str | None = None
    single_total: Decimal | None = Decimal("0")
    if len(costs_by_currency) == 1:
        single_currency = costs_by_currency[0].currency
        single_total = costs_by_currency[0].known_cost_total
    elif len(costs_by_currency) > 1:
        single_currency = None
        single_total = None

    incomplete_cnt = int(row.incomplete_cnt or 0)
    return UsageSummaryResponse(
        total_requests=int(row.total_requests or 0),
        complete_cost_requests=int(row.complete_cnt or 0),
        incomplete_cost_requests=incomplete_cnt,
        has_incomplete_costs=incomplete_cnt > 0,
        missing_usage_requests=int(row.missing_usage_cnt or 0),
        known_input_tokens=int(row.input_sum or 0),
        known_output_tokens=int(row.output_sum or 0),
        known_cached_input_tokens=int(row.cached_sum or 0),
        known_total_tokens=int(row.total_sum or 0),
        known_cost_total=single_total,
        currency=single_currency,
        costs_by_currency=costs_by_currency,
    )


async def get_usage_by_provider(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> list[UsageByProviderItem]:
    """Aggregate usage and costs grouped by provider and currency."""
    clauses = _usage_filter_clauses(
        user_id=user_id,
        start_date=start_date,
        end_date=end_date,
    )
    stmt = (
        select(
            UsageLog.provider.label("provider"),
            UsageLog.currency.label("currency"),
            func.count(UsageLog.id).label("total_requests"),
            func.sum(case((UsageLog.cost_status == "complete", 1), else_=0)).label(
                "complete_cnt"
            ),
            func.sum(case((UsageLog.cost_status != "complete", 1), else_=0)).label(
                "incomplete_cnt"
            ),
            func.coalesce(func.sum(UsageLog.input_tokens), 0).label("input_sum"),
            func.coalesce(func.sum(UsageLog.output_tokens), 0).label("output_sum"),
            func.coalesce(func.sum(UsageLog.cached_input_tokens), 0).label("cached_sum"),
            func.coalesce(func.sum(UsageLog.total_tokens), 0).label("total_sum"),
            func.sum(
                case((UsageLog.cost_status == "complete", UsageLog.cost_amount), else_=None)
            ).label("cost_sum"),
        )
        .where(*clauses)
        .group_by(UsageLog.provider, UsageLog.currency)
        .order_by(UsageLog.provider, UsageLog.currency)
    )
    rows = (await db.execute(stmt)).all()
    return [
        UsageByProviderItem(
            provider=r.provider,
            currency=r.currency,
            total_requests=int(r.total_requests or 0),
            complete_cost_requests=int(r.complete_cnt or 0),
            incomplete_cost_requests=int(r.incomplete_cnt or 0),
            has_incomplete_costs=int(r.incomplete_cnt or 0) > 0,
            known_input_tokens=int(r.input_sum or 0),
            known_output_tokens=int(r.output_sum or 0),
            known_cached_input_tokens=int(r.cached_sum or 0),
            known_total_tokens=int(r.total_sum or 0),
            known_cost_total=_to_decimal(r.cost_sum),
        )
        for r in rows
    ]


async def get_usage_by_model(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    provider: str | None = None,
) -> list[UsageByModelItem]:
    """Aggregate usage and costs grouped by provider, model, and currency."""
    clauses = _usage_filter_clauses(
        user_id=user_id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
    )
    stmt = (
        select(
            UsageLog.provider.label("provider"),
            UsageLog.model_name.label("model_name"),
            UsageLog.currency.label("currency"),
            func.count(UsageLog.id).label("total_requests"),
            func.sum(case((UsageLog.cost_status == "complete", 1), else_=0)).label(
                "complete_cnt"
            ),
            func.sum(case((UsageLog.cost_status != "complete", 1), else_=0)).label(
                "incomplete_cnt"
            ),
            func.coalesce(func.sum(UsageLog.input_tokens), 0).label("input_sum"),
            func.coalesce(func.sum(UsageLog.output_tokens), 0).label("output_sum"),
            func.coalesce(func.sum(UsageLog.cached_input_tokens), 0).label("cached_sum"),
            func.coalesce(func.sum(UsageLog.total_tokens), 0).label("total_sum"),
            func.sum(
                case((UsageLog.cost_status == "complete", UsageLog.cost_amount), else_=None)
            ).label("cost_sum"),
        )
        .where(*clauses)
        .group_by(UsageLog.provider, UsageLog.model_name, UsageLog.currency)
        .order_by(UsageLog.provider, UsageLog.model_name, UsageLog.currency)
    )
    rows = (await db.execute(stmt)).all()
    return [
        UsageByModelItem(
            provider=r.provider,
            model_name=r.model_name,
            currency=r.currency,
            total_requests=int(r.total_requests or 0),
            complete_cost_requests=int(r.complete_cnt or 0),
            incomplete_cost_requests=int(r.incomplete_cnt or 0),
            has_incomplete_costs=int(r.incomplete_cnt or 0) > 0,
            known_input_tokens=int(r.input_sum or 0),
            known_output_tokens=int(r.output_sum or 0),
            known_cached_input_tokens=int(r.cached_sum or 0),
            known_total_tokens=int(r.total_sum or 0),
            known_cost_total=_to_decimal(r.cost_sum),
        )
        for r in rows
    ]


async def get_usage_timeline(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    provider: str | None = None,
    model_name: str | None = None,
) -> list[UsageTimelinePoint]:
    """Aggregate usage and costs grouped by explicit UTC date and currency."""
    dialect_name = db.get_bind().dialect.name
    bucket = (
        func.date(func.timezone("UTC", UsageLog.created_at))
        if dialect_name == "postgresql"
        else func.date(UsageLog.created_at)
    )
    clauses = _usage_filter_clauses(
        user_id=user_id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
        model_name=model_name,
    )
    stmt = (
        select(
            bucket.label("day"),
            UsageLog.currency.label("currency"),
            func.count(UsageLog.id).label("total_requests"),
            func.sum(case((UsageLog.cost_status == "complete", 1), else_=0)).label(
                "complete_cnt"
            ),
            func.sum(case((UsageLog.cost_status != "complete", 1), else_=0)).label(
                "incomplete_cnt"
            ),
            func.coalesce(func.sum(UsageLog.input_tokens), 0).label("input_sum"),
            func.coalesce(func.sum(UsageLog.output_tokens), 0).label("output_sum"),
            func.coalesce(func.sum(UsageLog.total_tokens), 0).label("total_sum"),
            func.sum(
                case((UsageLog.cost_status == "complete", UsageLog.cost_amount), else_=None)
            ).label("cost_sum"),
        )
        .where(*clauses)
        .group_by(bucket, UsageLog.currency)
        .order_by(bucket.asc(), UsageLog.currency)
    )
    rows = (await db.execute(stmt)).all()
    return [
        UsageTimelinePoint(
            date=str(r.day),
            currency=r.currency,
            total_requests=int(r.total_requests or 0),
            complete_cost_requests=int(r.complete_cnt or 0),
            incomplete_cost_requests=int(r.incomplete_cnt or 0),
            has_incomplete_costs=int(r.incomplete_cnt or 0) > 0,
            known_input_tokens=int(r.input_sum or 0),
            known_output_tokens=int(r.output_sum or 0),
            known_total_tokens=int(r.total_sum or 0),
            known_cost_total=_to_decimal(r.cost_sum),
        )
        for r in rows
    ]

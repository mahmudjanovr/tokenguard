"""Explicit reconciliation for interrupted gateway requests and uncertain budget reservations."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BudgetReservation, GatewayIdempotencyRecord, UsageLog
from app.modules.audit.service import record_audit_event
from app.modules.budgets.service import (
    _get_sqlite_user_lock,
    _is_postgresql,
    reconcile_stale_budget_reservations,
)
from app.modules.gateway.idempotency import (
    build_usage_log_idempotency_token,
    cleanup_expired_idempotency_records,
)

_COST_QUANTUM = Decimal("0.00000001")
_MAX_COST_EXCLUSIVE = Decimal("10000000000")
_MAX_FRACTIONAL_DIGITS = 8


class ReconciliationNotFoundError(ValueError):
    """Raised when no budget reservations exist for the requested token."""


class InvalidReconciliationStateError(ValueError):
    """Raised when a reservation is not in a valid state for operator reconciliation."""


class InvalidReconciliationInputError(ValueError):
    """Raised when operator reconciliation arguments (cost, currency, outcome) are invalid."""


@dataclass(frozen=True)
class GatewayReconciliationReport:
    """Summary of a single idempotent gateway state reconciliation sweep."""

    idempotency_marked_uncertain: int
    idempotency_deleted_abandoned_pre_dispatch: int
    idempotency_deleted_expired: int
    budget_reservations_expired: int
    budget_reservations_marked_uncertain: int = 0


@dataclass(frozen=True)
class UncertainRequestSummary:
    """Safe, read-only summary of an unresolved uncertain gateway request for operators."""

    request_token: str
    user_id: uuid.UUID
    gateway_key_id: uuid.UUID | None
    reservation_count: int
    budget_ids: list[uuid.UUID]
    reserved_amount: Decimal
    dispatched_at: datetime | None
    age_seconds: int


@dataclass(frozen=True)
class OperatorReconciliationResult:
    """Result of an explicit operator decision on an uncertain gateway request."""

    request_token: str
    outcome: Literal["finalized", "released"]
    updated_reservations: int
    already_reconciled: bool
    usage_log_id: uuid.UUID | None
    actual_cost: Decimal | None
    currency: str | None
    idempotency_updated: bool
    dry_run: bool = False


def _ensure_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _try_parse_uuid(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError):
        return None


async def reconcile_interrupted_gateway_state(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> GatewayReconciliationReport:
    """Reconcile abandoned idempotency leases and stale budget reservations safely.

    Safe to execute concurrently across multiple workers: all transitions are guarded by
    conditional status predicates so already-finalized or already-reconciled rows are untouched.
    Never automatically expires or releases reservations that were already dispatched, and never
    automatically redispatches an uncertain billable upstream request.
    """
    ref_now = _ensure_utc(now)

    idem_counts = await cleanup_expired_idempotency_records(db, now=ref_now)
    expired_reservations, uncertain_reservations = await reconcile_stale_budget_reservations(
        db,
        now=ref_now,
        commit=True,
    )

    return GatewayReconciliationReport(
        idempotency_marked_uncertain=idem_counts["marked_uncertain"],
        idempotency_deleted_abandoned_pre_dispatch=idem_counts["deleted_abandoned_pre_dispatch"],
        idempotency_deleted_expired=idem_counts["deleted_expired"],
        budget_reservations_expired=expired_reservations,
        budget_reservations_marked_uncertain=uncertain_reservations,
    )


def _resolve_reconciled_event_time(reservations: list[BudgetReservation]) -> datetime:
    """Resolve and validate the original UTC dispatch timestamp across a request's reservations."""
    dispatched_times = [
        _ensure_utc(res.dispatched_at) for res in reservations if res.dispatched_at is not None
    ]
    if dispatched_times:
        if len(dispatched_times) != len(reservations):
            raise InvalidReconciliationStateError(
                "Inconsistent dispatch state across reservations for request_token"
            )
        earliest = min(dispatched_times)
        latest = max(dispatched_times)
        if latest - earliest > timedelta(seconds=1):
            raise InvalidReconciliationStateError(
                "Inconsistent dispatched_at timestamps across reservations for request_token"
            )
        return earliest

    return min(_ensure_utc(res.created_at) for res in reservations)


async def list_uncertain_requests(
    db: AsyncSession,
    *,
    limit: int = 50,
    offset: int = 0,
    now: datetime | None = None,
) -> list[UncertainRequestSummary]:
    """List unresolved uncertain requests deterministically without modifying any records."""
    if limit < 1 or limit > 500:
        raise InvalidReconciliationInputError("limit must be between 1 and 500")
    if offset < 0:
        raise InvalidReconciliationInputError("offset cannot be negative")

    ref_now = _ensure_utc(now)
    rows = list(
        (
            await db.scalars(
                select(BudgetReservation)
                .where(BudgetReservation.status == "uncertain")
                .order_by(
                    BudgetReservation.created_at.asc(),
                    BudgetReservation.request_token.asc(),
                    BudgetReservation.id.asc(),
                )
            )
        ).all()
    )

    grouped: dict[str, list[BudgetReservation]] = {}
    for row in rows:
        grouped.setdefault(row.request_token, []).append(row)

    summaries: list[UncertainRequestSummary] = []
    for token, group in grouped.items():
        first = group[0]
        dispatched_candidates = [
            _ensure_utc(r.dispatched_at) for r in group if r.dispatched_at is not None
        ]
        dispatched_at = min(dispatched_candidates) if dispatched_candidates else None
        origin_time = dispatched_at or min(_ensure_utc(r.created_at) for r in group)
        age_seconds = max(0, int((ref_now - origin_time).total_seconds()))
        summaries.append(
            UncertainRequestSummary(
                request_token=token,
                user_id=first.user_id,
                gateway_key_id=first.gateway_key_id,
                reservation_count=len(group),
                budget_ids=sorted({r.budget_id for r in group}, key=str),
                reserved_amount=first.reserved_amount,
                dispatched_at=dispatched_at,
                age_seconds=age_seconds,
            )
        )

    summaries.sort(
        key=lambda item: (
            item.dispatched_at or datetime.min.replace(tzinfo=UTC),
            item.request_token,
        )
    )
    return summaries[offset : offset + limit]


async def _reconcile_uncertain_locked(
    db: AsyncSession,
    *,
    request_token: str,
    outcome: Literal["finalized", "released"],
    operator: str,
    quantized_cost: Decimal | None,
    normalized_currency: str | None,
    provider: str | None,
    model_name: str | None,
    reason: str,
    ref_now: datetime,
    dry_run: bool = False,
) -> OperatorReconciliationResult:
    res_stmt = (
        select(BudgetReservation)
        .where(BudgetReservation.request_token == request_token)
        .order_by(BudgetReservation.id.asc())
    )
    if _is_postgresql(db) and not dry_run:
        res_stmt = res_stmt.with_for_update()

    reservations = list((await db.scalars(res_stmt)).all())
    if not reservations:
        await db.rollback()
        raise ReconciliationNotFoundError(
            f"No budget reservations found for request_token={request_token}"
        )

    statuses = {res.status for res in reservations}
    if statuses == {outcome}:
        existing_usage_id = next(
            (res.usage_log_id for res in reservations if res.usage_log_id is not None),
            None,
        )
        existing_actual = next(
            (res.actual_amount for res in reservations if res.actual_amount is not None),
            None,
        )
        await db.rollback()
        return OperatorReconciliationResult(
            request_token=request_token,
            outcome=outcome,
            updated_reservations=0,
            already_reconciled=True,
            usage_log_id=existing_usage_id,
            actual_cost=existing_actual,
            currency=normalized_currency if outcome == "finalized" else None,
            idempotency_updated=False,
            dry_run=dry_run,
        )

    if statuses != {"uncertain"}:
        await db.rollback()
        raise InvalidReconciliationStateError(
            f"Cannot reconcile request_token={request_token} to '{outcome}': "
            f"current reservation statuses={sorted(statuses)} (expected ['uncertain'])"
        )

    try:
        reconciled_event_time = _resolve_reconciled_event_time(reservations)
    except InvalidReconciliationStateError:
        await db.rollback()
        raise

    # Lock linked idempotency record if request_token corresponds to its UUID.
    idem_uuid = _try_parse_uuid(request_token)
    idem_record: GatewayIdempotencyRecord | None = None
    if idem_uuid is not None:
        idem_stmt = select(GatewayIdempotencyRecord).where(GatewayIdempotencyRecord.id == idem_uuid)
        if _is_postgresql(db) and not dry_run:
            idem_stmt = idem_stmt.with_for_update()
        idem_record = await db.scalar(idem_stmt)

    if dry_run:
        would_update_idem = idem_record is not None and idem_record.status == "uncertain"
        planned_count = len(reservations)
        await db.rollback()
        return OperatorReconciliationResult(
            request_token=request_token,
            outcome=outcome,
            updated_reservations=planned_count,
            already_reconciled=False,
            usage_log_id=None,
            actual_cost=quantized_cost if outcome == "finalized" else None,
            currency=normalized_currency if outcome == "finalized" else None,
            idempotency_updated=would_update_idem,
            dry_run=True,
        )

    reservation_ids = [res.id for res in reservations]
    first_res = reservations[0]
    safe_reason = reason.strip()[:64] or "operator_reconciled"

    usage_log_id: uuid.UUID | None = None
    if outcome == "finalized":
        assert quantized_cost is not None and normalized_currency is not None
        usage_idem_key = (
            build_usage_log_idempotency_token(idem_record.id)
            if idem_record is not None
            else f"gw-req:{request_token}"
        )
        existing_log = await db.scalar(
            select(UsageLog).where(
                UsageLog.user_id == first_res.user_id,
                UsageLog.idempotency_key == usage_idem_key,
            )
        )
        if existing_log is not None:
            if existing_log.cost_status != "complete":
                existing_log.request_status = "reconciled"
                existing_log.usage_source = "reconciled"
                existing_log.cost_amount = quantized_cost
                existing_log.cost_status = "complete"
                existing_log.currency = normalized_currency
                existing_log.status_code = 200
            usage_log_id = existing_log.id
        else:
            reconciled_log = UsageLog(
                user_id=first_res.user_id,
                gateway_key_id=first_res.gateway_key_id,
                provider=(provider.strip().lower() if provider else "unknown"),
                model_name=(model_name.strip() if model_name else "reconciled"),
                idempotency_key=usage_idem_key,
                usage_source="reconciled",
                request_status="reconciled",
                cost_amount=quantized_cost,
                cost_status="complete",
                currency=normalized_currency,
                status_code=200,
                created_at=reconciled_event_time,
            )
            db.add(reconciled_log)
            await db.flush()
            usage_log_id = reconciled_log.id

        upd_res = await db.execute(
            update(BudgetReservation)
            .where(
                BudgetReservation.id.in_(reservation_ids),
                BudgetReservation.status == "uncertain",
            )
            .values(
                status="finalized",
                usage_log_id=usage_log_id,
                actual_amount=quantized_cost,
                finalized_at=ref_now,
                reconciled_at=ref_now,
                release_reason=safe_reason,
                updated_at=ref_now,
            )
        )
        updated_reservations = int(upd_res.rowcount or 0)  # type: ignore[attr-defined]
        idem_updated = False
        if idem_record is not None:
            idem_upd = await db.execute(
                update(GatewayIdempotencyRecord)
                .where(
                    GatewayIdempotencyRecord.id == idem_record.id,
                    GatewayIdempotencyRecord.status == "uncertain",
                )
                .values(
                    status="reconciled",
                    usage_log_id=usage_log_id,
                    response_status_code=200,
                    error_detail=f"Reconciled as confirmed provider charge ({safe_reason})",
                    updated_at=ref_now,
                )
            )
            idem_updated = int(idem_upd.rowcount or 0) > 0  # type: ignore[attr-defined]
    else:
        upd_res = await db.execute(
            update(BudgetReservation)
            .where(
                BudgetReservation.id.in_(reservation_ids),
                BudgetReservation.status == "uncertain",
            )
            .values(
                status="released",
                released_at=ref_now,
                reconciled_at=ref_now,
                release_reason=safe_reason,
                updated_at=ref_now,
            )
        )
        updated_reservations = int(upd_res.rowcount or 0)  # type: ignore[attr-defined]
        idem_updated = False
        if idem_record is not None:
            idem_upd = await db.execute(
                update(GatewayIdempotencyRecord)
                .where(
                    GatewayIdempotencyRecord.id == idem_record.id,
                    GatewayIdempotencyRecord.status == "uncertain",
                )
                .values(
                    status="reconciled",
                    response_status_code=502,
                    error_detail=f"Reconciled as no provider charge ({safe_reason})",
                    updated_at=ref_now,
                )
            )
            idem_updated = int(idem_upd.rowcount or 0) > 0  # type: ignore[attr-defined]

    if updated_reservations > 0:
        audit_metadata: dict[str, object] = {
            "request_token": request_token,
            "reservation_ids": [str(rid) for rid in reservation_ids],
            "outcome": outcome,
            "reconciled_at": ref_now.isoformat(),
            "operator": operator,
            "reason": safe_reason,
        }
        if outcome == "finalized":
            audit_metadata["actual_cost"] = str(quantized_cost)
            audit_metadata["currency"] = normalized_currency
            audit_metadata["usage_log_id"] = str(usage_log_id) if usage_log_id else None
        await record_audit_event(
            db,
            event_type="budget.reservation_reconciled",
            user_id=first_res.user_id,
            resource_type="budget_reservation",
            resource_id=request_token[:64],
            metadata=audit_metadata,
        )

    await db.commit()
    return OperatorReconciliationResult(
        request_token=request_token,
        outcome=outcome,
        updated_reservations=updated_reservations,
        already_reconciled=False,
        usage_log_id=usage_log_id,
        actual_cost=quantized_cost if outcome == "finalized" else None,
        currency=normalized_currency if outcome == "finalized" else None,
        idempotency_updated=idem_updated,
    )


def validate_reconciliation_cost(actual_cost: Decimal) -> Decimal:
    """Validate an operator-supplied Decimal cost against Numeric(18, 8) accounting bounds.

    Rejects non-Decimal values, NaN, +/-Infinity, negative amounts, values >= 10^10,
    and values with more than 8 fractional decimal digits.
    """
    if not isinstance(actual_cost, Decimal):
        raise InvalidReconciliationInputError("actual_cost must be a Decimal value")
    if not actual_cost.is_finite():
        raise InvalidReconciliationInputError(
            "actual_cost must be a finite decimal number (NaN and Infinity are not allowed)"
        )
    if actual_cost < Decimal("0"):
        raise InvalidReconciliationInputError("actual_cost cannot be negative")
    if actual_cost >= _MAX_COST_EXCLUSIVE:
        raise InvalidReconciliationInputError(
            "actual_cost exceeds maximum representable Numeric(18, 8) limit (< 10000000000)"
        )
    normalized = actual_cost.normalize()
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -_MAX_FRACTIONAL_DIGITS:
        raise InvalidReconciliationInputError(
            f"actual_cost supports at most {_MAX_FRACTIONAL_DIGITS} decimal places"
        )
    return actual_cost.quantize(_COST_QUANTUM, rounding=ROUND_HALF_UP)


async def reconcile_uncertain_request(
    db: AsyncSession,
    *,
    request_token: str,
    outcome: Literal["finalized", "released"],
    operator: str,
    actual_cost: Decimal | None = None,
    currency: str = "USD",
    provider: str | None = None,
    model_name: str | None = None,
    reason: str = "operator_reconciled",
    now: datetime | None = None,
    dry_run: bool = False,
) -> OperatorReconciliationResult:
    """Apply an explicit operator reconciliation decision to an uncertain gateway request.

    - Requires an explicit operator attribution identifier (never fabricated).
    - outcome='finalized': confirms provider charge, records exact Decimal UsageLog once,
      emits an atomic AuditLog entry, and transitions reservations uncertain -> finalized.
    - outcome='released': confirms no provider charge, emits an atomic AuditLog entry,
      and transitions reservations uncertain -> released.
    - dry_run=True: strictly read-only preview; never mutates or commits database state.
    - Idempotent when repeated with the same outcome; rejects invalid/conflicting transitions.
    """
    token = request_token.strip()
    if not token:
        raise InvalidReconciliationInputError("request_token is required")
    normalized_operator = operator.strip()
    if not normalized_operator or len(normalized_operator) > 120:
        raise InvalidReconciliationInputError(
            "operator attribution identifier is required (1-120 characters)"
        )
    if outcome not in ("finalized", "released"):
        raise InvalidReconciliationInputError("outcome must be 'finalized' or 'released'")

    quantized_cost: Decimal | None = None
    normalized_currency: str | None = None
    if outcome == "finalized":
        if actual_cost is None:
            raise InvalidReconciliationInputError(
                "actual_cost is required when confirming a provider charge (outcome='finalized')"
            )
        quantized_cost = validate_reconciliation_cost(actual_cost)
        normalized_currency = currency.strip().upper()
        if normalized_currency != "USD":
            raise InvalidReconciliationInputError(
                "Only USD currency is supported for budget reconciliation in this pilot release"
            )
    elif actual_cost is not None:
        raise InvalidReconciliationInputError(
            "actual_cost must not be provided when confirming no provider charge "
            "(outcome='released')"
        )

    ref_now = _ensure_utc(now)

    if _is_postgresql(db) or dry_run:
        return await _reconcile_uncertain_locked(
            db,
            request_token=token,
            outcome=outcome,
            operator=normalized_operator,
            quantized_cost=quantized_cost,
            normalized_currency=normalized_currency,
            provider=provider,
            model_name=model_name,
            reason=reason,
            ref_now=ref_now,
            dry_run=dry_run,
        )

    # On SQLite, look up user_id first so reconciliation shares the same per-user lock as
    # reserve_budgets_preflight during concurrent tests.
    owner_id = await db.scalar(
        select(BudgetReservation.user_id)
        .where(BudgetReservation.request_token == token)
        .limit(1)
    )
    if owner_id is None:
        await db.rollback()
        raise ReconciliationNotFoundError(f"No budget reservations found for request_token={token}")

    async with _get_sqlite_user_lock(owner_id):
        return await _reconcile_uncertain_locked(
            db,
            request_token=token,
            outcome=outcome,
            operator=normalized_operator,
            quantized_cost=quantized_cost,
            normalized_currency=normalized_currency,
            provider=provider,
            model_name=model_name,
            reason=reason,
            ref_now=ref_now,
            dry_run=False,
        )

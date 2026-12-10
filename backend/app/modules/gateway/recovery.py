"""Explicit reconciliation for interrupted gateway requests and abandoned budget reservations."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.budgets.service import reconcile_stale_budget_reservations
from app.modules.gateway.idempotency import cleanup_expired_idempotency_records


@dataclass(frozen=True)
class GatewayReconciliationReport:
    """Summary of a single idempotent gateway state reconciliation sweep."""

    idempotency_marked_uncertain: int
    idempotency_deleted_abandoned_pre_dispatch: int
    idempotency_deleted_expired: int
    budget_reservations_expired: int
    budget_reservations_marked_uncertain: int = 0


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
    ref_now = (
        now.replace(tzinfo=UTC)
        if now is not None and now.tzinfo is None
        else (now.astimezone(UTC) if now is not None else datetime.now(UTC))
    )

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

"""Persistent, gateway-key-scoped idempotency ledger for Central AI Gateway requests."""

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import GatewayIdempotencyRecord
from app.modules.gateway.schemas import GatewayChatRequest, GatewayChatResponse

_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_MAX_CLAIM_ATTEMPTS = 3
_RESOLVED_TERMINAL_STATUSES = ("completed", "failed", "reconciled")


class InvalidIdempotencyKeyError(ValueError):
    """Raised when an Idempotency-Key header violates length or character rules."""


class IdempotencyConflictError(Exception):
    """Raised on payload mismatch, concurrent in-progress execution, or uncertain outcome."""

    def __init__(
        self,
        *,
        reason: Literal["payload_mismatch", "in_progress", "uncertain"],
        idempotency_status: str,
        detail: str,
    ) -> None:
        super().__init__(detail)
        self.reason = reason
        self.idempotency_status = idempotency_status
        self.detail = detail


class IdempotencyReplayError(Exception):
    """Raised when replaying a deterministic stored failure for a completed error record."""

    def __init__(
        self,
        *,
        status_code: int,
        detail: str,
        idempotency_status: str = "failed",
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.idempotency_status = idempotency_status


@dataclass(frozen=True)
class IdempotencyClaimResult:
    """Outcome of attempting to claim or replay an Idempotency-Key."""

    mode: Literal["acquired", "replay"]
    record_id: uuid.UUID
    replayed_response: GatewayChatResponse | None = None


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def validate_idempotency_key(raw_key: str) -> str:
    """Validate and normalize an Idempotency-Key header value."""
    normalized = raw_key.strip()
    if not normalized or not _IDEMPOTENCY_KEY_RE.match(normalized):
        raise InvalidIdempotencyKeyError(
            "Idempotency-Key must be 1-128 characters using only letters, digits, "
            "'.', '_', ':', '/', or '-'"
        )
    return normalized


def compute_gateway_request_hash(payload: GatewayChatRequest) -> str:
    """Compute a deterministic SHA-256 hash over normalized gateway request fields only.

    Never includes credentials, authorization headers, or transport metadata.
    """
    canonical = {
        "provider": payload.provider,
        "model": payload.model.strip(),
        "messages": [{"role": msg.role, "content": msg.content} for msg in payload.messages],
        "max_tokens": payload.max_tokens,
        "temperature": payload.temperature,
        "credential_id": str(payload.credential_id) if payload.credential_id is not None else None,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_usage_log_idempotency_token(record_id: uuid.UUID) -> str:
    """Build a collision-free usage_logs idempotency token scoped to the gateway record."""
    return f"gw-idem:{record_id.hex}"


def _is_postgresql(db: AsyncSession) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


async def acquire_idempotency_claim(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID,
    idempotency_key: str,
    request_hash: str,
    now: datetime | None = None,
) -> IdempotencyClaimResult:
    """Atomically claim an idempotency key or return a safe replay / deterministic conflict.

    Commits or rolls back before returning so no DB transaction stays open across upstream calls.
    """
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    lease_expires_at = ref_now + timedelta(seconds=settings.GATEWAY_IDEMPOTENCY_LEASE_SECONDS)
    expires_at = ref_now + timedelta(seconds=settings.GATEWAY_IDEMPOTENCY_TTL_SECONDS)

    for _ in range(_MAX_CLAIM_ATTEMPTS):
        record = GatewayIdempotencyRecord(
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            status="processing",
            dispatched_at=None,
            lease_expires_at=lease_expires_at,
            expires_at=expires_at,
            created_at=ref_now,
            updated_at=ref_now,
        )
        db.add(record)
        try:
            await db.commit()
            return IdempotencyClaimResult(mode="acquired", record_id=record.id)
        except IntegrityError:
            await db.rollback()

        stmt = select(GatewayIdempotencyRecord).where(
            GatewayIdempotencyRecord.gateway_key_id == gateway_key_id,
            GatewayIdempotencyRecord.idempotency_key == idempotency_key,
        )
        if _is_postgresql(db):
            stmt = stmt.with_for_update()

        existing = await db.scalar(stmt)
        if existing is None:
            # Concurrent worker released or cleaned up the row; retry atomic insert.
            await db.rollback()
            continue

        existing_expires_at = _ensure_utc(existing.expires_at)
        existing_lease_expires_at = _ensure_utc(existing.lease_expires_at)

        # If a resolved terminal record has exceeded its retention TTL, remove it and reclaim.
        # Unresolved 'uncertain' records are NEVER deleted by ordinary TTL cleanup.
        if existing_expires_at <= ref_now and existing.status in _RESOLVED_TERMINAL_STATUSES:
            await db.delete(existing)
            await db.commit()
            continue

        # Payload hash mismatch always returns HTTP 409 regardless of status.
        if existing.request_hash != request_hash:
            existing_status = existing.status
            await db.rollback()
            raise IdempotencyConflictError(
                reason="payload_mismatch",
                idempotency_status=existing_status,
                detail="Idempotency-Key was already used with a different request payload",
            )

        if existing.status == "completed":
            payload_data = existing.response_payload
            record_id = existing.id
            await db.rollback()
            if payload_data is None:
                raise IdempotencyConflictError(
                    reason="uncertain",
                    idempotency_status="completed",
                    detail="Completed idempotency record has no replayable response payload",
                )
            replayed = GatewayChatResponse.model_validate(payload_data)
            return IdempotencyClaimResult(
                mode="replay",
                record_id=record_id,
                replayed_response=replayed,
            )

        if existing.status == "failed":
            err_code = existing.response_status_code or 502
            err_detail = existing.error_detail or "Previous upstream provider request failed"
            await db.rollback()
            raise IdempotencyReplayError(
                status_code=err_code,
                detail=err_detail,
                idempotency_status="failed",
            )

        if existing.status == "reconciled":
            err_detail = (
                existing.error_detail
                or "Previous request with this Idempotency-Key was manually reconciled "
                "and will not be redispatched; use a new Idempotency-Key"
            )
            await db.rollback()
            raise IdempotencyConflictError(
                reason="uncertain",
                idempotency_status="reconciled",
                detail=err_detail,
            )

        if existing.status == "uncertain":
            err_detail = (
                existing.error_detail
                or "Previous request outcome is uncertain and will not be redispatched; "
                "use a new Idempotency-Key after verifying usage"
            )
            await db.rollback()
            raise IdempotencyConflictError(
                reason="uncertain",
                idempotency_status="uncertain",
                detail=err_detail,
            )

        # status == "processing"
        if existing_lease_expires_at <= ref_now:
            if existing.dispatched_at is not None:
                # Never auto-redispatch a billable request whose upstream dispatch already started.
                existing.status = "uncertain"
                existing.error_detail = (
                    "Processing lease expired after upstream provider dispatch; "
                    "request will not be automatically redispatched"
                )
                existing.updated_at = ref_now
                await db.commit()
                raise IdempotencyConflictError(
                    reason="uncertain",
                    idempotency_status="uncertain",
                    detail=existing.error_detail,
                )

            # Worker crashed before upstream dispatch; safe to reclaim the lease.
            existing.lease_expires_at = lease_expires_at
            existing.expires_at = expires_at
            existing.updated_at = ref_now
            record_id = existing.id
            await db.commit()
            return IdempotencyClaimResult(mode="acquired", record_id=record_id)

        await db.rollback()
        raise IdempotencyConflictError(
            reason="in_progress",
            idempotency_status="processing",
            detail="A request with this Idempotency-Key is currently in progress",
        )

    raise IdempotencyConflictError(
        reason="in_progress",
        idempotency_status="processing",
        detail="Unable to acquire idempotency lock due to concurrent activity; retry shortly",
    )


async def mark_idempotency_dispatched(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
    commit: bool = True,
    now: datetime | None = None,
) -> None:
    """Persist dispatch timestamp before calling the upstream provider and close transaction."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    await db.execute(
        update(GatewayIdempotencyRecord)
        .where(
            GatewayIdempotencyRecord.id == record_id,
            GatewayIdempotencyRecord.status == "processing",
        )
        .values(dispatched_at=ref_now, updated_at=ref_now)
    )
    if commit:
        await db.commit()


async def release_pre_dispatch_idempotency_record(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
) -> None:
    """Remove an un-dispatched processing record so pre-flight rejections can be retried."""
    await db.execute(
        delete(GatewayIdempotencyRecord).where(
            GatewayIdempotencyRecord.id == record_id,
            GatewayIdempotencyRecord.status == "processing",
            GatewayIdempotencyRecord.dispatched_at.is_(None),
        )
    )
    await db.commit()


async def complete_idempotency_record(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
    usage_log_id: uuid.UUID,
    response_payload: GatewayChatResponse,
    status_code: int = 200,
    commit: bool = True,
    now: datetime | None = None,
) -> bool:
    """Store a completed replayable response atomically if processing or unresolved uncertain."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    serialized = response_payload.model_dump(mode="json")
    result = await db.execute(
        update(GatewayIdempotencyRecord)
        .where(
            GatewayIdempotencyRecord.id == record_id,
            GatewayIdempotencyRecord.status.in_(("processing", "uncertain")),
            GatewayIdempotencyRecord.usage_log_id.is_(None),
        )
        .values(
            status="completed",
            usage_log_id=usage_log_id,
            response_status_code=status_code,
            response_payload=serialized,
            error_detail=None,
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return (result.rowcount or 0) > 0  # type: ignore[attr-defined]


async def fail_idempotency_record(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
    status_code: int,
    error_detail: str,
    usage_log_id: uuid.UUID | None = None,
    commit: bool = True,
    now: datetime | None = None,
) -> bool:
    """Transition a processing record to failed for definite non-timeout provider errors."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    result = await db.execute(
        update(GatewayIdempotencyRecord)
        .where(
            GatewayIdempotencyRecord.id == record_id,
            GatewayIdempotencyRecord.status == "processing",
        )
        .values(
            status="failed",
            usage_log_id=usage_log_id,
            response_status_code=status_code,
            error_detail=error_detail,
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return (result.rowcount or 0) > 0  # type: ignore[attr-defined]


async def mark_idempotency_uncertain(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
    error_detail: str,
    usage_log_id: uuid.UUID | None = None,
    commit: bool = True,
    now: datetime | None = None,
) -> bool:
    """Mark a dispatched request as uncertain so retries never redispatch billable calls."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    result = await db.execute(
        update(GatewayIdempotencyRecord)
        .where(
            GatewayIdempotencyRecord.id == record_id,
            GatewayIdempotencyRecord.status == "processing",
        )
        .values(
            status="uncertain",
            usage_log_id=usage_log_id,
            error_detail=error_detail,
            updated_at=ref_now,
        )
    )
    if commit:
        await db.commit()
    return (result.rowcount or 0) > 0  # type: ignore[attr-defined]


async def cleanup_expired_idempotency_records(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Reconcile expired leases and delete expired terminal idempotency records."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)

    uncertain_res = await db.execute(
        update(GatewayIdempotencyRecord)
        .where(
            GatewayIdempotencyRecord.status == "processing",
            GatewayIdempotencyRecord.dispatched_at.is_not(None),
            GatewayIdempotencyRecord.lease_expires_at <= ref_now,
        )
        .values(
            status="uncertain",
            error_detail=(
                "Processing lease expired after upstream provider dispatch; "
                "request will not be automatically redispatched"
            ),
            updated_at=ref_now,
        )
    )

    reclaimed_res = await db.execute(
        delete(GatewayIdempotencyRecord).where(
            GatewayIdempotencyRecord.status == "processing",
            GatewayIdempotencyRecord.dispatched_at.is_(None),
            GatewayIdempotencyRecord.lease_expires_at <= ref_now,
        )
    )

    expired_res = await db.execute(
        delete(GatewayIdempotencyRecord).where(
            GatewayIdempotencyRecord.status.in_(("completed", "failed", "reconciled")),
            GatewayIdempotencyRecord.expires_at <= ref_now,
        )
    )
    await db.commit()
    return {
        "marked_uncertain": int(uncertain_res.rowcount or 0),  # type: ignore[attr-defined]
        "deleted_abandoned_pre_dispatch": int(reclaimed_res.rowcount or 0),  # type: ignore[attr-defined]
        "deleted_expired": int(expired_res.rowcount or 0),  # type: ignore[attr-defined]
    }

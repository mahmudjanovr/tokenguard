"""Central AI Gateway orchestration: idempotency, rate limits, budget reservations, and usage."""

import logging
import time
import uuid
from datetime import datetime
from decimal import Decimal

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import CacheBackend
from app.core.security import decrypt_secret
from app.db.models import BudgetReservation, ProviderCredential
from app.modules.budgets.service import (
    estimate_request_cost,
    finalize_budget_reservations,
    mark_budget_reservations_dispatched,
    mark_budget_reservations_uncertain,
    release_budget_reservations,
    reserve_budgets_preflight,
)
from app.modules.gateway.dependencies import GatewayAuthContext
from app.modules.gateway.idempotency import (
    acquire_idempotency_claim,
    build_usage_log_idempotency_token,
    complete_idempotency_record,
    compute_gateway_request_hash,
    fail_idempotency_record,
    mark_idempotency_dispatched,
    mark_idempotency_uncertain,
    release_pre_dispatch_idempotency_record,
    validate_idempotency_key,
)
from app.modules.gateway.schemas import GatewayChatRequest, GatewayChatResponse
from app.modules.providers.adapters.registry import get_provider_adapter
from app.modules.providers.base import ProviderChatRequest
from app.modules.providers.exceptions import ProviderError, is_definite_provider_rejection
from app.modules.providers.service import EncryptionConfigError
from app.modules.rate_limits.service import (
    evaluate_rate_limits_preflight,
    record_rate_limit_tokens,
)
from app.modules.usage.schemas import UsageRecordInput
from app.modules.usage.service import record_usage

logger = logging.getLogger("tokenguard.gateway")


class NoActiveProviderCredentialError(ValueError):
    """Raised when no active upstream credential is available for the requested provider."""


class GatewaySettlementConflictError(Exception):
    """Raised when a late provider response arrives after an operator already reconciled state."""


async def _resolve_provider_credential(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    provider: str,
    credential_id: uuid.UUID | None,
) -> ProviderCredential:
    if credential_id is not None:
        cred = await db.scalar(
            select(ProviderCredential).where(
                ProviderCredential.id == credential_id,
                ProviderCredential.user_id == user_id,
            )
        )
        if cred is None or cred.provider != provider or not cred.is_active:
            raise NoActiveProviderCredentialError(
                f"Active {provider} provider credential not found"
            )
        return cred

    cred = await db.scalar(
        select(ProviderCredential)
        .where(
            ProviderCredential.user_id == user_id,
            ProviderCredential.provider == provider,
            ProviderCredential.is_active.is_(True),
        )
        .order_by(ProviderCredential.updated_at.desc())
        .limit(1)
    )
    if cred is None:
        raise NoActiveProviderCredentialError(
            f"No active {provider} provider credential configured for user"
        )
    return cred


def _decrypt_credential_key(encrypted_api_key: str) -> str:
    try:
        return decrypt_secret(encrypted_api_key)
    except ValueError as exc:
        raise EncryptionConfigError("Server encryption configuration is unavailable") from exc


async def execute_gateway_chat(
    db: AsyncSession,
    cache: CacheBackend,
    *,
    auth_ctx: GatewayAuthContext,
    payload: GatewayChatRequest,
    idempotency_key: str | None = None,
    ip_address: str | None = None,
    http_client: httpx.AsyncClient | None = None,
    now: datetime | None = None,
    estimated_cost_override: Decimal | None = None,
) -> tuple[GatewayChatResponse, dict[str, str]]:
    """Run idempotency, rate-limit, and atomic budget reservation checks, then dispatch."""
    user_id = auth_ctx.user.id
    gateway_key_id = auth_ctx.gateway_key.id

    # 0. Pre-dispatch idempotency claim or safe replay (scoped to gateway_key_id)
    idem_record_id: uuid.UUID | None = None
    if idempotency_key is not None:
        validated_key = validate_idempotency_key(idempotency_key)
        request_hash = compute_gateway_request_hash(payload)
        claim = await acquire_idempotency_claim(
            db,
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            idempotency_key=validated_key,
            request_hash=request_hash,
            now=now,
        )
        if claim.mode == "replay" and claim.replayed_response is not None:
            return claim.replayed_response, {
                "Idempotency-Replayed": "true",
                "X-Idempotency-Status": "completed",
            }
        idem_record_id = claim.record_id

    reservation_ids: list[uuid.UUID] = []
    request_token = idem_record_id.hex if idem_record_id is not None else uuid.uuid4().hex

    try:
        # 1. Pre-flight rate-limit enforcement (RPM + current TPM)
        rl_result = await evaluate_rate_limits_preflight(
            db,
            cache,
            user_id=user_id,
            gateway_key_id=gateway_key_id,
        )

        # 2. Estimate pre-flight cost and atomically reserve budget capacity
        estimated_cost = (
            estimated_cost_override
            if estimated_cost_override is not None
            else await estimate_request_cost(
                db,
                provider=payload.provider,
                model_name=payload.model,
                messages=payload.messages,
                max_tokens=payload.max_tokens,
                now=now,
            )
        )
        budget_result = await reserve_budgets_preflight(
            db,
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            estimated_cost=estimated_cost,
            now=now,
            ip_address=ip_address,
            request_token=request_token,
        )
        reservation_ids = list(budget_result.reservation_ids)

        # 3. Resolve & decrypt active upstream provider credential strictly server-side
        cred = await _resolve_provider_credential(
            db,
            user_id=user_id,
            provider=payload.provider,
            credential_id=payload.credential_id,
        )
        cred_id = cred.id
        raw_api_key = _decrypt_credential_key(cred.encrypted_api_key)

        # Atomically persist dispatch markers and close DB transaction BEFORE network call.
        if idem_record_id is not None:
            await mark_idempotency_dispatched(
                db,
                record_id=idem_record_id,
                commit=False,
                now=now,
            )
        if reservation_ids:
            await mark_budget_reservations_dispatched(
                db,
                reservation_ids=reservation_ids,
                commit=False,
                now=now,
            )
        if idem_record_id is not None or reservation_ids:
            await db.commit()
        elif db.in_transaction():
            await db.rollback()
    except BaseException:
        if db.in_transaction():
            await db.rollback()
        if reservation_ids:
            await release_budget_reservations(
                db,
                reservation_ids=reservation_ids,
                reason="pre_dispatch_failed",
                now=now,
            )
        if idem_record_id is not None:
            await release_pre_dispatch_idempotency_record(db, record_id=idem_record_id)
        raise

    # 4. Dispatch normalized request to isolated provider adapter (no DB transaction open)
    adapter = get_provider_adapter(payload.provider, client=http_client)
    provider_request = ProviderChatRequest(
        model=payload.model,
        messages=payload.messages,
        max_tokens=payload.max_tokens,
        temperature=payload.temperature,
    )
    usage_idem_token = (
        build_usage_log_idempotency_token(idem_record_id)
        if idem_record_id is not None
        else f"gw-req:{request_token}"
    )

    started = time.perf_counter()
    try:
        provider_resp = await adapter.chat_completion(raw_api_key, provider_request)
    except ProviderError as exc:
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        error_log = await record_usage(
            db,
            UsageRecordInput(
                user_id=user_id,
                gateway_key_id=gateway_key_id,
                provider_credential_id=cred_id,
                provider=payload.provider,
                model_name=payload.model,
                idempotency_key=usage_idem_token,
                usage_source="missing",
                request_status="error",
                status_code=exc.status_code,
                latency_ms=latency_ms,
                created_at=now,
            ),
            commit=False,
        )
        if is_definite_provider_rejection(exc):
            if reservation_ids:
                await release_budget_reservations(
                    db,
                    reservation_ids=reservation_ids,
                    reason=exc.error_code,
                    commit=False,
                    now=now,
                )
            if idem_record_id is not None:
                await fail_idempotency_record(
                    db,
                    record_id=idem_record_id,
                    status_code=exc.status_code,
                    error_detail=exc.message,
                    usage_log_id=error_log.id,
                    commit=False,
                    now=now,
                )
        else:
            # Ambiguous outcome (timeout, 5xx, transport error, malformed 200 JSON):
            # preserve reserved budget capacity as uncertain until reconciled.
            if reservation_ids:
                await mark_budget_reservations_uncertain(
                    db,
                    reservation_ids=reservation_ids,
                    reason=exc.error_code,
                    commit=False,
                    now=now,
                )
            if idem_record_id is not None:
                await mark_idempotency_uncertain(
                    db,
                    record_id=idem_record_id,
                    usage_log_id=error_log.id,
                    error_detail=(
                        f"Upstream provider outcome is uncertain ({exc.error_code}); "
                        "request will not be automatically redispatched"
                    ),
                    commit=False,
                    now=now,
                )
        await db.commit()
        raise
    except BaseException as exc:
        logger.warning(
            "gateway_dispatch_interrupted provider=%s model=%s error_type=%s",
            payload.provider,
            payload.model,
            type(exc).__name__,
        )
        try:
            await db.rollback()
            if reservation_ids:
                await mark_budget_reservations_uncertain(
                    db,
                    reservation_ids=reservation_ids,
                    reason="interrupted",
                    commit=False,
                    now=now,
                )
            if idem_record_id is not None:
                await mark_idempotency_uncertain(
                    db,
                    record_id=idem_record_id,
                    error_detail=(
                        "Request was interrupted after upstream provider dispatch; "
                        "outcome is uncertain and will not be automatically redispatched"
                    ),
                    commit=False,
                    now=now,
                )
            if reservation_ids or idem_record_id is not None:
                await db.commit()
        except Exception as cleanup_exc:
            logger.warning(
                "gateway_dispatch_interrupted_cleanup_failed error_type=%s",
                type(cleanup_exc).__name__,
            )
        raise

    latency_ms = max(0, int((time.perf_counter() - started) * 1000))

    # 5. Atomically record usage, settle reservations (active/uncertain), and complete idempotency
    usage = provider_resp.usage
    try:
        # Lock reservations in deterministic id ASC order BEFORE touching usage_logs so
        # late settlement and operator reconciliation share one deadlock-free lock order.
        if reservation_ids:
            lock_stmt = (
                select(BudgetReservation)
                .where(BudgetReservation.id.in_(reservation_ids))
                .order_by(BudgetReservation.id.asc())
            )
            bind = db.get_bind()
            if bind is not None and bind.dialect.name == "postgresql":
                lock_stmt = lock_stmt.with_for_update()
            locked_reservations = list((await db.scalars(lock_stmt)).all())
            if len(locked_reservations) != len(reservation_ids) or any(
                res.status not in ("active", "uncertain") for res in locked_reservations
            ):
                await db.rollback()
                raise GatewaySettlementConflictError(
                    "Budget reservation was already reconciled before late response arrived"
                )

        usage_log = await record_usage(
            db,
            UsageRecordInput(
                user_id=user_id,
                gateway_key_id=gateway_key_id,
                provider_credential_id=cred_id,
                provider=payload.provider,
                model_name=provider_resp.model,
                request_id=provider_resp.provider_request_id,
                idempotency_key=usage_idem_token,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cached_input_tokens=usage.cached_tokens,
                total_tokens=usage.total_tokens,
                usage_source=usage.source,
                request_status="success",
                status_code=200,
                latency_ms=latency_ms,
                input_includes_cached=(payload.provider != "anthropic"),
                created_at=now,
            ),
            commit=False,
        )

        if reservation_ids:
            finalized_count = await finalize_budget_reservations(
                db,
                reservation_ids=reservation_ids,
                usage_log_id=usage_log.id,
                actual_cost=usage_log.cost_amount,
                commit=False,
                now=now,
            )
            if finalized_count != len(reservation_ids):
                await db.rollback()
                raise GatewaySettlementConflictError(
                    "Budget reservation was already reconciled before late response arrived"
                )

        response_payload = GatewayChatResponse(
            provider=provider_resp.provider,
            model=provider_resp.model,
            content=provider_resp.content,
            finish_reason=provider_resp.finish_reason,
            usage=usage,
            usage_log_id=usage_log.id,
            cost_amount=usage_log.cost_amount,
            cost_status=usage_log.cost_status,
            currency=usage_log.currency,
            latency_ms=latency_ms,
            provider_request_id=provider_resp.provider_request_id,
        )

        if idem_record_id is not None:
            completed_ok = await complete_idempotency_record(
                db,
                record_id=idem_record_id,
                usage_log_id=usage_log.id,
                response_payload=response_payload,
                status_code=200,
                commit=False,
                now=now,
            )
            if not completed_ok:
                await db.rollback()
                raise GatewaySettlementConflictError(
                    "Idempotency record was already reconciled before late response arrived"
                )

        await db.commit()
    except GatewaySettlementConflictError:
        raise
    except BaseException as exc:
        logger.warning(
            "gateway_finalization_failed provider=%s model=%s error_type=%s",
            payload.provider,
            payload.model,
            type(exc).__name__,
        )
        try:
            await db.rollback()
            if reservation_ids:
                await mark_budget_reservations_uncertain(
                    db,
                    reservation_ids=reservation_ids,
                    reason="finalization_failed",
                    commit=False,
                    now=now,
                )
            if idem_record_id is not None:
                await mark_idempotency_uncertain(
                    db,
                    record_id=idem_record_id,
                    error_detail=(
                        "Provider succeeded but response finalization failed; "
                        "outcome is uncertain and will not be automatically redispatched"
                    ),
                    commit=False,
                    now=now,
                )
            if reservation_ids or idem_record_id is not None:
                await db.commit()
        except Exception as cleanup_exc:
            logger.warning(
                "gateway_finalization_cleanup_failed error_type=%s",
                type(cleanup_exc).__name__,
            )
        raise

    # 6. Record actual tokens into TPM rate-limit windows
    reported_tokens = usage.total_tokens
    if reported_tokens is None and (
        usage.input_tokens is not None or usage.output_tokens is not None
    ):
        reported_tokens = (usage.input_tokens or 0) + (usage.output_tokens or 0)
    if reported_tokens is not None and reported_tokens > 0:
        await record_rate_limit_tokens(
            db,
            cache,
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            tokens=reported_tokens,
        )

    # 7. Build telemetry & policy headers
    headers: dict[str, str] = {}
    if idem_record_id is not None:
        headers["X-Idempotency-Status"] = "completed"
    if rl_result.rpm_limit is not None and rl_result.rpm_remaining is not None:
        headers["X-RateLimit-Limit"] = str(rl_result.rpm_limit)
        headers["X-RateLimit-Remaining"] = str(rl_result.rpm_remaining)
        if rl_result.reset_seconds is not None:
            headers["X-RateLimit-Reset"] = str(rl_result.reset_seconds)
    if budget_result.warnings:
        headers["X-TokenGuard-Budget-Warning"] = "; ".join(
            f"{w.budget_name} ({w.period}: {w.current_spend}/{w.limit_amount})"
            for w in budget_result.warnings
        )

    return response_payload, headers

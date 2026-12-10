"""Central AI Gateway orchestration: rate limits, budgets, provider dispatch, and usage logging."""

import time
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import CacheBackend
from app.core.security import decrypt_secret
from app.db.models import ProviderCredential
from app.modules.budgets.service import evaluate_budgets_preflight
from app.modules.gateway.dependencies import GatewayAuthContext
from app.modules.gateway.schemas import GatewayChatRequest, GatewayChatResponse
from app.modules.providers.adapters.registry import get_provider_adapter
from app.modules.providers.base import ProviderChatRequest
from app.modules.providers.exceptions import ProviderError
from app.modules.providers.service import EncryptionConfigError
from app.modules.rate_limits.service import (
    evaluate_rate_limits_preflight,
    record_rate_limit_tokens,
)
from app.modules.usage.schemas import UsageRecordInput
from app.modules.usage.service import record_usage


class NoActiveProviderCredentialError(ValueError):
    """Raised when no active upstream credential is available for the requested provider."""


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
) -> tuple[GatewayChatResponse, dict[str, str]]:
    """Run pre-flight checks, forward chat request to provider, and persist usage telemetry."""
    user_id = auth_ctx.user.id
    gateway_key_id = auth_ctx.gateway_key.id

    # 1. Pre-flight rate-limit enforcement (RPM + current TPM)
    rl_result = await evaluate_rate_limits_preflight(
        db,
        cache,
        user_id=user_id,
        gateway_key_id=gateway_key_id,
    )

    # 2. Pre-flight budget enforcement (hard-stop blocks; soft-alert emits warning header)
    budget_result = await evaluate_budgets_preflight(
        db,
        user_id=user_id,
        gateway_key_id=gateway_key_id,
        ip_address=ip_address,
    )

    # 3. Resolve & decrypt active upstream provider credential strictly server-side
    cred = await _resolve_provider_credential(
        db,
        user_id=user_id,
        provider=payload.provider,
        credential_id=payload.credential_id,
    )
    raw_api_key = _decrypt_credential_key(cred.encrypted_api_key)

    # 4. Dispatch normalized request to isolated provider adapter
    adapter = get_provider_adapter(payload.provider, client=http_client)
    provider_request = ProviderChatRequest(
        model=payload.model,
        messages=payload.messages,
        max_tokens=payload.max_tokens,
        temperature=payload.temperature,
    )

    started = time.perf_counter()
    try:
        provider_resp = await adapter.chat_completion(raw_api_key, provider_request)
    except ProviderError as exc:
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        await record_usage(
            db,
            UsageRecordInput(
                user_id=user_id,
                gateway_key_id=gateway_key_id,
                provider_credential_id=cred.id,
                provider=payload.provider,
                model_name=payload.model,
                idempotency_key=idempotency_key,
                usage_source="missing",
                request_status="error",
                status_code=exc.status_code,
                latency_ms=latency_ms,
            ),
        )
        raise

    latency_ms = max(0, int((time.perf_counter() - started) * 1000))

    # 5. Record usage & calculate exact Decimal cost (Anthropic input_tokens excludes cached)
    usage = provider_resp.usage
    usage_log = await record_usage(
        db,
        UsageRecordInput(
            user_id=user_id,
            gateway_key_id=gateway_key_id,
            provider_credential_id=cred.id,
            provider=payload.provider,
            model_name=provider_resp.model,
            request_id=provider_resp.provider_request_id,
            idempotency_key=idempotency_key,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_input_tokens=usage.cached_tokens,
            total_tokens=usage.total_tokens,
            usage_source=usage.source,
            request_status="success",
            status_code=200,
            latency_ms=latency_ms,
            input_includes_cached=(payload.provider != "anthropic"),
        ),
    )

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
    return response_payload, headers

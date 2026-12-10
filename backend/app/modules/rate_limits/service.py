"""Redis/in-memory backed RPM and TPM rate-limit management and enforcement."""

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Literal

from redis.exceptions import RedisError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import CacheBackend
from app.db.models import GatewayKey, RateLimitRule
from app.modules.audit.service import record_audit_event
from app.modules.rate_limits.schemas import (
    RateLimitRuleCreateRequest,
    RateLimitRuleUpdateRequest,
)

logger = logging.getLogger("tokenguard.rate_limits")

_WINDOW_SECONDS = 60
_WINDOW_TTL_BUFFER_SECONDS = 5


class RateLimitRuleNotFoundError(ValueError):
    """Raised when a rate-limit rule does not exist or is not owned by the user."""


class RateLimitOwnershipError(ValueError):
    """Raised when a referenced gateway key does not belong to the user."""


class RateLimitValidationError(ValueError):
    """Raised when a rate-limit update would leave both rpm_limit and tpm_limit unset."""


class RateLimitExceededError(Exception):
    """Raised when an active RPM or TPM rate-limit rule is exceeded."""

    def __init__(
        self,
        *,
        rule_id: uuid.UUID,
        rule_name: str,
        metric: Literal["rpm", "tpm"],
        limit: int,
        current: int,
        retry_after_seconds: int,
    ) -> None:
        super().__init__(
            f"Rate limit exceeded for '{rule_name}' ({metric.upper()}: {current}/{limit})"
        )
        self.rule_id = rule_id
        self.rule_name = rule_name
        self.metric = metric
        self.limit = limit
        self.current = current
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class RateLimitCheckResult:
    """Summary of pre-flight rate-limit evaluation for response headers."""

    rules_checked: int
    rpm_limit: int | None = None
    rpm_remaining: int | None = None
    reset_seconds: int | None = None


def _minute_bucket(now_ts: float | None = None) -> tuple[int, int]:
    """Return (minute_epoch, seconds_until_reset) for the current UTC minute window."""
    ts = int(now_ts if now_ts is not None else time.time())
    bucket = ts // _WINDOW_SECONDS
    reset_seconds = max(1, _WINDOW_SECONDS - (ts % _WINDOW_SECONDS))
    return bucket, reset_seconds


def _rpm_key(rule_id: uuid.UUID, bucket: int) -> str:
    return f"tokenguard:rl:{rule_id}:rpm:{bucket}"


def _tpm_key(rule_id: uuid.UUID, bucket: int) -> str:
    return f"tokenguard:rl:{rule_id}:tpm:{bucket}"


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
        raise RateLimitOwnershipError("Gateway key not found for user")


async def create_rate_limit_rule(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    payload: RateLimitRuleCreateRequest,
    ip_address: str | None = None,
) -> RateLimitRule:
    """Create a user-owned RPM/TPM rate-limit rule."""
    await _verify_gateway_key_ownership(
        db,
        user_id=user_id,
        gateway_key_id=payload.gateway_key_id,
    )
    rule = RateLimitRule(
        user_id=user_id,
        gateway_key_id=payload.gateway_key_id,
        name=payload.name.strip(),
        rpm_limit=payload.rpm_limit,
        tpm_limit=payload.tpm_limit,
        is_active=payload.is_active,
    )
    db.add(rule)
    await db.flush()
    await record_audit_event(
        db,
        event_type="rate_limit.created",
        user_id=user_id,
        resource_type="rate_limit_rule",
        resource_id=str(rule.id),
        ip_address=ip_address,
        metadata={
            "name": rule.name,
            "rpm_limit": rule.rpm_limit,
            "tpm_limit": rule.tpm_limit,
            "gateway_key_id": str(rule.gateway_key_id) if rule.gateway_key_id else None,
        },
    )
    await db.commit()
    await db.refresh(rule)
    return rule


async def list_rate_limit_rules(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
) -> list[RateLimitRule]:
    """List all rate-limit rules owned by the user."""
    result = await db.scalars(
        select(RateLimitRule)
        .where(RateLimitRule.user_id == user_id)
        .order_by(RateLimitRule.created_at.desc())
    )
    return list(result.all())


async def get_rate_limit_rule(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    rule_id: uuid.UUID,
) -> RateLimitRule:
    """Fetch a single user-owned rate-limit rule."""
    rule = await db.scalar(
        select(RateLimitRule).where(
            RateLimitRule.id == rule_id,
            RateLimitRule.user_id == user_id,
        )
    )
    if rule is None:
        raise RateLimitRuleNotFoundError("Rate-limit rule not found")
    return rule


async def update_rate_limit_rule(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    rule_id: uuid.UUID,
    payload: RateLimitRuleUpdateRequest,
    ip_address: str | None = None,
) -> RateLimitRule:
    """Update limits or active state for a user-owned rate-limit rule."""
    rule = await get_rate_limit_rule(db, user_id=user_id, rule_id=rule_id)
    fields_set = payload.model_fields_set

    new_rpm = payload.rpm_limit if "rpm_limit" in fields_set else rule.rpm_limit
    new_tpm = payload.tpm_limit if "tpm_limit" in fields_set else rule.tpm_limit
    if new_rpm is None and new_tpm is None:
        raise RateLimitValidationError("At least one of rpm_limit or tpm_limit must be specified")

    if "name" in fields_set and payload.name is not None:
        rule.name = payload.name.strip()
    if "rpm_limit" in fields_set:
        rule.rpm_limit = payload.rpm_limit
    if "tpm_limit" in fields_set:
        rule.tpm_limit = payload.tpm_limit
    if "is_active" in fields_set and payload.is_active is not None:
        rule.is_active = payload.is_active

    await record_audit_event(
        db,
        event_type="rate_limit.updated",
        user_id=user_id,
        resource_type="rate_limit_rule",
        resource_id=str(rule.id),
        ip_address=ip_address,
        metadata={
            "name": rule.name,
            "rpm_limit": rule.rpm_limit,
            "tpm_limit": rule.tpm_limit,
            "is_active": rule.is_active,
        },
    )
    await db.commit()
    await db.refresh(rule)
    return rule


async def delete_rate_limit_rule(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    rule_id: uuid.UUID,
    ip_address: str | None = None,
) -> None:
    """Delete a user-owned rate-limit rule."""
    rule = await get_rate_limit_rule(db, user_id=user_id, rule_id=rule_id)
    rule_id_str = str(rule.id)
    rule_name = rule.name
    await db.delete(rule)
    await record_audit_event(
        db,
        event_type="rate_limit.deleted",
        user_id=user_id,
        resource_type="rate_limit_rule",
        resource_id=rule_id_str,
        ip_address=ip_address,
        metadata={"name": rule_name},
    )
    await db.commit()


async def _load_applicable_rules(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID | None,
) -> list[RateLimitRule]:
    scope_clause = (
        or_(
            RateLimitRule.gateway_key_id.is_(None),
            RateLimitRule.gateway_key_id == gateway_key_id,
        )
        if gateway_key_id is not None
        else RateLimitRule.gateway_key_id.is_(None)
    )
    stmt = (
        select(RateLimitRule)
        .where(
            RateLimitRule.user_id == user_id,
            RateLimitRule.is_active.is_(True),
            scope_clause,
        )
        .order_by(RateLimitRule.created_at.asc())
    )
    return list((await db.scalars(stmt)).all())


async def evaluate_rate_limits_preflight(
    db: AsyncSession,
    cache: CacheBackend,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID | None,
    now_ts: float | None = None,
) -> RateLimitCheckResult:
    """Enforce active RPM and TPM rules before dispatching an upstream provider call."""
    rules = await _load_applicable_rules(db, user_id=user_id, gateway_key_id=gateway_key_id)
    if not rules:
        return RateLimitCheckResult(rules_checked=0)

    bucket, reset_seconds = _minute_bucket(now_ts)
    ttl_seconds = _WINDOW_SECONDS + _WINDOW_TTL_BUFFER_SECONDS

    try:
        # 1. Pre-check TPM and RPM ceilings before mutating any counter
        for rule in rules:
            if rule.tpm_limit is not None:
                raw_tpm = await cache.get(_tpm_key(rule.id, bucket))
                current_tpm = int(raw_tpm) if raw_tpm is not None else 0
                if current_tpm >= rule.tpm_limit:
                    raise RateLimitExceededError(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        metric="tpm",
                        limit=rule.tpm_limit,
                        current=current_tpm,
                        retry_after_seconds=reset_seconds,
                    )
            if rule.rpm_limit is not None:
                raw_rpm = await cache.get(_rpm_key(rule.id, bucket))
                current_rpm = int(raw_rpm) if raw_rpm is not None else 0
                if current_rpm >= rule.rpm_limit:
                    raise RateLimitExceededError(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        metric="rpm",
                        limit=rule.rpm_limit,
                        current=current_rpm,
                        retry_after_seconds=reset_seconds,
                    )

        # 2. Atomically increment RPM counters and enforce concurrency-safe ceiling
        tightest_limit: int | None = None
        tightest_remaining: int | None = None
        for rule in rules:
            if rule.rpm_limit is None:
                continue
            key = _rpm_key(rule.id, bucket)
            count = await cache.incr(key, 1)
            if count == 1:
                await cache.expire(key, ttl_seconds)
            if count > rule.rpm_limit:
                raise RateLimitExceededError(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    metric="rpm",
                    limit=rule.rpm_limit,
                    current=count,
                    retry_after_seconds=reset_seconds,
                )
            remaining = max(0, rule.rpm_limit - count)
            if tightest_remaining is None or remaining < tightest_remaining:
                tightest_remaining = remaining
                tightest_limit = rule.rpm_limit
    except (RedisError, OSError) as exc:
        logger.warning(
            "rate_limit_cache_unavailable_preflight error_type=%s rules_checked=%d",
            type(exc).__name__,
            len(rules),
        )
        return RateLimitCheckResult(rules_checked=len(rules))

    return RateLimitCheckResult(
        rules_checked=len(rules),
        rpm_limit=tightest_limit,
        rpm_remaining=tightest_remaining,
        reset_seconds=reset_seconds,
    )


async def record_rate_limit_tokens(
    db: AsyncSession,
    cache: CacheBackend,
    *,
    user_id: uuid.UUID,
    gateway_key_id: uuid.UUID | None,
    tokens: int,
    now_ts: float | None = None,
) -> None:
    """Record actual provider-reported token usage into active TPM minute windows."""
    if tokens <= 0:
        return
    rules = await _load_applicable_rules(db, user_id=user_id, gateway_key_id=gateway_key_id)
    if not rules:
        return
    bucket, _ = _minute_bucket(now_ts)
    ttl_seconds = _WINDOW_SECONDS + _WINDOW_TTL_BUFFER_SECONDS
    try:
        for rule in rules:
            if rule.tpm_limit is None:
                continue
            key = _tpm_key(rule.id, bucket)
            new_total = await cache.incr(key, tokens)
            if new_total == tokens:
                await cache.expire(key, ttl_seconds)
    except (RedisError, OSError) as exc:
        logger.warning(
            "rate_limit_cache_unavailable_record_tokens error_type=%s rules_checked=%d",
            type(exc).__name__,
            len(rules),
        )

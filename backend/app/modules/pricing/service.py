"""Model pricing CRUD, overlap prevention, and immutable versioned history."""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ModelPricing
from app.modules.audit.service import record_audit_event
from app.modules.pricing.schemas import ModelPricingCreateRequest, ModelPricingUpdateRequest


class PricingNotFoundError(ValueError):
    """Raised when a pricing record does not exist."""


class DuplicatePricingError(ValueError):
    """Raised when (provider, model_name, effective_from) already exists."""


class InvalidPricingIntervalError(ValueError):
    """Raised when effective_to <= effective_from."""


class OverlappingPricingError(ValueError):
    """Raised when an active pricing interval overlaps an existing one."""


_LOCAL_PRICING_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}


def _advisory_lock_key(provider: str, model_name: str) -> int:
    digest = hashlib.sha256(f"pricing:{provider}:{model_name}".encode()).digest()[:8]
    return int.from_bytes(digest, byteorder="big", signed=True)


@asynccontextmanager
async def _pricing_write_lock(
    db: AsyncSession,
    *,
    provider: str,
    model_name: str,
) -> AsyncIterator[None]:
    """Serialize concurrent pricing writes per (provider, model_name).

    Uses PostgreSQL transaction-scoped advisory locking (pg_advisory_xact_lock) in
    production and an in-process asyncio.Lock for SQLite local development.
    """
    local_lock = _LOCAL_PRICING_LOCKS.setdefault((provider, model_name), asyncio.Lock())
    async with local_lock:
        dialect_name = db.get_bind().dialect.name
        if dialect_name == "postgresql":
            await db.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": _advisory_lock_key(provider, model_name)},
            )
        yield


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def build_pricing_snapshot(pricing: ModelPricing) -> dict[str, Any]:
    """Create an immutable JSON snapshot of pricing rates for UsageLog persistence."""
    return {
        "pricing_id": str(pricing.id),
        "provider": pricing.provider,
        "model_name": pricing.model_name,
        "input_cost_per_million": str(pricing.input_cost_per_million),
        "output_cost_per_million": str(pricing.output_cost_per_million),
        "cached_input_cost_per_million": (
            str(pricing.cached_input_cost_per_million)
            if pricing.cached_input_cost_per_million is not None
            else None
        ),
        "currency": pricing.currency,
        "pricing_unit": pricing.pricing_unit,
        "effective_from": _ensure_utc(pricing.effective_from).isoformat(),
        "source_url": pricing.source_url,
    }


async def _ensure_no_overlap(
    db: AsyncSession,
    *,
    provider: str,
    model_name: str,
    effective_from: datetime,
    effective_to: datetime | None,
    exclude_id: uuid.UUID | None = None,
) -> None:
    """Enforce non-overlapping half-open intervals [effective_from, effective_to)."""
    conditions = [
        ModelPricing.provider == provider,
        ModelPricing.model_name == model_name,
        ModelPricing.is_active.is_(True),
        or_(ModelPricing.effective_to.is_(None), ModelPricing.effective_to > effective_from),
    ]
    if effective_to is not None:
        conditions.append(ModelPricing.effective_from < effective_to)
    if exclude_id is not None:
        conditions.append(ModelPricing.id != exclude_id)

    conflict = await db.scalar(select(ModelPricing.id).where(and_(*conditions)).limit(1))
    if conflict is not None:
        raise OverlappingPricingError(
            "Pricing effective interval overlaps an existing active pricing record"
        )


async def list_pricing(
    db: AsyncSession,
    *,
    provider: str | None = None,
    model_name: str | None = None,
    active_only: bool = True,
) -> list[ModelPricing]:
    """List model pricing records filtered by provider/model/active status."""
    stmt = select(ModelPricing)
    if active_only:
        stmt = stmt.where(ModelPricing.is_active.is_(True))
    if provider is not None:
        stmt = stmt.where(ModelPricing.provider == provider.lower())
    if model_name is not None:
        stmt = stmt.where(ModelPricing.model_name == model_name)
    stmt = stmt.order_by(
        ModelPricing.provider,
        ModelPricing.model_name,
        ModelPricing.effective_from.desc(),
    )
    return list((await db.scalars(stmt)).all())


async def get_applicable_pricing(
    db: AsyncSession,
    *,
    provider: str,
    model_name: str,
    at_time: datetime | None = None,
) -> ModelPricing | None:
    """Resolve the active pricing record effective at the given UTC timestamp."""
    target = _ensure_utc(at_time) if at_time is not None else datetime.now(UTC)
    stmt = (
        select(ModelPricing)
        .where(
            ModelPricing.provider == provider.lower(),
            ModelPricing.model_name == model_name,
            ModelPricing.is_active.is_(True),
            ModelPricing.effective_from <= target,
            or_(ModelPricing.effective_to.is_(None), ModelPricing.effective_to > target),
        )
        .order_by(ModelPricing.effective_from.desc())
        .limit(1)
    )
    return await db.scalar(stmt)


async def create_pricing(
    db: AsyncSession,
    *,
    payload: ModelPricingCreateRequest,
    actor_user_id: uuid.UUID,
) -> ModelPricing:
    """Create a new pricing record after validating half-open interval non-overlap."""
    provider = payload.provider.strip().lower()
    model_name = payload.model_name.strip()
    eff_from = _ensure_utc(payload.effective_from)
    eff_to = _ensure_utc(payload.effective_to) if payload.effective_to else None
    verified_at = _ensure_utc(payload.last_verified_at) if payload.last_verified_at else None

    if eff_to is not None and eff_to <= eff_from:
        raise InvalidPricingIntervalError("effective_to must be greater than effective_from")

    async with _pricing_write_lock(db, provider=provider, model_name=model_name):
        if payload.is_active:
            await _ensure_no_overlap(
                db,
                provider=provider,
                model_name=model_name,
                effective_from=eff_from,
                effective_to=eff_to,
            )

        pricing = ModelPricing(
            provider=provider,
            model_name=model_name,
            input_cost_per_million=payload.input_cost_per_million,
            output_cost_per_million=payload.output_cost_per_million,
            cached_input_cost_per_million=payload.cached_input_cost_per_million,
            currency=payload.currency.upper(),
            pricing_unit=payload.pricing_unit,
            effective_from=eff_from,
            effective_to=eff_to,
            source_url=payload.source_url,
            last_verified_at=verified_at,
            is_active=payload.is_active,
        )
        db.add(pricing)
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            raise DuplicatePricingError(
                "Pricing already exists for this provider, model, and effective_from"
            ) from exc

        await record_audit_event(
            db,
            event_type="pricing.created",
            user_id=actor_user_id,
            resource_type="model_pricing",
            resource_id=str(pricing.id),
            metadata={"provider": pricing.provider, "model_name": pricing.model_name},
        )
        await db.commit()
    await db.refresh(pricing)
    return pricing


async def update_pricing(
    db: AsyncSession,
    *,
    pricing_id: uuid.UUID,
    payload: ModelPricingUpdateRequest,
    actor_user_id: uuid.UUID,
) -> ModelPricing:
    """Preserve pricing history: rate changes close the old interval and create a new version."""
    existing = await db.scalar(select(ModelPricing).where(ModelPricing.id == pricing_id))
    if existing is None:
        raise PricingNotFoundError("Pricing record not found")

    async with _pricing_write_lock(
        db,
        provider=existing.provider,
        model_name=existing.model_name,
    ):
        await db.refresh(existing)
        rates_changed = any(
            [
                payload.input_cost_per_million is not None
                and payload.input_cost_per_million != existing.input_cost_per_million,
                payload.output_cost_per_million is not None
                and payload.output_cost_per_million != existing.output_cost_per_million,
                payload.cached_input_cost_per_million is not None
                and payload.cached_input_cost_per_million
                != existing.cached_input_cost_per_million,
            ]
        )

        if rates_changed:
            new_from = (
                _ensure_utc(payload.effective_from)
                if payload.effective_from is not None
                else datetime.now(UTC)
            )
            existing_from = _ensure_utc(existing.effective_from)
            if new_from <= existing_from:
                raise InvalidPricingIntervalError(
                    "New pricing effective_from must be after existing effective_from"
                )
            new_to = (
                _ensure_utc(payload.effective_to) if payload.effective_to is not None else None
            )
            if new_to is not None and new_to <= new_from:
                raise InvalidPricingIntervalError(
                    "effective_to must be greater than effective_from"
                )

            # Close previous version cleanly before inserting new version
            existing.effective_to = new_from
            await db.flush()

            await _ensure_no_overlap(
                db,
                provider=existing.provider,
                model_name=existing.model_name,
                effective_from=new_from,
                effective_to=new_to,
                exclude_id=existing.id,
            )

            new_version = ModelPricing(
                provider=existing.provider,
                model_name=existing.model_name,
                input_cost_per_million=(
                    payload.input_cost_per_million
                    if payload.input_cost_per_million is not None
                    else existing.input_cost_per_million
                ),
                output_cost_per_million=(
                    payload.output_cost_per_million
                    if payload.output_cost_per_million is not None
                    else existing.output_cost_per_million
                ),
                cached_input_cost_per_million=(
                    payload.cached_input_cost_per_million
                    if payload.cached_input_cost_per_million is not None
                    else existing.cached_input_cost_per_million
                ),
                currency=existing.currency,
                pricing_unit=existing.pricing_unit,
                effective_from=new_from,
                effective_to=new_to,
                source_url=(
                    payload.source_url if payload.source_url is not None else existing.source_url
                ),
                last_verified_at=(
                    _ensure_utc(payload.last_verified_at)
                    if payload.last_verified_at is not None
                    else existing.last_verified_at
                ),
                is_active=payload.is_active if payload.is_active is not None else True,
            )
            db.add(new_version)
            try:
                await db.flush()
            except IntegrityError as exc:
                await db.rollback()
                raise DuplicatePricingError(
                    "Pricing version conflict for this provider, model, and effective_from"
                ) from exc

            await record_audit_event(
                db,
                event_type="pricing.versioned",
                user_id=actor_user_id,
                resource_type="model_pricing",
                resource_id=str(new_version.id),
                metadata={
                    "provider": new_version.provider,
                    "model_name": new_version.model_name,
                    "previous_pricing_id": str(existing.id),
                },
            )
            await db.commit()
            await db.refresh(new_version)
            return new_version

        # Metadata-only update (does not mutate historical rates)
        if payload.effective_to is not None:
            eff_to = _ensure_utc(payload.effective_to)
            if eff_to <= _ensure_utc(existing.effective_from):
                raise InvalidPricingIntervalError(
                    "effective_to must be greater than effective_from"
                )
            existing.effective_to = eff_to
        if payload.source_url is not None:
            existing.source_url = payload.source_url
        if payload.last_verified_at is not None:
            existing.last_verified_at = _ensure_utc(payload.last_verified_at)
        if payload.is_active is not None:
            if payload.is_active and not existing.is_active:
                await _ensure_no_overlap(
                    db,
                    provider=existing.provider,
                    model_name=existing.model_name,
                    effective_from=_ensure_utc(existing.effective_from),
                    effective_to=(
                        _ensure_utc(existing.effective_to) if existing.effective_to else None
                    ),
                    exclude_id=existing.id,
                )
            existing.is_active = payload.is_active

        await record_audit_event(
            db,
            event_type="pricing.updated",
            user_id=actor_user_id,
            resource_type="model_pricing",
            resource_id=str(existing.id),
            metadata={"provider": existing.provider, "model_name": existing.model_name},
        )
        await db.commit()
    await db.refresh(existing)
    return existing

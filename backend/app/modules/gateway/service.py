"""Gateway API key generation, verification, listing, and revocation."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import generate_gateway_key, hash_gateway_key, verify_gateway_key_hash
from app.db.models import GatewayKey
from app.modules.audit.service import record_audit_event
from app.modules.gateway.schemas import GatewayKeyCreateRequest


class GatewayKeyNotFoundError(ValueError):
    """Raised when a requested gateway key does not exist for the user."""


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def create_gateway_key(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    payload: GatewayKeyCreateRequest,
    ip_address: str | None = None,
) -> tuple[GatewayKey, str]:
    """Generate a new gateway API key, persist only its SHA-256 hash, and return raw key once."""
    raw_key, key_prefix, key_hash = generate_gateway_key()
    key = GatewayKey(
        user_id=user_id,
        name=payload.name.strip(),
        key_prefix=key_prefix,
        key_hash=key_hash,
        scopes=payload.scopes,
        expires_at=_ensure_utc(payload.expires_at) if payload.expires_at else None,
    )
    db.add(key)
    await db.flush()

    await record_audit_event(
        db,
        event_type="gateway_key.created",
        user_id=user_id,
        resource_type="gateway_key",
        resource_id=str(key.id),
        ip_address=ip_address,
        metadata={"name": key.name, "key_prefix": key.key_prefix, "scopes": key.scopes},
    )
    await db.commit()
    await db.refresh(key)
    return key, raw_key


async def list_gateway_keys(db: AsyncSession, *, user_id: uuid.UUID) -> list[GatewayKey]:
    """Return all gateway keys belonging to the given user."""
    result = await db.scalars(
        select(GatewayKey)
        .where(GatewayKey.user_id == user_id)
        .order_by(GatewayKey.created_at.desc())
    )
    return list(result.all())


async def verify_gateway_key(db: AsyncSession, raw_key: str) -> GatewayKey | None:
    """Verify a raw gateway key against its stored hash, active status, and expiration."""
    if not raw_key:
        return None
    key_hash = hash_gateway_key(raw_key)
    key = await db.scalar(select(GatewayKey).where(GatewayKey.key_hash == key_hash))
    if key is None or not verify_gateway_key_hash(raw_key, key.key_hash):
        return None
    if not key.is_active or key.revoked_at is not None:
        return None
    now = datetime.now(UTC)
    if key.expires_at is not None and _ensure_utc(key.expires_at) <= now:
        return None

    key.last_used_at = now
    await db.commit()
    await db.refresh(key)
    return key


async def revoke_gateway_key(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    key_id: uuid.UUID,
    ip_address: str | None = None,
) -> GatewayKey:
    """Revoke a gateway key owned by the user and record an audit event."""
    key = await db.scalar(
        select(GatewayKey).where(GatewayKey.id == key_id, GatewayKey.user_id == user_id)
    )
    if key is None:
        raise GatewayKeyNotFoundError("Gateway key not found")

    if key.is_active:
        key.is_active = False
        key.revoked_at = datetime.now(UTC)
        await record_audit_event(
            db,
            event_type="gateway_key.revoked",
            user_id=user_id,
            resource_type="gateway_key",
            resource_id=str(key.id),
            ip_address=ip_address,
            metadata={"key_prefix": key.key_prefix},
        )
        await db.commit()
        await db.refresh(key)
    return key

"""Audit logging service with automatic secret redaction."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog

_SENSITIVE_KEY_MARKERS = (
    "password",
    "secret",
    "token",
    "api_key",
    "raw_key",
    "key_hash",
    "encryption_key",
    "credential",
    "authorization",
)


def _sanitize_value(value: Any) -> Any:
    """Recursively redact sensitive keys inside nested dicts and lists."""
    if isinstance(value, dict):
        return _sanitize_metadata(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_value(item) for item in value]
    return value


def _sanitize_metadata(data: dict[str, Any] | None) -> dict[str, Any]:
    """Strip or redact any sensitive keys before persisting audit metadata."""
    if not data:
        return {}
    sanitized: dict[str, Any] = {}
    for key, value in data.items():
        lowered = str(key).lower()
        if any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS):
            sanitized[key] = "[REDACTED]"
        else:
            sanitized[key] = _sanitize_value(value)
    return sanitized


async def record_audit_event(
    db: AsyncSession,
    *,
    event_type: str,
    user_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    ip_address: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditLog:
    """Persist an audit log entry after redacting any sensitive fields."""
    entry = AuditLog(
        user_id=user_id,
        event_type=event_type,
        resource_type=resource_type,
        resource_id=resource_id,
        ip_address=ip_address,
        metadata_json=_sanitize_metadata(metadata),
    )
    db.add(entry)
    await db.flush()
    return entry

"""Provider credential management and model catalog synchronization."""

import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_secret, encrypt_secret
from app.db.models import ProviderCredential, ProviderModel
from app.modules.audit.service import record_audit_event
from app.modules.providers.adapters.registry import get_provider_adapter
from app.modules.providers.base import ProviderModelInfo
from app.modules.providers.exceptions import ProviderAuthError
from app.modules.providers.schemas import (
    ProviderCredentialCreateRequest,
    ProviderCredentialUpdateRequest,
)


class ProviderCredentialNotFoundError(ValueError):
    """Raised when a credential does not exist or is not owned by the user."""


class DuplicateProviderCredentialError(ValueError):
    """Raised when (user_id, provider, label) already exists."""


class InactiveProviderCredentialError(ValueError):
    """Raised when attempting to validate or sync using an inactive credential."""


class EncryptionConfigError(RuntimeError):
    """Raised when server-side credential encryption configuration is missing or invalid."""


def _make_key_hint(raw_key: str) -> str:
    stripped = raw_key.strip()
    if len(stripped) <= 4:
        return "****"
    return f"...{stripped[-4:]}"


def _encrypt_api_key(raw_key: str) -> str:
    try:
        return encrypt_secret(raw_key)
    except ValueError as exc:
        raise EncryptionConfigError("Server encryption configuration is unavailable") from exc


def _decrypt_api_key(encrypted_key: str) -> str:
    try:
        return decrypt_secret(encrypted_key)
    except ValueError as exc:
        raise EncryptionConfigError("Server encryption configuration is unavailable") from exc


async def create_provider_credential(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    payload: ProviderCredentialCreateRequest,
    ip_address: str | None = None,
) -> ProviderCredential:
    """Encrypt and store a provider credential for the authenticated user."""
    label = payload.label.strip()
    encrypted = _encrypt_api_key(payload.api_key)
    cred = ProviderCredential(
        user_id=user_id,
        provider=payload.provider,
        label=label,
        encrypted_api_key=encrypted,
        key_hint=_make_key_hint(payload.api_key),
    )
    db.add(cred)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateProviderCredentialError(
            "A credential with this provider and label already exists"
        ) from exc

    await record_audit_event(
        db,
        event_type="provider_credential.created",
        user_id=user_id,
        resource_type="provider_credential",
        resource_id=str(cred.id),
        ip_address=ip_address,
        metadata={"provider": cred.provider, "label": cred.label, "key_hint": cred.key_hint},
    )
    await db.commit()
    await db.refresh(cred)
    return cred


async def list_provider_credentials(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
) -> list[ProviderCredential]:
    """List all provider credentials owned by the user."""
    result = await db.scalars(
        select(ProviderCredential)
        .where(ProviderCredential.user_id == user_id)
        .order_by(ProviderCredential.created_at.desc())
    )
    return list(result.all())


async def get_provider_credential(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    credential_id: uuid.UUID,
) -> ProviderCredential:
    """Fetch a single provider credential owned by the user."""
    cred = await db.scalar(
        select(ProviderCredential).where(
            ProviderCredential.id == credential_id,
            ProviderCredential.user_id == user_id,
        )
    )
    if cred is None:
        raise ProviderCredentialNotFoundError("Provider credential not found")
    return cred


async def update_provider_credential(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    credential_id: uuid.UUID,
    payload: ProviderCredentialUpdateRequest,
    ip_address: str | None = None,
) -> ProviderCredential:
    """Rotate API key or update metadata for a user-owned provider credential."""
    cred = await get_provider_credential(db, user_id=user_id, credential_id=credential_id)
    rotated = False
    if payload.api_key is not None:
        cred.encrypted_api_key = _encrypt_api_key(payload.api_key)
        cred.key_hint = _make_key_hint(payload.api_key)
        rotated = True
    if payload.label is not None:
        cred.label = payload.label.strip()
    if payload.is_active is not None:
        cred.is_active = payload.is_active

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateProviderCredentialError(
            "A credential with this provider and label already exists"
        ) from exc

    await record_audit_event(
        db,
        event_type="provider_credential.rotated" if rotated else "provider_credential.updated",
        user_id=user_id,
        resource_type="provider_credential",
        resource_id=str(cred.id),
        ip_address=ip_address,
        metadata={"provider": cred.provider, "label": cred.label, "rotated": rotated},
    )
    await db.commit()
    await db.refresh(cred)
    return cred


async def delete_provider_credential(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    credential_id: uuid.UUID,
    ip_address: str | None = None,
) -> None:
    """Delete a user-owned provider credential."""
    cred = await get_provider_credential(db, user_id=user_id, credential_id=credential_id)
    provider = cred.provider
    cred_id = str(cred.id)
    await db.delete(cred)
    await record_audit_event(
        db,
        event_type="provider_credential.deleted",
        user_id=user_id,
        resource_type="provider_credential",
        resource_id=cred_id,
        ip_address=ip_address,
        metadata={"provider": provider},
    )
    await db.commit()


async def validate_stored_credential(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    credential_id: uuid.UUID,
    client: httpx.AsyncClient | None = None,
    ip_address: str | None = None,
) -> tuple[ProviderCredential, bool]:
    """Decrypt an active credential server-side and validate it via its provider adapter."""
    cred = await get_provider_credential(db, user_id=user_id, credential_id=credential_id)
    if not cred.is_active:
        raise InactiveProviderCredentialError("Provider credential is inactive")

    raw_key = _decrypt_api_key(cred.encrypted_api_key)
    adapter = get_provider_adapter(cred.provider, client=client)
    try:
        is_valid = await adapter.validate_credential(raw_key)
    except ProviderAuthError:
        is_valid = False

    await record_audit_event(
        db,
        event_type="provider_credential.validated",
        user_id=user_id,
        resource_type="provider_credential",
        resource_id=str(cred.id),
        ip_address=ip_address,
        metadata={"provider": cred.provider, "valid": is_valid},
    )
    await db.commit()
    return cred, is_valid


def _deduplicate_models(fetched: list[ProviderModelInfo]) -> list[ProviderModelInfo]:
    """Deduplicate provider models deterministically by (provider, model_id)."""
    deduped: dict[tuple[str, str], ProviderModelInfo] = {}
    for item in fetched:
        deduped[(item.provider, item.model_id)] = item
    return list(deduped.values())


async def _upsert_models_once(
    db: AsyncSession,
    *,
    provider: str,
    unique_models: list[ProviderModelInfo],
) -> list[ProviderModel]:
    stored: list[ProviderModel] = []
    for item in unique_models:
        existing = await db.scalar(
            select(ProviderModel).where(
                ProviderModel.provider == item.provider,
                ProviderModel.model_id == item.model_id,
            )
        )
        if existing is None:
            existing = ProviderModel(
                provider=item.provider,
                model_id=item.model_id,
                display_name=item.display_name,
                context_window=item.context_window,
                capabilities=item.capabilities,
                is_active=True,
            )
            db.add(existing)
        else:
            existing.display_name = item.display_name
            existing.context_window = item.context_window
            existing.capabilities = item.capabilities
            existing.is_active = True
        stored.append(existing)

    active_ids = {item.model_id for item in unique_models}
    existing_provider_models = list(
        (
            await db.scalars(
                select(ProviderModel).where(ProviderModel.provider == provider)
            )
        ).all()
    )
    for model in existing_provider_models:
        if model.model_id not in active_ids:
            model.is_active = False

    await db.commit()
    return stored


async def sync_provider_models(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    credential_id: uuid.UUID,
    client: httpx.AsyncClient | None = None,
) -> list[ProviderModel]:
    """Fetch models from the provider adapter, deduplicate, upsert, and deactivate removed."""
    cred = await get_provider_credential(db, user_id=user_id, credential_id=credential_id)
    if not cred.is_active:
        raise InactiveProviderCredentialError("Provider credential is inactive")

    raw_key = _decrypt_api_key(cred.encrypted_api_key)
    adapter = get_provider_adapter(cred.provider, client=client)
    fetched = await adapter.list_models(raw_key)
    if not fetched:
        return []

    unique_models = _deduplicate_models(fetched)
    try:
        stored = await _upsert_models_once(db, provider=cred.provider, unique_models=unique_models)
    except IntegrityError:
        await db.rollback()
        stored = await _upsert_models_once(db, provider=cred.provider, unique_models=unique_models)

    for model in stored:
        await db.refresh(model)
    return stored


async def list_catalog_models(
    db: AsyncSession,
    *,
    provider: str | None = None,
) -> list[ProviderModel]:
    """List stored provider models from the catalog."""
    stmt = select(ProviderModel).where(ProviderModel.is_active.is_(True))
    if provider is not None:
        stmt = stmt.where(ProviderModel.provider == provider.lower())
    stmt = stmt.order_by(ProviderModel.provider, ProviderModel.model_id)
    result = await db.scalars(stmt)
    return list(result.all())

"""Authentication business logic (registration, login, user lookup)."""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password, verify_password
from app.db.models import User
from app.modules.audit.service import record_audit_event
from app.modules.auth.schemas import UserRegisterRequest


class DuplicateEmailError(ValueError):
    """Raised when attempting to register with an already-used email."""


class InvalidCredentialsError(ValueError):
    """Raised when login credentials are invalid or the account is inactive."""


# Precomputed dummy hash to equalize Argon2id verification timing for unknown emails.
_DUMMY_PASSWORD_HASH = hash_password("tokenguard-dummy-timing-equalizer-value")


async def register_user(
    db: AsyncSession,
    payload: UserRegisterRequest,
    *,
    ip_address: str | None = None,
) -> User:
    """Create a new user with Argon2id password hashing and audit logging."""
    existing = await db.scalar(select(User).where(User.email == payload.email))
    if existing is not None:
        raise DuplicateEmailError("An account with this email already exists")

    user = User(
        email=payload.email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name,
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise DuplicateEmailError("An account with this email already exists") from exc

    await record_audit_event(
        db,
        event_type="auth.register",
        user_id=user.id,
        resource_type="user",
        resource_id=str(user.id),
        ip_address=ip_address,
    )
    await db.commit()
    await db.refresh(user)
    return user


async def authenticate_user(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    ip_address: str | None = None,
) -> User:
    """Verify user credentials and record login audit events."""
    user = await db.scalar(select(User).where(User.email == email))
    candidate_hash = user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
    password_ok = verify_password(password, candidate_hash)
    if user is None or not password_ok or not user.is_active:
        await record_audit_event(
            db,
            event_type="auth.login.failed",
            user_id=user.id if user is not None else None,
            resource_type="user",
            resource_id=str(user.id) if user is not None else None,
            ip_address=ip_address,
            metadata={"reason": "invalid_credentials_or_inactive"},
        )
        await db.commit()
        raise InvalidCredentialsError("Invalid email or password")

    await record_audit_event(
        db,
        event_type="auth.login.success",
        user_id=user.id,
        resource_type="user",
        resource_id=str(user.id),
        ip_address=ip_address,
    )
    await db.commit()
    return user


async def get_user_by_id(db: AsyncSession, user_id: uuid.UUID) -> User | None:
    """Fetch a user by UUID primary key."""
    return await db.scalar(select(User).where(User.id == user_id))

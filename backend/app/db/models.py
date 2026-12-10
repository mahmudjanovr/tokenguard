"""Portable SQLAlchemy 2.0 ORM models for TokenGuard (PostgreSQL + SQLite compatible)."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class TimestampMixin:
    """Mixin providing timezone-aware UTC created_at and updated_at columns."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class User(TimestampMixin, Base):
    """Registered platform user."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_admin: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )

    gateway_keys: Mapped[list["GatewayKey"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    provider_credentials: Mapped[list["ProviderCredential"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    budgets: Mapped[list["Budget"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    rate_limit_rules: Mapped[list["RateLimitRule"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="user")


class GatewayKey(TimestampMixin, Base):
    """Hashed virtual API keys used by clients to authenticate with TokenGuard."""

    __tablename__ = "gateway_keys"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), index=True, nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped["User"] = relationship(back_populates="gateway_keys")
    budgets: Mapped[list["Budget"]] = relationship(back_populates="gateway_key")
    rate_limit_rules: Mapped[list["RateLimitRule"]] = relationship(
        back_populates="gateway_key",
        cascade="all, delete-orphan",
    )


class ProviderCredential(TimestampMixin, Base):
    """Encrypted upstream AI provider credentials (AES-256-GCM at rest)."""

    __tablename__ = "provider_credentials"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            "label",
            name="uq_provider_cred_user_provider_label",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    encrypted_api_key: Mapped[str] = mapped_column(Text, nullable=False)
    key_hint: Mapped[str] = mapped_column(String(16), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    user: Mapped["User"] = relationship(back_populates="provider_credentials")


class ProviderModel(TimestampMixin, Base):
    """Catalog of provider models and capabilities (pricing stored separately)."""

    __tablename__ = "provider_models"
    __table_args__ = (
        UniqueConstraint("provider", "model_id", name="uq_provider_model_provider_model_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capabilities: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ModelPricing(TimestampMixin, Base):
    """Dynamic per-model pricing catalog (never hardcoded in application logic)."""

    __tablename__ = "model_pricing"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "model_name",
            "effective_from",
            name="uq_model_pricing_provider_model_effective",
        ),
        Index(
            "ix_model_pricing_lookup",
            "provider",
            "model_name",
            "effective_from",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    input_cost_per_million: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    output_cost_per_million: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    cached_input_cost_per_million: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 8),
        nullable=True,
    )
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    pricing_unit: Mapped[str] = mapped_column(
        String(32),
        default="per_1m_tokens",
        server_default="per_1m_tokens",
        nullable=False,
    )
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Budget(TimestampMixin, Base):
    """Spending limits and soft-alert thresholds for users or specific gateway keys."""

    __tablename__ = "budgets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    gateway_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("gateway_keys.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    soft_alert_ratio: Mapped[Decimal] = mapped_column(
        Numeric(5, 4),
        default=Decimal("0.8000"),
        nullable=False,
    )
    hard_stop: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    user: Mapped["User"] = relationship(back_populates="budgets")
    gateway_key: Mapped["GatewayKey | None"] = relationship(back_populates="budgets")


class RateLimitRule(TimestampMixin, Base):
    """RPM and TPM rate-limit rules scoped to a user or specific gateway key."""

    __tablename__ = "rate_limit_rules"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    gateway_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("gateway_keys.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    rpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    user: Mapped["User"] = relationship(back_populates="rate_limit_rules")
    gateway_key: Mapped["GatewayKey | None"] = relationship(back_populates="rate_limit_rules")


class UsageLog(Base):
    """Immutable token consumption, pricing snapshot, and cost ledger."""

    __tablename__ = "usage_logs"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_usage_logs_user_idempotency"),
        Index("ix_usage_logs_user_created", "user_id", "created_at"),
        Index("ix_usage_logs_provider_model", "provider", "model_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    gateway_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("gateway_keys.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    provider_credential_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("provider_credentials.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    provider: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cached_input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    usage_source: Mapped[str] = mapped_column(
        String(32),
        default="missing",
        server_default="missing",
        nullable=False,
    )
    request_status: Mapped[str] = mapped_column(
        String(32),
        default="success",
        server_default="success",
        nullable=False,
    )
    pricing_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("model_pricing.id", ondelete="SET NULL"),
        nullable=True,
    )
    pricing_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cost_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)
    cost_status: Mapped[str] = mapped_column(
        String(32),
        default="incomplete",
        server_default="incomplete",
        nullable=False,
    )
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        index=True,
        nullable=False,
    )


class AuditLog(Base):
    """Security and authentication event audit trail (never stores secrets)."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        index=True,
        nullable=False,
    )

    user: Mapped["User | None"] = relationship(back_populates="audit_logs")


class GatewayIdempotencyRecord(TimestampMixin, Base):
    """Durable per-gateway-key idempotency ledger preventing duplicate provider dispatch."""

    __tablename__ = "gateway_idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "gateway_key_id",
            "idempotency_key",
            name="uq_gateway_idempotency_key_scope",
        ),
        Index(
            "ix_gateway_idempotency_status_lease",
            "status",
            "lease_expires_at",
        ),
        Index(
            "ix_gateway_idempotency_expires_at",
            "expires_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    gateway_key_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("gateway_keys.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="processing", nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    usage_log_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("usage_logs.id", ondelete="SET NULL"),
        nullable=True,
    )
    response_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class BudgetReservation(TimestampMixin, Base):
    """Pre-dispatch atomic spend reservation preventing concurrent budget overruns.

    Status lifecycle:
    - active: reserved pre-dispatch or in-flight
    - uncertain: post-dispatch ambiguous/crashed outcome; stays counted until reconciled
    - finalized: settled against actual UsageLog spend
    - released: freed after pre-dispatch failure, definite provider rejection, or operator no-charge
    - expired: lease expired before dispatch (dispatched_at IS NULL)
    """

    __tablename__ = "budget_reservations"
    __table_args__ = (
        Index(
            "ix_budget_res_budget_period_status",
            "budget_id",
            "period_start",
            "status",
            "expires_at",
        ),
        Index(
            "ix_budget_res_status_expires",
            "status",
            "expires_at",
        ),
        Index(
            "ix_budget_res_status_dispatched_expires",
            "status",
            "dispatched_at",
            "expires_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    budget_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("budgets.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    gateway_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("gateway_keys.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    request_token: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reserved_amount: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    actual_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    usage_log_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("usage_logs.id", ondelete="SET NULL"),
        nullable=True,
    )
    release_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)



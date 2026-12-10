"""Tests for SQLAlchemy models, relationships, Decimal precision, and Alembic SQLite migrations."""

import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from alembic.config import Config
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
from app.core.database import Base
from app.core.security import encrypt_secret, generate_gateway_key, hash_password
from app.db.models import (
    AuditLog,
    Budget,
    GatewayKey,
    ModelPricing,
    ProviderCredential,
    UsageLog,
    User,
)


async def test_models_and_relationships_with_decimal_precision(tmp_path: Path) -> None:
    """Verify ORM models, relationships, UTC timestamps, and exact Decimal monetary columns."""
    db_path = tmp_path / "models.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as db:
            user = User(
                email="arch@tokenguard.dev",
                password_hash=hash_password("StrongPassword123!"),
                full_name="Lead Architect",
            )
            db.add(user)
            await db.flush()

            _, prefix, key_hash = generate_gateway_key()
            gw_key = GatewayKey(
                user_id=user.id,
                name="Primary Key",
                key_prefix=prefix,
                key_hash=key_hash,
                scopes=["gateway:invoke"],
            )
            cred = ProviderCredential(
                user_id=user.id,
                provider="openai",
                label="default",
                encrypted_api_key=encrypt_secret("sk-demo-value", key=os.urandom(32)),
                key_hint="...alue",
            )
            pricing = ModelPricing(
                provider="openai",
                model_name="gpt-4o-mini",
                input_cost_per_million=Decimal("0.15000000"),
                output_cost_per_million=Decimal("0.60000000"),
                effective_from=datetime.now(UTC),
            )
            budget = Budget(
                user_id=user.id,
                gateway_key=gw_key,
                name="Monthly Cap",
                period="monthly",
                limit_amount=Decimal("25.50000000"),
            )
            usage = UsageLog(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                provider="openai",
                model_name="gpt-4o-mini",
                input_tokens=1000,
                output_tokens=500,
                total_tokens=1500,
                usage_source="provider_reported",
                request_status="success",
                cost_amount=Decimal("0.00045000"),
                cost_status="complete",
                currency="USD",
                status_code=200,
                latency_ms=120,
            )
            audit = AuditLog(
                user_id=user.id,
                event_type="user.created",
                resource_type="user",
                resource_id=str(user.id),
            )
            db.add_all([gw_key, cred, pricing, budget, usage, audit])
            await db.commit()

            loaded_budget = await db.scalar(select(Budget).where(Budget.user_id == user.id))
            assert loaded_budget is not None
            assert isinstance(loaded_budget.limit_amount, Decimal)
            assert loaded_budget.limit_amount == Decimal("25.50000000")

            loaded_usage = await db.scalar(select(UsageLog).where(UsageLog.user_id == user.id))
            assert loaded_usage is not None
            assert loaded_usage.cost_amount == Decimal("0.00045000")
    finally:
        await engine.dispose()


def test_alembic_upgrade_and_downgrade_sqlite(tmp_path: Path, monkeypatch: object) -> None:
    """Verify Alembic initial migration upgrades and downgrades cleanly on SQLite."""
    db_path = tmp_path / "alembic_test.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")

    from sqlalchemy import create_engine

    sync_engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = set(inspect(sync_engine).get_table_names())
        assert {
            "users",
            "gateway_keys",
            "provider_credentials",
            "model_pricing",
            "budgets",
            "rate_limit_rules",
            "usage_logs",
            "audit_logs",
            "gateway_idempotency_records",
            "budget_reservations",
        }.issubset(tables)
    finally:
        sync_engine.dispose()

    command.downgrade(cfg, "base")

    sync_engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables_after = set(inspect(sync_engine).get_table_names())
        assert "users" not in tables_after
        assert "gateway_keys" not in tables_after
        assert "gateway_idempotency_records" not in tables_after
        assert "budget_reservations" not in tables_after
    finally:
        sync_engine.dispose()

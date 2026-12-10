"""Tests for secure admin bootstrap and idempotent pricing seed CLI."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cli import bootstrap_admin, seed_pricing_from_file
from app.core.database import Base
from app.core.security import hash_password, verify_password
from app.db.models import AuditLog, ModelPricing, User


async def _make_session_factory(tmp_path: Path) -> async_sessionmaker[AsyncSession]:
    db_file = tmp_path / "cli_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def test_bootstrap_admin_create_promote_and_idempotency(tmp_path: Path) -> None:
    """Verify admin creation, promotion of existing user, validation, and idempotency."""
    factory = await _make_session_factory(tmp_path)
    try:
        async with factory() as db:
            # Reject invalid email & short password
            with pytest.raises(ValueError, match="Invalid email"):
                await bootstrap_admin(db, email="not-an-email", password="StrongPassword123!")
            with pytest.raises(ValueError, match="at least 12"):
                await bootstrap_admin(db, email="admin@tokenguard.io", password="short")

            # Create initial admin
            res1 = await bootstrap_admin(
                db,
                email="Admin@TokenGuard.io",
                password="SuperSecretAdminPassword123!",
                full_name="Platform Admin",
            )
            assert res1.action == "created"
            assert res1.email == "admin@tokenguard.io"

            admin = await db.scalar(select(User).where(User.email == "admin@tokenguard.io"))
            assert admin is not None
            assert admin.is_admin is True
            assert verify_password("SuperSecretAdminPassword123!", admin.password_hash)

            # Re-running is an idempotent no-op
            res2 = await bootstrap_admin(db, email="admin@tokenguard.io")
            assert res2.action == "unchanged"

            # Existing ordinary user gets promoted without changing password
            regular = User(
                email="dev@tokenguard.io",
                password_hash=hash_password("OriginalUserPassword123!"),
                is_admin=False,
            )
            db.add(regular)
            await db.commit()

            res3 = await bootstrap_admin(db, email="dev@tokenguard.io")
            assert res3.action == "promoted"
            await db.refresh(regular)
            assert regular.is_admin is True
            assert verify_password("OriginalUserPassword123!", regular.password_hash)

            events = list((await db.scalars(select(AuditLog.event_type))).all())
            assert "admin.bootstrapped" in events
            assert "admin.promoted" in events
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_seed_pricing_from_file_idempotent_and_validated(tmp_path: Path) -> None:
    """Verify pricing seed creates new records, skips duplicates, and enforces admin actor."""
    factory = await _make_session_factory(tmp_path)
    seed_file = Path(__file__).resolve().parents[1] / "seeds" / "pricing.example.json"
    try:
        async with factory() as db:
            non_admin = User(
                email="user@tokenguard.io",
                password_hash=hash_password("UserPassword123!"),
                is_admin=False,
            )
            db.add(non_admin)
            await db.commit()

            await bootstrap_admin(
                db,
                email="admin@tokenguard.io",
                password="AdminPassword123!",
            )

            # Non-admin actor rejected
            with pytest.raises(PermissionError):
                await seed_pricing_from_file(
                    db,
                    file_path=seed_file,
                    actor_email="user@tokenguard.io",
                )

            # Missing file rejected
            with pytest.raises(FileNotFoundError):
                await seed_pricing_from_file(
                    db,
                    file_path=tmp_path / "missing.json",
                    actor_email="admin@tokenguard.io",
                )

            # Malformed JSON rejected
            bad_json = tmp_path / "bad.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            with pytest.raises(ValueError, match="Invalid JSON"):
                await seed_pricing_from_file(
                    db,
                    file_path=bad_json,
                    actor_email="admin@tokenguard.io",
                )

            # Non-list JSON rejected
            obj_json = tmp_path / "obj.json"
            obj_json.write_text(json.dumps({"provider": "openai"}), encoding="utf-8")
            with pytest.raises(ValueError, match="must be a list"):
                await seed_pricing_from_file(
                    db,
                    file_path=obj_json,
                    actor_email="admin@tokenguard.io",
                )

            # First seed creates all 3 entries
            r1 = await seed_pricing_from_file(
                db,
                file_path=seed_file,
                actor_email="admin@tokenguard.io",
            )
            assert r1.created == 3
            assert r1.skipped == 0

            # Second seed is completely idempotent (0 created, 3 skipped)
            r2 = await seed_pricing_from_file(
                db,
                file_path=seed_file,
                actor_email="admin@tokenguard.io",
            )
            assert r2.created == 0
            assert r2.skipped == 3

            stored = list((await db.scalars(select(ModelPricing))).all())
            assert len(stored) == 3
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

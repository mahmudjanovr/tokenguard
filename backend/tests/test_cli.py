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


async def test_cli_list_uncertain_and_dry_run_reconciliation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify list-uncertain ordering/pagination, --dry-run zero-mutation, and live CLI flow."""
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from app import cli as app_cli
    from app.core.security import generate_gateway_key
    from app.db.models import Budget, BudgetReservation, GatewayKey, UsageLog

    factory = await _make_session_factory(tmp_path)
    t0 = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)

    class _NoopEngine:
        async def dispose(self) -> None:
            return None

    try:
        async with factory() as db:
            user = User(
                email="cli-ops@tokenguard.io",
                password_hash=hash_password("OpsPassword123!"),
                is_admin=True,
            )
            db.add(user)
            await db.flush()
            raw_key, prefix, key_hash = generate_gateway_key()
            gw_key = GatewayKey(
                user_id=user.id,
                name="CLI Key",
                key_prefix=prefix,
                key_hash=key_hash,
                scopes=["gateway:invoke"],
                is_active=True,
            )
            budget = Budget(
                user_id=user.id,
                gateway_key=gw_key,
                name="Daily Cap",
                period="daily",
                limit_amount=Decimal("5.00000000"),
                hard_stop=True,
                is_active=True,
            )
            db.add_all([gw_key, budget])
            await db.flush()

            db.add_all(
                [
                    BudgetReservation(
                        budget_id=budget.id,
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        request_token="tok-older",
                        period="daily",
                        period_start=datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC),
                        reserved_amount=Decimal("0.40000000"),
                        status="uncertain",
                        dispatched_at=t0,
                        expires_at=t0 + timedelta(seconds=180),
                    ),
                    BudgetReservation(
                        budget_id=budget.id,
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        request_token="tok-newer",
                        period="daily",
                        period_start=datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC),
                        reserved_amount=Decimal("0.70000000"),
                        status="uncertain",
                        dispatched_at=t0 + timedelta(minutes=5),
                        expires_at=t0 + timedelta(minutes=8),
                    ),
                ]
            )
            await db.commit()

        monkeypatch.setattr(app_cli, "AsyncSessionLocal", factory)
        monkeypatch.setattr(app_cli, "engine", _NoopEngine())
        parser = app_cli.build_parser()

        # 1. list-uncertain returns deterministic oldest-first JSON without secrets
        rc = await app_cli._run_cli(parser.parse_args(["list-uncertain", "--limit", "1"]))
        assert rc == 0
        out_json = capsys.readouterr().out
        assert raw_key not in out_json
        items = json.loads(out_json)
        assert len(items) == 1
        assert items[0]["request_token"] == "tok-older"
        assert items[0]["reservation_count"] == 1
        assert items[0]["reserved_amount"] == "0.40000000"

        # 2. reconcile-uncertain --dry-run previews without modifying DB state
        rc_dry = await app_cli._run_cli(
            parser.parse_args(
                [
                    "reconcile-uncertain",
                    "--request-token",
                    "tok-older",
                    "--outcome",
                    "finalized",
                    "--operator",
                    "oncall@tokenguard.io",
                    "--actual-cost",
                    "0.42",
                    "--reason",
                    "invoice_check",
                    "--dry-run",
                ]
            )
        )
        assert rc_dry == 0
        dry_out = capsys.readouterr().out
        assert "dry_run:would_update" in dry_out

        # Confirm zero DB mutation after --dry-run
        async with factory() as db:
            res_row = await db.scalar(
                select(BudgetReservation).where(BudgetReservation.request_token == "tok-older")
            )
            assert res_row is not None and res_row.status == "uncertain"
            assert len(list((await db.scalars(select(UsageLog))).all())) == 0
            assert len(list((await db.scalars(select(AuditLog))).all())) == 0

        # 3. Live reconcile-uncertain updates DB and repeat is idempotent
        live_args = parser.parse_args(
            [
                "reconcile-uncertain",
                "--request-token",
                "tok-older",
                "--outcome",
                "finalized",
                "--operator",
                "oncall@tokenguard.io",
                "--actual-cost",
                "0.42",
                "--reason",
                "invoice_check",
            ]
        )
        assert await app_cli._run_cli(live_args) == 0
        assert "updated" in capsys.readouterr().out

        assert await app_cli._run_cli(live_args) == 0
        assert "already_reconciled" in capsys.readouterr().out

        async with factory() as db:
            assert len(list((await db.scalars(select(UsageLog))).all())) == 1
            assert len(list((await db.scalars(select(AuditLog))).all())) == 1
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

"""Tests for budget CRUD, UTC period spend aggregation, and pre-flight enforcement."""

import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.db.models import AuditLog, Budget, GatewayKey, UsageLog, User
from app.main import app
from app.modules.budgets.service import (
    BudgetExceededError,
    evaluate_budgets_preflight,
    get_period_start_utc,
)


async def _make_session_factory(tmp_path: Path) -> async_sessionmaker[AsyncSession]:
    db_file = tmp_path / "budgets_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


def _register_and_login(client: TestClient, email: str) -> dict[str, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "VerySecurePassword123!"},
    )
    assert reg.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "VerySecurePassword123!"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_period_start_utc_calculations() -> None:
    """Verify daily, ISO-Monday weekly, and monthly UTC boundaries."""
    # Wednesday 2026-06-10 15:30:00 UTC -> Monday was 2026-06-08 00:00:00 UTC
    ref = datetime(2026, 6, 10, 15, 30, 0, tzinfo=UTC)
    assert get_period_start_utc("daily", ref) == datetime(2026, 6, 10, 0, 0, 0, tzinfo=UTC)
    assert get_period_start_utc("weekly", ref) == datetime(2026, 6, 8, 0, 0, 0, tzinfo=UTC)
    assert get_period_start_utc("monthly", ref) == datetime(2026, 6, 1, 0, 0, 0, tzinfo=UTC)


async def test_budget_crud_validation_and_cross_user_isolation(tmp_path: Path) -> None:
    """Verify budget CRUD, validation, gateway-key ownership, isolation, and audit logs."""
    factory = await _make_session_factory(tmp_path)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            headers_a = _register_and_login(client, "budget-a@tokenguard.io")
            headers_b = _register_and_login(client, "budget-b@tokenguard.io")

            # Validation rejects non-positive limit or invalid period
            bad_limit = client.post(
                "/api/v1/budgets",
                headers=headers_a,
                json={"name": "Bad", "period": "daily", "limit_amount": "0"},
            )
            assert bad_limit.status_code == 422

            bad_period = client.post(
                "/api/v1/budgets",
                headers=headers_a,
                json={"name": "Bad", "period": "yearly", "limit_amount": "10.00"},
            )
            assert bad_period.status_code == 422

            # Create gateway key for user A
            key_resp = client.post(
                "/api/v1/gateway-keys",
                headers=headers_a,
                json={"name": "Prod Key"},
            )
            assert key_resp.status_code == 201
            key_a_id = key_resp.json()["id"]

            # User B cannot attach User A's gateway key
            cross_key = client.post(
                "/api/v1/budgets",
                headers=headers_b,
                json={
                    "name": "Hijack",
                    "gateway_key_id": key_a_id,
                    "period": "monthly",
                    "limit_amount": "50.00",
                },
            )
            assert cross_key.status_code == 404

            # User A creates valid budget
            created = client.post(
                "/api/v1/budgets",
                headers=headers_a,
                json={
                    "name": "Monthly Cap",
                    "gateway_key_id": key_a_id,
                    "period": "monthly",
                    "limit_amount": "25.00",
                    "soft_alert_ratio": "0.80",
                    "hard_stop": True,
                },
            )
            assert created.status_code == 201
            body = created.json()
            budget_id = body["id"]
            assert Decimal(body["current_spend"]) == Decimal("0")
            assert Decimal(body["remaining_amount"]) == Decimal("25.00")
            assert body["status"] == "ok"

            # User B cannot access, modify, or delete User A's budget
            assert client.get(f"/api/v1/budgets/{budget_id}", headers=headers_b).status_code == 404
            assert (
                client.patch(
                    f"/api/v1/budgets/{budget_id}",
                    headers=headers_b,
                    json={"limit_amount": "999.00"},
                ).status_code
                == 404
            )
            assert (
                client.delete(f"/api/v1/budgets/{budget_id}", headers=headers_b).status_code == 404
            )

            # User A updates & lists
            updated = client.patch(
                f"/api/v1/budgets/{budget_id}",
                headers=headers_a,
                json={"limit_amount": "50.00", "hard_stop": False},
            )
            assert updated.status_code == 200
            assert Decimal(updated.json()["limit_amount"]) == Decimal("50.00")
            assert updated.json()["hard_stop"] is False

            listed = client.get("/api/v1/budgets", headers=headers_a)
            assert listed.status_code == 200
            assert len(listed.json()) == 1

            # Delete
            assert (
                client.delete(f"/api/v1/budgets/{budget_id}", headers=headers_a).status_code == 204
            )
            assert client.get(f"/api/v1/budgets/{budget_id}", headers=headers_a).status_code == 404

        async with factory() as db:
            events = list((await db.scalars(select(AuditLog.event_type))).all())
            assert "budget.created" in events
            assert "budget.updated" in events
            assert "budget.deleted" in events
    finally:
        app.dependency_overrides.clear()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_budget_preflight_soft_alert_hard_stop_and_period_isolation(tmp_path: Path) -> None:
    """Verify soft alerts, hard-stop blocking, soft-exceeded mode, and UTC period boundaries."""
    factory = await _make_session_factory(tmp_path)
    try:
        async with factory() as db:
            user = User(email="spend@tokenguard.io", password_hash="hashed")
            db.add(user)
            await db.flush()
            key_1 = GatewayKey(
                user_id=user.id,
                name="Key 1",
                key_prefix="tg_live_aaaaaaaa",
                key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                scopes=["gateway:invoke"],
            )
            key_2 = GatewayKey(
                user_id=user.id,
                name="Key 2",
                key_prefix="tg_live_bbbbbbbb",
                key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                scopes=["gateway:invoke"],
            )
            db.add_all([key_1, key_2])
            await db.flush()

            daily_hard = Budget(
                user_id=user.id,
                gateway_key_id=key_1.id,
                name="Key 1 Daily",
                period="daily",
                limit_amount=Decimal("10.00000000"),
                soft_alert_ratio=Decimal("0.8000"),
                hard_stop=True,
                is_active=True,
            )
            monthly_soft = Budget(
                user_id=user.id,
                gateway_key_id=None,
                name="Account Monthly Soft",
                period="monthly",
                limit_amount=Decimal("5.00000000"),
                soft_alert_ratio=Decimal("0.5000"),
                hard_stop=False,
                is_active=True,
            )
            db.add_all([daily_hard, monthly_soft])
            await db.flush()

            now = datetime(2026, 6, 10, 12, 0, 0, tzinfo=UTC)

            # Yesterday's spend ($9.00) should NOT count toward today's daily budget,
            # but DOES count toward monthly_soft ($9.00 >= $5.00 -> soft exceeded, no hard block)
            db.add(
                UsageLog(
                    user_id=user.id,
                    gateway_key_id=key_1.id,
                    provider="openai",
                    model_name="gpt-4o",
                    cost_amount=Decimal("9.00000000"),
                    cost_status="complete",
                    currency="USD",
                    created_at=datetime(2026, 6, 9, 23, 0, 0, tzinfo=UTC),
                )
            )
            # Incomplete cost row should be ignored
            db.add(
                UsageLog(
                    user_id=user.id,
                    gateway_key_id=key_1.id,
                    provider="openai",
                    model_name="gpt-4o",
                    cost_amount=None,
                    cost_status="incomplete",
                    created_at=now,
                )
            )
            await db.commit()

            # Key 1 pre-flight: daily_hard has $0 today (ok), monthly_soft is exceeded_soft=True
            res1 = await evaluate_budgets_preflight(
                db, user_id=user.id, gateway_key_id=key_1.id, now=now
            )
            assert res1.budgets_checked == 2
            assert len(res1.warnings) == 1
            assert res1.warnings[0].budget_name == "Account Monthly Soft"
            assert res1.warnings[0].exceeded_soft is True

            # Add $8.50 spend today on key_1 -> triggers soft_alert on daily_hard (85% >= 80%)
            db.add(
                UsageLog(
                    user_id=user.id,
                    gateway_key_id=key_1.id,
                    provider="openai",
                    model_name="gpt-4o",
                    cost_amount=Decimal("8.50000000"),
                    cost_status="complete",
                    currency="USD",
                    created_at=now,
                )
            )
            await db.commit()

            res2 = await evaluate_budgets_preflight(
                db, user_id=user.id, gateway_key_id=key_1.id, now=now
            )
            warning_names = {w.budget_name for w in res2.warnings}
            assert warning_names == {"Key 1 Daily", "Account Monthly Soft"}

            # Add $1.50 more today on key_1 -> $10.00 >= $10.00 -> hard-stop blocks key_1
            db.add(
                UsageLog(
                    user_id=user.id,
                    gateway_key_id=key_1.id,
                    provider="openai",
                    model_name="gpt-4o",
                    cost_amount=Decimal("1.50000000"),
                    cost_status="complete",
                    currency="USD",
                    created_at=now,
                )
            )
            await db.commit()

            with pytest.raises(BudgetExceededError) as exc_info:
                await evaluate_budgets_preflight(
                    db, user_id=user.id, gateway_key_id=key_1.id, now=now
                )
            assert exc_info.value.budget_name == "Key 1 Daily"
            assert exc_info.value.current_spend == Decimal("10.00000000")

            # Key 2 is NOT blocked by key_1's scoped daily_hard budget
            res_k2 = await evaluate_budgets_preflight(
                db, user_id=user.id, gateway_key_id=key_2.id, now=now
            )
            assert res_k2.budgets_checked == 1
            assert res_k2.warnings[0].budget_name == "Account Monthly Soft"

            events = list((await db.scalars(select(AuditLog.event_type))).all())
            assert "budget.soft_alert" in events
            assert "budget.exceeded_soft" in events
            assert "budget.hard_stop_blocked" in events
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

"""Tests for RPM/TPM rate-limit rule CRUD, isolation, and Redis/memory enforcement."""

import uuid
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.redis import InMemoryCacheBackend
from app.db.models import AuditLog, GatewayKey, RateLimitRule, User
from app.main import app
from app.modules.rate_limits.service import (
    RateLimitExceededError,
    evaluate_rate_limits_preflight,
    record_rate_limit_tokens,
)


async def _make_session_factory(tmp_path: Path) -> async_sessionmaker[AsyncSession]:
    db_file = tmp_path / "rate_limits_test.db"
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


async def test_rate_limit_crud_validation_and_cross_user_isolation(tmp_path: Path) -> None:
    """Verify CRUD lifecycle, validation, gateway-key ownership, isolation, and audit logs."""
    factory = await _make_session_factory(tmp_path)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            headers_a = _register_and_login(client, "rl-a@tokenguard.io")
            headers_b = _register_and_login(client, "rl-b@tokenguard.io")

            # Reject rule with neither rpm_limit nor tpm_limit
            invalid = client.post(
                "/api/v1/rate-limits",
                headers=headers_a,
                json={"name": "Empty Rule"},
            )
            assert invalid.status_code == 422

            # Create gateway key for user A
            key_resp = client.post(
                "/api/v1/gateway-keys",
                headers=headers_a,
                json={"name": "Key A"},
            )
            assert key_resp.status_code == 201
            key_a_id = key_resp.json()["id"]

            # User B cannot attach User A's gateway key
            cross_key = client.post(
                "/api/v1/rate-limits",
                headers=headers_b,
                json={"name": "Hijack", "gateway_key_id": key_a_id, "rpm_limit": 10},
            )
            assert cross_key.status_code == 404

            # User A creates a valid rule
            created = client.post(
                "/api/v1/rate-limits",
                headers=headers_a,
                json={
                    "name": "Key A Guard",
                    "gateway_key_id": key_a_id,
                    "rpm_limit": 30,
                    "tpm_limit": 50000,
                },
            )
            assert created.status_code == 201
            rule_id = created.json()["id"]
            assert created.json()["rpm_limit"] == 30
            assert created.json()["tpm_limit"] == 50000

            # User B cannot read, update, or delete User A's rule
            assert (
                client.get(f"/api/v1/rate-limits/{rule_id}", headers=headers_b).status_code == 404
            )
            assert (
                client.patch(
                    f"/api/v1/rate-limits/{rule_id}",
                    headers=headers_b,
                    json={"rpm_limit": 999},
                ).status_code
                == 404
            )
            assert (
                client.delete(f"/api/v1/rate-limits/{rule_id}", headers=headers_b).status_code
                == 404
            )

            # User A cannot clear both limits on update
            clear_both = client.patch(
                f"/api/v1/rate-limits/{rule_id}",
                headers=headers_a,
                json={"rpm_limit": None, "tpm_limit": None},
            )
            assert clear_both.status_code == 422

            # User A updates and lists
            updated = client.patch(
                f"/api/v1/rate-limits/{rule_id}",
                headers=headers_a,
                json={"rpm_limit": 60, "is_active": False},
            )
            assert updated.status_code == 200
            assert updated.json()["rpm_limit"] == 60
            assert updated.json()["is_active"] is False

            listed = client.get("/api/v1/rate-limits", headers=headers_a)
            assert listed.status_code == 200
            assert len(listed.json()) == 1

            # Delete
            deleted = client.delete(f"/api/v1/rate-limits/{rule_id}", headers=headers_a)
            assert deleted.status_code == 204
            assert (
                client.get(f"/api/v1/rate-limits/{rule_id}", headers=headers_a).status_code == 404
            )

        async with factory() as db:
            events = list((await db.scalars(select(AuditLog.event_type))).all())
            assert "rate_limit.created" in events
            assert "rate_limit.updated" in events
            assert "rate_limit.deleted" in events
    finally:
        app.dependency_overrides.clear()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_rpm_and_tpm_enforcement_and_window_reset(tmp_path: Path) -> None:
    """Verify RPM ceiling, TPM post-flight tracking, scope filtering, and minute reset."""
    factory = await _make_session_factory(tmp_path)
    cache = InMemoryCacheBackend()
    try:
        async with factory() as db:
            user = User(email="enforce@tokenguard.io", password_hash="hashed")
            db.add(user)
            await db.flush()
            key_1 = GatewayKey(
                user_id=user.id,
                name="Primary",
                key_prefix="tg_live_11111111",
                key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                scopes=["gateway:invoke"],
            )
            key_2 = GatewayKey(
                user_id=user.id,
                name="Secondary",
                key_prefix="tg_live_22222222",
                key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                scopes=["gateway:invoke"],
            )
            db.add_all([key_1, key_2])
            await db.flush()

            # Account-wide rule: 3 RPM, 1000 TPM
            acct_rule = RateLimitRule(
                user_id=user.id,
                gateway_key_id=None,
                name="Account Default",
                rpm_limit=3,
                tpm_limit=1000,
                is_active=True,
            )
            # Key-1 specific tighter RPM rule: 2 RPM
            key1_rule = RateLimitRule(
                user_id=user.id,
                gateway_key_id=key_1.id,
                name="Key 1 Tight",
                rpm_limit=2,
                tpm_limit=None,
                is_active=True,
            )
            # Inactive rule should be ignored
            inactive_rule = RateLimitRule(
                user_id=user.id,
                gateway_key_id=None,
                name="Disabled",
                rpm_limit=1,
                tpm_limit=1,
                is_active=False,
            )
            db.add_all([acct_rule, key1_rule, inactive_rule])
            await db.commit()

            t0 = 1_800_000_010.0  # 10s into a UTC minute window

            # Request 1 on key_1 -> allowed, tightest remaining = 1 (from key1_rule)
            res1 = await evaluate_rate_limits_preflight(
                db, cache, user_id=user.id, gateway_key_id=key_1.id, now_ts=t0
            )
            assert res1.rules_checked == 2
            assert res1.rpm_limit == 2
            assert res1.rpm_remaining == 1
            assert res1.reset_seconds == 50

            # Request 2 on key_1 -> allowed, remaining = 0
            res2 = await evaluate_rate_limits_preflight(
                db, cache, user_id=user.id, gateway_key_id=key_1.id, now_ts=t0 + 1
            )
            assert res2.rpm_remaining == 0

            # Request 3 on key_1 -> blocked by Key 1 Tight (2 RPM)
            with pytest.raises(RateLimitExceededError) as exc_info:
                await evaluate_rate_limits_preflight(
                    db, cache, user_id=user.id, gateway_key_id=key_1.id, now_ts=t0 + 2
                )
            assert exc_info.value.metric == "rpm"
            assert exc_info.value.rule_name == "Key 1 Tight"
            assert exc_info.value.retry_after_seconds == 48

            # Key 2 still has 1 request left under Account Default (2/3 used by key_1)
            res3 = await evaluate_rate_limits_preflight(
                db, cache, user_id=user.id, gateway_key_id=key_2.id, now_ts=t0 + 3
            )
            assert res3.rpm_remaining == 0

            # Next minute window resets RPM counters
            t_next = t0 + 60.0
            res_next = await evaluate_rate_limits_preflight(
                db, cache, user_id=user.id, gateway_key_id=key_1.id, now_ts=t_next
            )
            assert res_next.rpm_remaining == 1

            # Record 1000 tokens -> triggers TPM block on next call in same minute
            await record_rate_limit_tokens(
                db, cache, user_id=user.id, gateway_key_id=key_1.id, tokens=1000, now_ts=t_next
            )
            with pytest.raises(RateLimitExceededError) as tpm_exc:
                await evaluate_rate_limits_preflight(
                    db, cache, user_id=user.id, gateway_key_id=key_1.id, now_ts=t_next + 1
                )
            assert tpm_exc.value.metric == "tpm"
            assert tpm_exc.value.limit == 1000
    finally:
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

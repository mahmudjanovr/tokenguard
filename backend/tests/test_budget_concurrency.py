"""Budget atomic reservation, concurrency, period isolation, recovery, and live PG tests."""

import asyncio
import base64
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
from app.core.config import settings
from app.core.database import Base
from app.core.redis import InMemoryCacheBackend
from app.core.security import encrypt_secret, generate_gateway_key, hash_password
from app.db.models import (
    Budget,
    BudgetReservation,
    GatewayKey,
    ModelPricing,
    ProviderCredential,
    RateLimitRule,
    UsageLog,
    User,
)
from app.modules.budgets.service import (
    BudgetExceededError,
    expire_stale_budget_reservations,
    finalize_budget_reservations,
    get_budget_reserved_spend,
    get_budget_spend,
    release_budget_reservations,
    reserve_budgets_preflight,
)
from app.modules.gateway.dependencies import GatewayAuthContext
from app.modules.gateway.idempotency import IdempotencyConflictError, acquire_idempotency_claim
from app.modules.gateway.proxy import execute_gateway_chat
from app.modules.gateway.schemas import GatewayChatRequest
from app.modules.providers.base import ProviderChatMessage
from tests.pg_test_utils import (
    create_isolated_pg_engine,
    generate_isolated_schema_name,
    normalize_asyncpg_url,
    validate_isolated_schema_name,
)


class _BrokenRedisCache:
    """Stub CacheBackend simulating an unreachable Redis server."""

    async def get(self, key: str) -> str | None:
        raise RedisConnectionError("Redis unavailable")

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        raise RedisConnectionError("Redis unavailable")

    async def delete(self, key: str) -> int:
        raise RedisConnectionError("Redis unavailable")

    async def incr(self, key: str, amount: int = 1) -> int:
        raise RedisConnectionError("Redis unavailable")

    async def expire(self, key: str, seconds: int) -> bool:
        raise RedisConnectionError("Redis unavailable")

    async def ttl(self, key: str) -> int:
        raise RedisConnectionError("Redis unavailable")

    async def ping(self) -> bool:
        return False

    async def aclose(self) -> None:
        return None


async def _make_sqlite_budget_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[async_sessionmaker[AsyncSession], User, GatewayKey]:
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", enc_key)

    db_file = tmp_path / "budget_conc.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user = User(
            email="budget-conc@tokenguard.io",
            password_hash=hash_password("VerySecurePassword123!"),
            is_active=True,
        )
        db.add(user)
        await db.flush()

        _, prefix, key_hash = generate_gateway_key()
        gw_key = GatewayKey(
            user_id=user.id,
            name="Budget Key",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=["gateway:invoke"],
            is_active=True,
        )
        cred = ProviderCredential(
            user_id=user.id,
            provider="openai",
            label="OpenAI",
            encrypted_api_key=encrypt_secret("sk-budget-secret"),
            key_hint="...cret",
            is_active=True,
        )
        pricing = ModelPricing(
            provider="openai",
            model_name="gpt-4o-mini",
            input_cost_per_million=Decimal("1000.00000000"),
            output_cost_per_million=Decimal("2000.00000000"),
            cached_input_cost_per_million=Decimal("500.00000000"),
            currency="USD",
            pricing_unit="per_1m_tokens",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            is_active=True,
        )
        db.add_all([gw_key, cred, pricing])
        await db.commit()
        await db.refresh(user)
        await db.refresh(gw_key)
    return factory, user, gw_key


async def test_concurrent_requests_competing_for_budget_and_exact_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify concurrent reservations never exceed hard-stop budget and honor exact boundary."""
    factory, user, gw_key = await _make_sqlite_budget_env(tmp_path, monkeypatch)
    t0 = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)

    try:
        async with factory() as db:
            budget = Budget(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                name="Tight $1 Cap",
                period="daily",
                limit_amount=Decimal("1.00000000"),
                soft_alert_ratio=Decimal("0.8000"),
                hard_stop=True,
                is_active=True,
            )
            db.add(budget)
            await db.commit()
            await db.refresh(budget)

        # 1. Two concurrent $0.60 reservations against $1.00 -> strictly 1 allowed, 1 blocked
        async def reserve_worker(amount: Decimal, at_time: datetime = t0) -> str:
            async with factory() as db:
                try:
                    await reserve_budgets_preflight(
                        db,
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        estimated_cost=amount,
                        now=at_time,
                    )
                    return "reserved"
                except BudgetExceededError:
                    return "blocked"

        two_outcomes = await asyncio.gather(
            reserve_worker(Decimal("0.60")),
            reserve_worker(Decimal("0.60")),
        )
        assert two_outcomes.count("reserved") == 1
        assert two_outcomes.count("blocked") == 1

        # Estimated reservation must NOT be counted as final usage
        async with factory() as db:
            assert await get_budget_spend(db, budget, now=t0) == Decimal("0.00000000")
            assert await get_budget_reserved_spend(db, budget, now=t0) == Decimal("0.60000000")

        # Exact boundary: $0.40 fits ($0.60 + $0.40 == $1.00), then $0.01 is blocked
        assert await reserve_worker(Decimal("0.40")) == "reserved"
        assert await reserve_worker(Decimal("0.01")) == "blocked"

        # 2. Five concurrent $0.30 reservations on a fresh $1.00 budget -> 3 allowed, 2 blocked
        t_next_day = t0 + timedelta(days=1)
        five_outcomes = await asyncio.gather(
            *(reserve_worker(Decimal("0.30"), at_time=t_next_day) for _ in range(5))
        )
        assert five_outcomes.count("reserved") == 3
        assert five_outcomes.count("blocked") == 2

        async with factory() as db:
            assert await get_budget_reserved_spend(db, budget, now=t_next_day) == Decimal(
                "0.90000000"
            )
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_budget_soft_alert_periods_lifecycle_expiry_and_late_response_safety(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify soft-alert, period isolation, idempotent finalize/release, and lease expiry."""
    factory, user, gw_key = await _make_sqlite_budget_env(tmp_path, monkeypatch)
    t_mon = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)  # Monday

    try:
        async with factory() as db:
            b_daily = Budget(
                user_id=user.id,
                name="Daily Hard",
                period="daily",
                limit_amount=Decimal("1.00000000"),
                soft_alert_ratio=Decimal("0.8000"),
                hard_stop=True,
                is_active=True,
            )
            b_weekly = Budget(
                user_id=user.id,
                name="Weekly Hard",
                period="weekly",
                limit_amount=Decimal("2.00000000"),
                soft_alert_ratio=Decimal("0.8000"),
                hard_stop=True,
                is_active=True,
            )
            b_monthly_soft = Budget(
                user_id=user.id,
                name="Monthly Soft",
                period="monthly",
                limit_amount=Decimal("0.50000000"),
                soft_alert_ratio=Decimal("0.5000"),
                hard_stop=False,
                is_active=True,
            )
            db.add_all([b_daily, b_weekly, b_monthly_soft])
            await db.commit()
            await db.refresh(b_daily)
            await db.refresh(b_weekly)
            await db.refresh(b_monthly_soft)

        # 1. Soft-alert budget exceeded ($0.80 > $0.50) still allows request with warning
        async with factory() as db:
            res = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("0.80"),
                now=t_mon,
                lease_seconds=60,
            )
        assert res.budgets_checked == 3
        assert len(res.reservation_ids) == 3
        assert any(w.budget_name == "Monthly Soft" and w.exceeded_soft for w in res.warnings)

        # 2. Release reservation -> capacity restored; duplicate release returns 0
        async with factory() as db:
            released = await release_budget_reservations(
                db,
                reservation_ids=res.reservation_ids,
                reason="provider_error",
                now=t_mon,
            )
            released_again = await release_budget_reservations(
                db,
                reservation_ids=res.reservation_ids,
                reason="provider_error",
                now=t_mon,
            )
        assert released == 3
        assert released_again == 0

        # Late finalization cannot overwrite a released reservation
        async with factory() as db:
            log = UsageLog(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                provider="openai",
                model_name="gpt-4o-mini",
                usage_source="provider_reported",
                request_status="success",
                cost_amount=Decimal("0.40000000"),
                cost_status="complete",
                currency="USD",
                created_at=t_mon,
            )
            db.add(log)
            await db.commit()
            late_fin = await finalize_budget_reservations(
                db,
                reservation_ids=res.reservation_ids,
                usage_log_id=log.id,
                actual_cost=Decimal("0.40"),
                now=t_mon,
            )
        assert late_fin == 0

        # 3. Reserve $0.50, finalize once -> duplicate finalize returns 0
        async with factory() as db:
            res2 = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("0.50"),
                now=t_mon,
            )
            fin1 = await finalize_budget_reservations(
                db,
                reservation_ids=res2.reservation_ids,
                usage_log_id=log.id,
                actual_cost=Decimal("0.40"),
                now=t_mon,
            )
            fin2 = await finalize_budget_reservations(
                db,
                reservation_ids=res2.reservation_ids,
                usage_log_id=log.id,
                actual_cost=Decimal("0.40"),
                now=t_mon,
            )
        assert fin1 == 3
        assert fin2 == 0

        # 4. Daily/weekly/monthly period isolation:
        # Reserve $0.60 on Monday (uses rest of Monday's $1.00 daily cap since $0.40 recorded).
        async with factory() as db:
            res_mon = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("0.60"),
                now=t_mon,
                lease_seconds=3600,
            )
            assert len(res_mon.reservation_ids) == 3

        # On Tuesday: daily period reset ($1.00 available!), weekly still has $0.40 + $0.60 = $1.00
        t_tue = t_mon + timedelta(days=1)
        async with factory() as db:
            assert await get_budget_reserved_spend(db, b_daily, now=t_tue) == Decimal("0.00000000")
            assert await get_budget_reserved_spend(db, b_weekly, now=t_tue) == Decimal("0.00000000")

        # 5. Process crash recovery via lease expiry
        async with factory() as db:
            abandoned = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("0.90"),
                now=t_tue,
                lease_seconds=30,
            )
            assert len(abandoned.reservation_ids) == 3

        # Before expiry: another $0.50 is blocked on daily ($0.90 + $0.50 > $1.00)
        async with factory() as db:
            with pytest.raises(BudgetExceededError):
                await reserve_budgets_preflight(
                    db,
                    user_id=user.id,
                    gateway_key_id=gw_key.id,
                    estimated_cost=Decimal("0.50"),
                    now=t_tue + timedelta(seconds=10),
                )

        # After expiry: explicit sweep marks expired and capacity is immediately restored
        after_expiry = t_tue + timedelta(seconds=60)
        async with factory() as db:
            expired_count = await expire_stale_budget_reservations(db, now=after_expiry)
            assert expired_count >= 3
            res_after = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("0.90"),
                now=after_expiry,
            )
            assert len(res_after.reservation_ids) == 3
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_actual_cost_exceeds_estimate_and_redis_unavailable_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify actual > estimate settles cleanly and gateway still enforces budgets without Redis."""
    factory, user, gw_key = await _make_sqlite_budget_env(tmp_path, monkeypatch)
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    def handler(_request: httpx.Request) -> httpx.Response:
        # 500 input ($0.50) + 500 output ($1.00) = $1.50 actual > $0.20 estimated!
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_overrun_1",
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Long reply"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 500, "completion_tokens": 500, "total_tokens": 1000},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    broken_cache = _BrokenRedisCache()
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Hi")],
        max_tokens=16,
    )

    try:
        async with factory() as db:
            db.add_all(
                [
                    Budget(
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        name="Hard $1.00",
                        period="daily",
                        limit_amount=Decimal("1.00000000"),
                        hard_stop=True,
                        is_active=True,
                    ),
                    RateLimitRule(
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        name="RPM Rule",
                        rpm_limit=10,
                        is_active=True,
                    ),
                ]
            )
            await db.commit()

        # Request 1 succeeds even with Redis down; estimated $0.20 <= $1.00, actual settles to $1.50
        async with factory() as db:
            resp, _ = await execute_gateway_chat(
                db,
                broken_cache,
                auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                payload=payload,
                http_client=client,
                now=t0,
                estimated_cost_override=Decimal("0.20"),
            )
        assert resp.cost_amount == Decimal("1.50000000")

        # Reservation must be finalized with actual_amount == $1.50
        async with factory() as db:
            res_row = await db.scalar(select(BudgetReservation))
            assert res_row is not None
            assert res_row.status == "finalized"
            assert res_row.reserved_amount == Decimal("0.20000000")
            assert res_row.actual_amount == Decimal("1.50000000")

        # Request 2 is immediately blocked by hard-stop because actual spend ($1.50) >= $1.00
        async with factory() as db:
            with pytest.raises(BudgetExceededError):
                await execute_gateway_chat(
                    db,
                    broken_cache,
                    auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                    payload=payload,
                    http_client=client,
                    now=t0 + timedelta(seconds=5),
                    estimated_cost_override=Decimal("0.10"),
                )
    finally:
        await client.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set; skipping live PostgreSQL concurrency verification",
)
async def test_postgres_live_budget_for_update_and_idempotency_uniqueness_race() -> None:
    """Verify real PostgreSQL FOR UPDATE budget locking and UniqueConstraint idempotency race.

    Runs inside an ephemeral isolated tokenguard_test_* schema created via Alembic upgrade head
    and unconditionally dropped in finally.
    """
    raw_url = os.environ["TEST_POSTGRES_URL"]
    pg_url, connect_args = normalize_asyncpg_url(raw_url)
    schema = validate_isolated_schema_name(generate_isolated_schema_name())

    admin_engine = create_async_engine(pg_url, connect_args=connect_args)
    isolated_engine = create_isolated_pg_engine(pg_url, connect_args, schema)
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))

        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        cfg.set_main_option("sqlalchemy.url", pg_url.replace("%", "%%"))
        cfg.set_main_option("tokenguard_test_schema", schema)
        if connect_args.get("ssl") == "require":
            cfg.set_main_option("tokenguard_ssl_require", "1")
        await asyncio.to_thread(command.upgrade, cfg, "head")

        factory = async_sessionmaker(
            bind=isolated_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        async with factory() as db:
            user = User(
                email="pg-conc@tokenguard.io",
                password_hash=hash_password("VerySecurePassword123!"),
                is_active=True,
            )
            db.add(user)
            await db.flush()
            _, prefix, key_hash = generate_gateway_key()
            gw_key = GatewayKey(
                user_id=user.id,
                name="PG Key",
                key_prefix=prefix,
                key_hash=key_hash,
                scopes=["gateway:invoke"],
                is_active=True,
            )
            db.add(gw_key)
            await db.flush()
            budget = Budget(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                name="PG $1 Hard Cap",
                period="daily",
                limit_amount=Decimal("1.00000000"),
                hard_stop=True,
                is_active=True,
            )
            db.add(budget)
            await db.commit()
            user_id = user.id
            gw_key_id = gw_key.id
            budget_id = budget.id

        # 1. Real PostgreSQL SELECT ... FOR UPDATE: 5 concurrent $0.30 reservations against $1.00
        async def pg_reserve_worker() -> str:
            async with factory() as db:
                try:
                    await reserve_budgets_preflight(
                        db,
                        user_id=user_id,
                        gateway_key_id=gw_key_id,
                        estimated_cost=Decimal("0.30"),
                        now=t0,
                    )
                    return "reserved"
                except BudgetExceededError:
                    return "blocked"

        budget_results = await asyncio.gather(*(pg_reserve_worker() for _ in range(5)))
        assert budget_results.count("reserved") == 3
        assert budget_results.count("blocked") == 2

        async with factory() as db:
            b_row = await db.scalar(select(Budget).where(Budget.id == budget_id))
            assert b_row is not None
            assert await get_budget_reserved_spend(db, b_row, now=t0) == Decimal("0.90000000")

        # 2. Real PostgreSQL UniqueConstraint race: 4 concurrent claims on same Idempotency-Key
        async def pg_idem_worker() -> str:
            async with factory() as db:
                try:
                    res = await acquire_idempotency_claim(
                        db,
                        user_id=user_id,
                        gateway_key_id=gw_key_id,
                        idempotency_key="pg-live-race-1",
                        request_hash="c" * 64,
                        now=t0,
                    )
                    return res.mode
                except IdempotencyConflictError as exc:
                    return exc.reason

        idem_results = await asyncio.gather(*(pg_idem_worker() for _ in range(4)))
        assert idem_results.count("acquired") == 1
        assert idem_results.count("in_progress") == 3
    finally:
        await isolated_engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin_engine.dispose()


def test_dummy_in_memory_cache_import_sanity() -> None:
    """Keep InMemoryCacheBackend import verified alongside _BrokenRedisCache."""
    assert InMemoryCacheBackend is not None

"""Concurrency, idempotency race recovery, and UTC timeline boundary tests."""

import asyncio
import os
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.core.security import encrypt_secret, hash_password
from app.db.models import ModelPricing, ProviderCredential, UsageLog, User
from app.modules.pricing import service as pricing_service
from app.modules.pricing.schemas import ModelPricingCreateRequest, ModelPricingUpdateRequest
from app.modules.pricing.service import (
    OverlappingPricingError,
    create_pricing,
    update_pricing,
)
from app.modules.providers.service import (
    ProviderCredentialNotFoundError,
    get_provider_credential,
)
from app.modules.usage.schemas import UsageRecordInput
from app.modules.usage.service import UsageOwnershipError, get_usage_timeline, record_usage
from tests.pg_test_utils import (
    create_isolated_pg_engine,
    generate_isolated_schema_name,
    normalize_asyncpg_url,
    validate_isolated_schema_name,
)


async def _make_db(tmp_path: Path) -> tuple[async_sessionmaker[AsyncSession], User]:
    db_path = tmp_path / "conc.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user = User(
            email="conc@tokenguard.io",
            password_hash=hash_password("VerySecurePassword123!"),
            is_admin=True,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return factory, user


async def test_concurrent_idempotent_usage_recording(tmp_path: Path) -> None:
    """Concurrent record_usage calls with the same idempotency_key produce exactly 1 row."""
    factory, user = await _make_db(tmp_path)

    async def worker() -> UsageLog:
        async with factory() as db:
            return await record_usage(
                db,
                UsageRecordInput(
                    user_id=user.id,
                    provider="openai",
                    model_name="gpt-4o-mini",
                    idempotency_key="race-key-1",
                    input_tokens=100,
                    output_tokens=50,
                    usage_source="provider_reported",
                ),
            )

    r1, r2 = await asyncio.gather(worker(), worker())
    assert r1.id == r2.id

    async with factory() as db:
        rows = list((await db.scalars(select(UsageLog).where(UsageLog.user_id == user.id))).all())
        assert len(rows) == 1

        # Simulate IntegrityError on commit() when a concurrent peer commits first
        original_commit = db.commit
        called = False

        async def flaky_commit() -> None:
            nonlocal called
            if not called:
                called = True
                raise IntegrityError("stmt", {}, Exception("unique constraint"))
            await original_commit()

        # Pre-seed a second key in another session, then trigger IntegrityError path
        async with factory() as peer_db:
            seeded = await record_usage(
                peer_db,
                UsageRecordInput(
                    user_id=user.id,
                    provider="openai",
                    model_name="gpt-4o-mini",
                    idempotency_key="race-key-2",
                    input_tokens=10,
                    output_tokens=5,
                    usage_source="provider_reported",
                ),
            )

        # Force db to skip pre-check by querying after peer seeded, using IntegrityError recovery
        db.commit = flaky_commit  # type: ignore[method-assign]
        orig_scalar = db.scalar
        first_lookup = True

        async def skip_precheck_once(*args: object, **kwargs: object) -> object:
            nonlocal first_lookup
            if first_lookup:
                first_lookup = False
                return None
            return await orig_scalar(*args, **kwargs)  # type: ignore[arg-type]

        db.scalar = skip_precheck_once  # type: ignore[method-assign]
        recovered = await record_usage(
            db,
            UsageRecordInput(
                user_id=user.id,
                provider="openai",
                model_name="gpt-4o-mini",
                idempotency_key="race-key-2",
                input_tokens=10,
                output_tokens=5,
                usage_source="provider_reported",
            ),
        )
        assert recovered.id == seeded.id
    await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_concurrent_overlapping_pricing_creation(tmp_path: Path) -> None:
    """Concurrent overlapping pricing creations allow exactly one valid record."""
    factory, user = await _make_db(tmp_path)

    async def create_one(eff_from: datetime) -> ModelPricing | str:
        async with factory() as db:
            try:
                return await create_pricing(
                    db,
                    actor_user_id=user.id,
                    payload=ModelPricingCreateRequest(
                        provider="openai",
                        model_name="gpt-4o-mini",
                        input_cost_per_million=Decimal("0.15"),
                        output_cost_per_million=Decimal("0.60"),
                        effective_from=eff_from,
                    ),
                )
            except OverlappingPricingError:
                return "overlap"

    res1, res2 = await asyncio.gather(
        create_one(datetime(2026, 1, 1, tzinfo=UTC)),
        create_one(datetime(2026, 1, 15, tzinfo=UTC)),
    )
    outcomes = [res1, res2]
    assert sum(isinstance(x, ModelPricing) for x in outcomes) == 1
    assert outcomes.count("overlap") == 1
    await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_concurrent_pricing_updates(tmp_path: Path) -> None:
    """Concurrent pricing updates serialize cleanly without corrupting intervals."""
    factory, user = await _make_db(tmp_path)
    async with factory() as db:
        initial = await create_pricing(
            db,
            actor_user_id=user.id,
            payload=ModelPricingCreateRequest(
                provider="anthropic",
                model_name="claude-sonnet-4",
                input_cost_per_million=Decimal("3.00"),
                output_cost_per_million=Decimal("15.00"),
                effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            ),
        )

    async def bump(rate: Decimal, eff_from: datetime) -> ModelPricing | str:
        async with factory() as db:
            try:
                return await update_pricing(
                    db,
                    pricing_id=initial.id,
                    actor_user_id=user.id,
                    payload=ModelPricingUpdateRequest(
                        input_cost_per_million=rate,
                        effective_from=eff_from,
                    ),
                )
            except OverlappingPricingError:
                return "overlap"

    r1, r2 = await asyncio.gather(
        bump(Decimal("4.00"), datetime(2026, 2, 1, tzinfo=UTC)),
        bump(Decimal("5.00"), datetime(2026, 3, 1, tzinfo=UTC)),
    )
    outcomes = [r1, r2]
    assert sum(isinstance(x, ModelPricing) for x in outcomes) == 1
    assert outcomes.count("overlap") == 1
    async with factory() as db:
        rows = list(
            (
                await db.scalars(
                    select(ModelPricing).order_by(ModelPricing.effective_from.asc())
                )
            ).all()
        )
        assert len(rows) == 2
        assert rows[0].effective_to == rows[1].effective_from
    await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_utc_midnight_timeline_boundaries(tmp_path: Path) -> None:
    """Timeline buckets strictly by UTC date even for non-UTC timezone-aware inputs."""
    factory, user = await _make_db(tmp_path)
    tz_plus_3 = timezone(timedelta(hours=3))

    async with factory() as db:
        # 2026-06-01T23:59:59Z -> 2026-06-01
        await record_usage(
            db,
            UsageRecordInput(
                user_id=user.id,
                provider="openai",
                model_name="gpt-4o-mini",
                input_tokens=10,
                output_tokens=5,
                usage_source="provider_reported",
                created_at=datetime(2026, 6, 1, 23, 59, 59, tzinfo=UTC),
            ),
        )
        # 2026-06-02T01:30:00+03:00 == 2026-06-01T22:30:00Z -> 2026-06-01
        await record_usage(
            db,
            UsageRecordInput(
                user_id=user.id,
                provider="openai",
                model_name="gpt-4o-mini",
                input_tokens=20,
                output_tokens=10,
                usage_source="provider_reported",
                created_at=datetime(2026, 6, 2, 1, 30, 0, tzinfo=tz_plus_3),
            ),
        )
        # 2026-06-02T00:00:00Z -> 2026-06-02
        await record_usage(
            db,
            UsageRecordInput(
                user_id=user.id,
                provider="openai",
                model_name="gpt-4o-mini",
                input_tokens=30,
                output_tokens=15,
                usage_source="provider_reported",
                created_at=datetime(2026, 6, 2, 0, 0, 0, tzinfo=UTC),
            ),
        )

        timeline = await get_usage_timeline(db, user_id=user.id)
        by_day = {pt.date: pt.total_requests for pt in timeline}
        assert by_day == {"2026-06-01": 2, "2026-06-02": 1}
    await factory.kw["bind"].dispose()  # type: ignore[union-attr]


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"),
    reason="Set TEST_POSTGRES_URL to a dedicated Neon dev branch to run live PostgreSQL tests",
)
async def test_postgres_advisory_lock_and_utc_timeline_live() -> None:
    """Verify isolated migrations, pg_advisory_xact_lock, idempotency, UTC, and isolation."""
    from alembic.config import Config

    from alembic import command

    pg_url, connect_args = normalize_asyncpg_url(os.environ["TEST_POSTGRES_URL"])
    schema_name = validate_isolated_schema_name(generate_isolated_schema_name())

    admin_engine = create_async_engine(pg_url, connect_args=connect_args)
    isolated_engine = create_isolated_pg_engine(pg_url, connect_args, schema_name)
    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema_name}"))

        # Verify connection search_path is strictly isolated before running anything
        async with isolated_engine.connect() as conn:
            current = await conn.scalar(text("SELECT current_schema()"))
            assert current == schema_name, f"Isolation check failed: {current!r} != {schema_name!r}"

        backend_dir = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        cfg.set_main_option("sqlalchemy.url", pg_url.replace("%", "%%"))
        cfg.set_main_option("tokenguard_test_schema", schema_name)
        if connect_args.get("ssl") == "require":
            cfg.set_main_option("tokenguard_ssl_require", "1")

        await asyncio.to_thread(command.upgrade, cfg, "head")
        await asyncio.to_thread(command.downgrade, cfg, "-1")
        await asyncio.to_thread(command.upgrade, cfg, "head")

        factory = async_sessionmaker(
            bind=isolated_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

        # Bypass in-process _LOCAL_PRICING_LOCKS in this test so concurrent coroutines
        # contend directly on PostgreSQL's pg_advisory_xact_lock across separate connections.
        class _PerCallLockMap(dict[tuple[str, str], asyncio.Lock]):
            def setdefault(
                self,
                key: tuple[str, str],
                default: asyncio.Lock | None = None,
            ) -> asyncio.Lock:
                return asyncio.Lock()

        lock_calls = 0
        orig_lock_key = pricing_service._advisory_lock_key
        orig_local_locks = pricing_service._LOCAL_PRICING_LOCKS

        def spy_lock_key(provider: str, model_name: str) -> int:
            nonlocal lock_calls
            lock_calls += 1
            return orig_lock_key(provider, model_name)

        pricing_service._advisory_lock_key = spy_lock_key  # type: ignore[assignment]
        pricing_service._LOCAL_PRICING_LOCKS = _PerCallLockMap()
        try:
            async with factory() as db:
                user_a = User(
                    email=f"pg-a-{schema_name}@tokenguard.io",
                    password_hash=hash_password("VerySecurePassword123!"),
                    is_admin=True,
                )
                user_b = User(
                    email=f"pg-b-{schema_name}@tokenguard.io",
                    password_hash=hash_password("VerySecurePassword123!"),
                    is_admin=False,
                )
                db.add_all([user_a, user_b])
                await db.commit()
                await db.refresh(user_a)
                await db.refresh(user_b)

                # Verify cross-connection advisory lock exclusion directly
                lock_key = orig_lock_key("openai", "gpt-4o-mini")
                async with factory() as conn1, factory() as conn2, conn1.begin():
                    await conn1.execute(
                        text("SELECT pg_advisory_xact_lock(:key)"),
                        {"key": lock_key},
                    )
                    async with conn2.begin():
                        acquired = await conn2.scalar(
                            text("SELECT pg_try_advisory_xact_lock(:key)"),
                            {"key": lock_key},
                        )
                        assert acquired is False

                # 1. Concurrent overlapping pricing creation (racing on PostgreSQL lock)
                async def create_overlap(eff_from: datetime) -> ModelPricing | str:
                    async with factory() as s:
                        try:
                            return await create_pricing(
                                s,
                                actor_user_id=user_a.id,
                                payload=ModelPricingCreateRequest(
                                    provider="openai",
                                    model_name="gpt-4o-mini",
                                    input_cost_per_million=Decimal("0.15"),
                                    output_cost_per_million=Decimal("0.60"),
                                    effective_from=eff_from,
                                ),
                            )
                        except OverlappingPricingError:
                            return "overlap"

                p1, p2 = await asyncio.gather(
                    create_overlap(datetime(2026, 1, 1, tzinfo=UTC)),
                    create_overlap(datetime(2026, 1, 15, tzinfo=UTC)),
                )
                assert sum(isinstance(x, ModelPricing) for x in (p1, p2)) == 1
                assert [p1, p2].count("overlap") == 1
                winner = p1 if isinstance(p1, ModelPricing) else p2
                assert isinstance(winner, ModelPricing)

                # 2. Concurrent pricing updates (racing on PostgreSQL lock)
                async def bump_rate(rate: Decimal, eff_from: datetime) -> ModelPricing | str:
                    async with factory() as s:
                        try:
                            return await update_pricing(
                                s,
                                pricing_id=winner.id,
                                actor_user_id=user_a.id,
                                payload=ModelPricingUpdateRequest(
                                    input_cost_per_million=rate,
                                    effective_from=eff_from,
                                ),
                            )
                        except OverlappingPricingError:
                            return "overlap"

                u1, u2 = await asyncio.gather(
                    bump_rate(Decimal("0.20"), datetime(2026, 2, 1, tzinfo=UTC)),
                    bump_rate(Decimal("0.25"), datetime(2026, 3, 1, tzinfo=UTC)),
                )
                assert sum(isinstance(x, ModelPricing) for x in (u1, u2)) == 1
                assert [u1, u2].count("overlap") == 1
                assert lock_calls >= 4

                # 3. Concurrent usage idempotency
                async def record_once() -> UsageLog:
                    async with factory() as s:
                        return await record_usage(
                            s,
                            UsageRecordInput(
                                user_id=user_a.id,
                                provider="openai",
                                model_name="gpt-4o-mini",
                                idempotency_key="pg-idem-1",
                                input_tokens=100,
                                output_tokens=50,
                                usage_source="provider_reported",
                            ),
                        )

                rec1, rec2 = await asyncio.gather(record_once(), record_once())
                assert rec1.id == rec2.id

                # 4. UTC timeline boundary under transaction-local Asia/Tashkent (PgBouncer-safe)
                await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=user_a.id,
                        provider="openai",
                        model_name="gpt-4o-mini",
                        input_tokens=10,
                        output_tokens=5,
                        usage_source="provider_reported",
                        created_at=datetime(2026, 6, 1, 22, 30, 0, tzinfo=UTC),
                    ),
                )
                async with factory() as tz_db, tz_db.begin():
                    await tz_db.execute(text("SET LOCAL TIME ZONE 'Asia/Tashkent'"))
                    timeline = await get_usage_timeline(tz_db, user_id=user_a.id)
                    assert any(pt.date == "2026-06-01" for pt in timeline)

                # 5. User/credential ownership isolation
                cred_a = ProviderCredential(
                    user_id=user_a.id,
                    provider="openai",
                    label="pg-cred",
                    encrypted_api_key=encrypt_secret("sk-pg-test", key=os.urandom(32)),
                    key_hint="...test",
                )
                db.add(cred_a)
                await db.commit()
                await db.refresh(cred_a)

                with pytest.raises(ProviderCredentialNotFoundError):
                    await get_provider_credential(
                        db,
                        user_id=user_b.id,
                        credential_id=cred_a.id,
                    )
                with pytest.raises(UsageOwnershipError):
                    await record_usage(
                        db,
                        UsageRecordInput(
                            user_id=user_b.id,
                            provider="openai",
                            model_name="gpt-4o-mini",
                            provider_credential_id=cred_a.id,
                        ),
                    )
        finally:
            pricing_service._advisory_lock_key = orig_lock_key  # type: ignore[assignment]
            pricing_service._LOCAL_PRICING_LOCKS = orig_local_locks
    finally:
        try:
            await isolated_engine.dispose()
        finally:
            try:
                async with admin_engine.begin() as conn:
                    await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE"))
            finally:
                await admin_engine.dispose()

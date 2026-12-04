"""Tests for usage recording, idempotency, snapshots, analytics, and ownership isolation."""

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.database import Base, get_db
from app.core.security import encrypt_secret, generate_gateway_key
from app.db.models import GatewayKey, ProviderCredential, User
from app.main import app
from app.modules.pricing.schemas import ModelPricingCreateRequest, ModelPricingUpdateRequest
from app.modules.pricing.service import create_pricing, update_pricing
from app.modules.usage.schemas import UsageRecordInput
from app.modules.usage.service import UsageOwnershipError, record_usage


async def _setup_usage_api(
    tmp_path: Path,
) -> tuple[TestClient, async_sessionmaker[AsyncSession], AsyncEngine]:
    db_path = tmp_path / "usage_api.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app), session_factory, engine


def _login(client: TestClient, email: str) -> dict[str, str]:
    client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "VerySecurePassword123!"},
    )
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "VerySecurePassword123!"},
    )
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_usage_idempotency_snapshots_analytics_and_isolation(tmp_path: Path) -> None:
    """Verify idempotency, pricing snapshot immutability, UTC filters, pagination, and isolation."""
    client, session_factory, engine = await _setup_usage_api(tmp_path)
    try:
        with client:
            headers_a = _login(client, "alice@tokenguard.io")
            headers_b = _login(client, "bob@tokenguard.io")

            async with session_factory() as db:
                alice = await db.scalar(select(User).where(User.email == "alice@tokenguard.io"))
                bob = await db.scalar(select(User).where(User.email == "bob@tokenguard.io"))
                assert alice is not None and bob is not None

                # Create pricing: $0.15/1M input, $0.60/1M output
                pricing = await create_pricing(
                    db,
                    actor_user_id=alice.id,
                    payload=ModelPricingCreateRequest(
                        provider="openai",
                        model_name="gpt-4o-mini",
                        input_cost_per_million=Decimal("0.15"),
                        output_cost_per_million=Decimal("0.60"),
                        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
                        source_url="https://openai.com/api/pricing/",
                    ),
                )

                # 1. Record usage on 2026-06-01 with idempotency_key
                u1 = await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=alice.id,
                        provider="openai",
                        model_name="gpt-4o-mini",
                        request_id="req-1",
                        idempotency_key="idem-1",
                        input_tokens=1_000_000,
                        output_tokens=500_000,
                        total_tokens=1_500_000,
                        usage_source="provider_reported",
                        created_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
                    ),
                )
                # Duplicate idempotency_key returns existing record, no duplicate row
                u1_dup = await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=alice.id,
                        provider="openai",
                        model_name="gpt-4o-mini",
                        idempotency_key="idem-1",
                        input_tokens=9_999_999,
                        output_tokens=9_999_999,
                        usage_source="provider_reported",
                    ),
                )
                assert u1_dup.id == u1.id
                assert u1.cost_amount == Decimal("0.45000000")
                assert u1.pricing_snapshot is not None
                assert Decimal(u1.pricing_snapshot["input_cost_per_million"]) == Decimal("0.15")

                # 2. Update pricing; historical u1 cost must remain 0.45000000
                await update_pricing(
                    db,
                    pricing_id=pricing.id,
                    actor_user_id=alice.id,
                    payload=ModelPricingUpdateRequest(input_cost_per_million=Decimal("1.00")),
                )
                await db.refresh(u1)
                assert u1.cost_amount == Decimal("0.45000000")

                # 3. Record usage on 2026-06-02 with missing usage (incomplete cost)
                await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=alice.id,
                        provider="anthropic",
                        model_name="claude-sonnet-4-20250514",
                        idempotency_key="idem-2",
                        input_tokens=None,
                        output_tokens=None,
                        usage_source="missing",
                        created_at=datetime(2026, 6, 2, 10, 0, tzinfo=UTC),
                    ),
                )

                # 4. Record Bob's usage with same idempotency_key (user-scoped uniqueness)
                u_bob = await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=bob.id,
                        provider="openai",
                        model_name="gpt-4o-mini",
                        idempotency_key="idem-1",
                        input_tokens=100,
                        output_tokens=50,
                        total_tokens=150,
                        usage_source="provider_reported",
                        created_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
                    ),
                )
                assert u_bob.id != u1.id

            # 5. Pagination & filtering for Alice
            page1 = client.get("/api/v1/usage?limit=1&offset=0", headers=headers_a)
            assert page1.status_code == 200
            assert page1.json()["total"] == 2
            assert len(page1.json()["items"]) == 1

            # UTC date boundary filter (only 2026-06-01)
            june1 = client.get(
                "/api/v1/usage?start_date=2026-06-01T00:00:00Z&end_date=2026-06-01T23:59:59Z",
                headers=headers_a,
            )
            assert june1.status_code == 200
            assert june1.json()["total"] == 1
            assert june1.json()["items"][0]["provider"] == "openai"

            # Summary shows incomplete cost flag & excludes missing from known_cost_total
            summary = client.get("/api/v1/usage/summary", headers=headers_a).json()
            assert summary["total_requests"] == 2
            assert summary["complete_cost_requests"] == 1
            assert summary["incomplete_cost_requests"] == 1
            assert summary["has_incomplete_costs"] is True
            assert summary["missing_usage_requests"] == 1
            assert Decimal(summary["known_cost_total"]) == Decimal("0.45000000")

            # By-provider & by-model & timeline
            by_prov = client.get("/api/v1/usage/by-provider", headers=headers_a).json()
            assert len(by_prov) == 2
            by_model = client.get(
                "/api/v1/usage/by-model?provider=openai",
                headers=headers_a,
            ).json()
            assert len(by_model) == 1
            assert by_model[0]["model_name"] == "gpt-4o-mini"

            timeline = client.get("/api/v1/usage/timeline", headers=headers_a).json()
            assert [p["date"] for p in timeline] == ["2026-06-01", "2026-06-02"]

            # Cross-user isolation: Bob sees only his 1 record
            bob_summary = client.get("/api/v1/usage/summary", headers=headers_b).json()
            assert bob_summary["total_requests"] == 1
            assert bob_summary["known_total_tokens"] == 150

            # Empty date range returns clean zeros
            empty_summary = client.get(
                "/api/v1/usage/summary?start_date=2025-01-01T00:00:00Z&end_date=2025-01-02T00:00:00Z",
                headers=headers_a,
            ).json()
            assert empty_summary["total_requests"] == 0
            assert Decimal(empty_summary["known_cost_total"]) == Decimal("0")
            assert empty_summary["costs_by_currency"] == []
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_multi_currency_analytics_ownership_and_pagination(tmp_path: Path) -> None:
    """Verify currency-separated totals, credential/key ownership, and deterministic pagination."""
    import os
    import uuid

    import pytest

    client, session_factory, engine = await _setup_usage_api(tmp_path)
    try:
        with client:
            headers_a = _login(client, "multi-a@tokenguard.io")
            _login(client, "multi-b@tokenguard.io")

            async with session_factory() as db:
                user_a = await db.scalar(select(User).where(User.email == "multi-a@tokenguard.io"))
                user_b = await db.scalar(select(User).where(User.email == "multi-b@tokenguard.io"))
                assert user_a is not None and user_b is not None

                # Create USD and EUR pricing
                await create_pricing(
                    db,
                    actor_user_id=user_a.id,
                    payload=ModelPricingCreateRequest(
                        provider="openai",
                        model_name="gpt-4o-mini",
                        input_cost_per_million=Decimal("1.00"),
                        output_cost_per_million=Decimal("2.00"),
                        currency="USD",
                        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
                    ),
                )
                await create_pricing(
                    db,
                    actor_user_id=user_a.id,
                    payload=ModelPricingCreateRequest(
                        provider="anthropic",
                        model_name="claude-eu",
                        input_cost_per_million=Decimal("3.00"),
                        output_cost_per_million=Decimal("6.00"),
                        currency="EUR",
                        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
                    ),
                )

                # Ownership checks for provider_credential_id and gateway_key_id
                cred_a = ProviderCredential(
                    user_id=user_a.id,
                    provider="openai",
                    label="a",
                    encrypted_api_key=encrypt_secret("sk-a", key=os.urandom(32)),
                    key_hint="...sk-a",
                )
                cred_b = ProviderCredential(
                    user_id=user_b.id,
                    provider="openai",
                    label="b",
                    encrypted_api_key=encrypt_secret("sk-b", key=os.urandom(32)),
                    key_hint="...sk-b",
                )
                _, prefix_a, hash_a = generate_gateway_key()
                key_a = GatewayKey(
                    user_id=user_a.id,
                    name="ka",
                    key_prefix=prefix_a,
                    key_hash=hash_a,
                )
                _, prefix_b, hash_b = generate_gateway_key()
                key_b_revoked = GatewayKey(
                    user_id=user_a.id,
                    name="krev",
                    key_prefix=prefix_b,
                    key_hash=hash_b,
                    is_active=False,
                )
                db.add_all([cred_a, cred_b, key_a, key_b_revoked])
                await db.commit()

                # Cross-user credential rejected
                with pytest.raises(UsageOwnershipError):
                    await record_usage(
                        db,
                        UsageRecordInput(
                            user_id=user_a.id,
                            provider="openai",
                            model_name="gpt-4o-mini",
                            provider_credential_id=cred_b.id,
                        ),
                    )
                # Nonexistent credential rejected
                with pytest.raises(UsageOwnershipError):
                    await record_usage(
                        db,
                        UsageRecordInput(
                            user_id=user_a.id,
                            provider="openai",
                            model_name="gpt-4o-mini",
                            provider_credential_id=uuid.uuid4(),
                        ),
                    )
                # Revoked/inactive gateway key rejected
                with pytest.raises(UsageOwnershipError):
                    await record_usage(
                        db,
                        UsageRecordInput(
                            user_id=user_a.id,
                            provider="openai",
                            model_name="gpt-4o-mini",
                            gateway_key_id=key_b_revoked.id,
                        ),
                    )

                # Record 3 usage rows with identical timestamp (USD x2, EUR x1)
                same_ts = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
                await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=user_a.id,
                        provider="openai",
                        model_name="gpt-4o-mini",
                        provider_credential_id=cred_a.id,
                        gateway_key_id=key_a.id,
                        input_tokens=1_000_000,
                        output_tokens=0,
                        usage_source="provider_reported",
                        created_at=same_ts,
                    ),
                )
                await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=user_a.id,
                        provider="openai",
                        model_name="gpt-4o-mini",
                        input_tokens=0,
                        output_tokens=1_000_000,
                        usage_source="provider_reported",
                        created_at=same_ts,
                    ),
                )
                await record_usage(
                    db,
                    UsageRecordInput(
                        user_id=user_a.id,
                        provider="anthropic",
                        model_name="claude-eu",
                        input_tokens=1_000_000,
                        output_tokens=0,
                        usage_source="provider_reported",
                        created_at=same_ts,
                    ),
                )

            # Summary separates USD ($3.00) and EUR (€3.00) and sets known_cost_total=None
            summary = client.get("/api/v1/usage/summary", headers=headers_a).json()
            assert summary["known_cost_total"] is None
            assert summary["currency"] is None
            by_curr = {
                c["currency"]: Decimal(c["known_cost_total"])
                for c in summary["costs_by_currency"]
            }
            assert by_curr == {"EUR": Decimal("3.00000000"), "USD": Decimal("3.00000000")}

            # Deterministic pagination with identical timestamps (no duplicates or skips)
            p1 = client.get("/api/v1/usage?limit=2&offset=0", headers=headers_a).json()
            p2 = client.get("/api/v1/usage?limit=2&offset=2", headers=headers_a).json()
            ids = [item["id"] for item in p1["items"]] + [item["id"] for item in p2["items"]]
            assert len(ids) == 3
            assert len(set(ids)) == 3
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()

"""Tests for Decimal cost calculations, cached token billing, and pricing API RBAC."""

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
from app.db.models import User
from app.main import app
from app.modules.pricing.calculator import (
    InvalidUsageCostInputError,
    PricingRates,
    calculate_usage_cost,
)


def test_decimal_cost_calculation_and_cached_tokens() -> None:
    """Verify exact Decimal arithmetic, cached token non-double-counting, and zero vs missing."""
    rates = PricingRates(
        input_cost_per_million=Decimal("0.30"),
        output_cost_per_million=Decimal("2.50"),
        cached_input_cost_per_million=Decimal("0.03"),
    )
    # 1,000,000 total input including 400,000 cached => 600,000 billable input + 400,000 cached
    # input: 0.6 * 0.30 = 0.18; cached: 0.4 * 0.03 = 0.012; output: 0.2 * 2.50 = 0.50 => 0.692
    res = calculate_usage_cost(
        input_tokens=1_000_000,
        output_tokens=200_000,
        cached_input_tokens=400_000,
        pricing=rates,
        input_includes_cached=True,
    )
    assert res.cost_status == "complete"
    assert res.billable_input_tokens == 600_000
    assert res.cost_amount == Decimal("0.69200000")

    # Anthropic-style where input_tokens excludes cached tokens
    res_excl = calculate_usage_cost(
        input_tokens=600_000,
        output_tokens=200_000,
        cached_input_tokens=400_000,
        pricing=rates,
        input_includes_cached=False,
    )
    assert res_excl.cost_amount == Decimal("0.69200000")

    # Zero tokens -> complete $0.00000000 (distinct from missing)
    res_zero = calculate_usage_cost(
        input_tokens=0,
        output_tokens=0,
        cached_input_tokens=0,
        pricing=rates,
    )
    assert res_zero.cost_status == "complete"
    assert res_zero.cost_amount == Decimal("0.00000000")


def test_missing_cached_pricing_and_missing_usage_mark_incomplete() -> None:
    """Missing cached pricing or missing token counts never invent zero cost."""
    rates_no_cache = PricingRates(
        input_cost_per_million=Decimal("0.15"),
        output_cost_per_million=Decimal("0.60"),
        cached_input_cost_per_million=None,
    )
    # Cached tokens present but cached rate missing -> incomplete
    res = calculate_usage_cost(
        input_tokens=1000,
        output_tokens=500,
        cached_input_tokens=200,
        pricing=rates_no_cache,
    )
    assert res.cost_status == "incomplete"
    assert res.cost_amount is None
    assert res.incomplete_reason == "missing_cached_input_pricing"

    # Missing token usage -> incomplete
    res_missing = calculate_usage_cost(
        input_tokens=None,
        output_tokens=500,
        cached_input_tokens=None,
        pricing=rates_no_cache,
    )
    assert res_missing.cost_status == "incomplete"
    assert res_missing.cost_amount is None
    assert res_missing.incomplete_reason == "missing_token_usage"

    # Missing pricing -> incomplete
    res_no_price = calculate_usage_cost(
        input_tokens=100,
        output_tokens=50,
        cached_input_tokens=0,
        pricing=None,
    )
    assert res_no_price.cost_status == "incomplete"
    assert res_no_price.cost_amount is None


async def _setup_pricing_api(
    tmp_path: Path,
) -> tuple[TestClient, async_sessionmaker[AsyncSession], AsyncEngine]:
    db_path = tmp_path / "pricing_api.db"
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


async def test_pricing_api_admin_rbac_and_slash_model_lookup(tmp_path: Path) -> None:
    """Ordinary users cannot mutate global pricing; admins can create/update."""
    client, session_factory, engine = await _setup_pricing_api(tmp_path)
    try:
        with client:
            user_headers = _login(client, "user@tokenguard.io")
            admin_headers = _login(client, "admin@tokenguard.io")

            async with session_factory() as db:
                admin = await db.scalar(select(User).where(User.email == "admin@tokenguard.io"))
                assert admin is not None
                admin.is_admin = True
                await db.commit()

            payload = {
                "provider": "openrouter",
                "model_name": "openai/gpt-4o-mini",
                "input_cost_per_million": "0.15000000",
                "output_cost_per_million": "0.60000000",
                "effective_from": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                "source_url": "https://openrouter.ai/models",
            }
            # Ordinary user blocked with 403
            assert (
                client.post("/api/v1/pricing", headers=user_headers, json=payload).status_code
                == 403
            )

            # Admin creates pricing
            created = client.post("/api/v1/pricing", headers=admin_headers, json=payload)
            assert created.status_code == 201
            pricing_id = created.json()["id"]

            # Ordinary user blocked from PUT
            assert (
                client.put(
                    f"/api/v1/pricing/{pricing_id}",
                    headers=user_headers,
                    json={"input_cost_per_million": "0.99"},
                ).status_code
                == 403
            )

            # Both users can read list and slash-containing model_id lookup
            listed = client.get("/api/v1/pricing?provider=openrouter", headers=user_headers)
            assert listed.status_code == 200
            assert len(listed.json()) == 1

            lookup = client.get(
                "/api/v1/pricing/openrouter/openai/gpt-4o-mini",
                headers=user_headers,
            )
            assert lookup.status_code == 200
            assert Decimal(lookup.json()["input_cost_per_million"]) == Decimal("0.15000000")

            # Admin rate change via PUT creates a new version and closes old effective_to
            versioned = client.put(
                f"/api/v1/pricing/{pricing_id}",
                headers=admin_headers,
                json={
                    "input_cost_per_million": "0.25000000",
                    "effective_from": datetime(2026, 2, 1, tzinfo=UTC).isoformat(),
                },
            )
            assert versioned.status_code == 200
            assert versioned.json()["id"] != pricing_id
            assert Decimal(versioned.json()["input_cost_per_million"]) == Decimal("0.25000000")

            # Both historical and new pricing rows are preserved
            all_rows = client.get(
                "/api/v1/pricing?provider=openrouter&active_only=false",
                headers=admin_headers,
            ).json()
            assert len(all_rows) == 2

            # Overlapping interval rejected with 409; invalid effective_to <= effective_from -> 422
            overlap = client.post(
                "/api/v1/pricing",
                headers=admin_headers,
                json={
                    "provider": "openrouter",
                    "model_name": "openai/gpt-4o-mini",
                    "input_cost_per_million": "0.30",
                    "output_cost_per_million": "0.80",
                    "effective_from": datetime(2026, 2, 15, tzinfo=UTC).isoformat(),
                },
            )
            assert overlap.status_code == 409

            invalid_dates = client.post(
                "/api/v1/pricing",
                headers=admin_headers,
                json={
                    "provider": "openai",
                    "model_name": "gpt-4o",
                    "input_cost_per_million": "2.50",
                    "output_cost_per_million": "10.00",
                    "effective_from": datetime(2026, 3, 1, tzinfo=UTC).isoformat(),
                    "effective_to": datetime(2026, 3, 1, tzinfo=UTC).isoformat(),
                },
            )
            assert invalid_dates.status_code == 422

            # Adjacent non-overlapping intervals [2026-01-01, 2026-02-01) and [2026-02-01, None)
            adj1 = client.post(
                "/api/v1/pricing",
                headers=admin_headers,
                json={
                    "provider": "openai",
                    "model_name": "gpt-4o",
                    "input_cost_per_million": "2.50",
                    "output_cost_per_million": "10.00",
                    "effective_from": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                    "effective_to": datetime(2026, 2, 1, tzinfo=UTC).isoformat(),
                },
            )
            assert adj1.status_code == 201
            adj2 = client.post(
                "/api/v1/pricing",
                headers=admin_headers,
                json={
                    "provider": "openai",
                    "model_name": "gpt-4o",
                    "input_cost_per_million": "2.00",
                    "output_cost_per_million": "8.00",
                    "effective_from": datetime(2026, 2, 1, tzinfo=UTC).isoformat(),
                },
            )
            assert adj2.status_code == 201
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


def test_cost_calculator_validation_rules_and_rounding() -> None:
    """Reject negative tokens/prices, cached > input, unsupported units, and currency mismatch."""
    import pytest

    valid_rates = PricingRates(
        input_cost_per_million=Decimal("1.00"),
        output_cost_per_million=Decimal("2.00"),
        cached_input_cost_per_million=Decimal("0.10"),
        currency="USD",
    )

    for kwargs in [
        {"input_tokens": -1, "output_tokens": 0, "cached_input_tokens": 0},
        {"input_tokens": 0, "output_tokens": -1, "cached_input_tokens": 0},
        {"input_tokens": 10, "output_tokens": 0, "cached_input_tokens": -1},
        {"input_tokens": 10, "output_tokens": 0, "cached_input_tokens": 11},
    ]:
        with pytest.raises(InvalidUsageCostInputError):
            calculate_usage_cost(pricing=valid_rates, input_includes_cached=True, **kwargs)  # type: ignore[arg-type]

    with pytest.raises(InvalidUsageCostInputError, match="negative"):
        calculate_usage_cost(
            input_tokens=10,
            output_tokens=10,
            cached_input_tokens=0,
            pricing=PricingRates(
                input_cost_per_million=Decimal("-0.01"),
                output_cost_per_million=Decimal("1.00"),
                cached_input_cost_per_million=None,
            ),
        )

    with pytest.raises(InvalidUsageCostInputError, match="Unsupported pricing_unit"):
        calculate_usage_cost(
            input_tokens=10,
            output_tokens=10,
            cached_input_tokens=0,
            pricing=PricingRates(
                input_cost_per_million=Decimal("1.00"),
                output_cost_per_million=Decimal("1.00"),
                cached_input_cost_per_million=None,
                pricing_unit="per_1k_tokens",
            ),
        )

    with pytest.raises(InvalidUsageCostInputError, match="Currency mismatch"):
        calculate_usage_cost(
            input_tokens=10,
            output_tokens=10,
            cached_input_tokens=0,
            pricing=valid_rates,
            expected_currency="EUR",
        )

    # ROUND_HALF_UP boundary at 8th decimal place:
    # 1 input token * 0.005 / 1_000_000 = 0.000000005 -> 0.00000001
    res = calculate_usage_cost(
        input_tokens=1,
        output_tokens=0,
        cached_input_tokens=0,
        pricing=PricingRates(
            input_cost_per_million=Decimal("0.005"),
            output_cost_per_million=Decimal("0"),
            cached_input_cost_per_million=None,
        ),
    )
    assert res.cost_amount == Decimal("0.00000001")

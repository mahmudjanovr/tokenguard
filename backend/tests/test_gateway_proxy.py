"""End-to-end tests for Central AI Gateway proxy authentication, policies, and telemetry."""

import base64
import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.redis import InMemoryCacheBackend
from app.db.models import ModelPricing, UsageLog
from app.main import app
from app.modules.gateway.dependencies import get_gateway_cache, get_provider_http_client


async def _make_session_factory(tmp_path: Path) -> async_sessionmaker[AsyncSession]:
    db_file = tmp_path / "gateway_proxy_test.db"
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


async def test_gateway_chat_end_to_end_auth_rate_limits_budgets_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify full gateway flow: auth, scopes, rate limits, budgets, providers, and usage logs."""
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", enc_key)

    factory = await _make_session_factory(tmp_path)
    cache = InMemoryCacheBackend()
    upstream_calls: list[dict[str, Any]] = []
    fail_next_upstream = False

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal fail_next_upstream
        upstream_calls.append({"url": str(request.url), "headers": dict(request.headers)})
        if fail_next_upstream:
            fail_next_upstream = False
            return httpx.Response(
                500,
                json={"error": {"message": "upstream failure for sk-secret-openai-key-999"}},
            )
        if "anthropic.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "id": "msg_test_1",
                    "model": "claude-3-5-sonnet-20241022",
                    "content": [{"type": "text", "text": "Hello from Claude!"}],
                    "stop_reason": "end_turn",
                    "usage": {
                        "input_tokens": 1000,
                        "output_tokens": 500,
                        "cache_read_input_tokens": 2000,
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_test_1",
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Hello from OpenAI!"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 500,
                    "total_tokens": 1500,
                    "prompt_tokens_details": {"cached_tokens": 200},
                },
            },
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_gateway_cache] = lambda: cache
    app.dependency_overrides[get_provider_http_client] = lambda: mock_client

    try:
        # Seed pricing for OpenAI gpt-4o-mini and Anthropic claude-3-5-sonnet-20241022
        async with factory() as db:
            db.add_all(
                [
                    ModelPricing(
                        provider="openai",
                        model_name="gpt-4o-mini",
                        input_cost_per_million=Decimal("1000.00000000"),
                        output_cost_per_million=Decimal("2000.00000000"),
                        cached_input_cost_per_million=Decimal("500.00000000"),
                        currency="USD",
                        pricing_unit="per_1m_tokens",
                        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
                        is_active=True,
                    ),
                    ModelPricing(
                        provider="anthropic",
                        model_name="claude-3-5-sonnet-20241022",
                        input_cost_per_million=Decimal("3000.00000000"),
                        output_cost_per_million=Decimal("15000.00000000"),
                        cached_input_cost_per_million=Decimal("300.00000000"),
                        currency="USD",
                        pricing_unit="per_1m_tokens",
                        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
                        is_active=True,
                    ),
                ]
            )
            await db.commit()

        with TestClient(app) as client:
            user_headers = _register_and_login(client, "gw-user@tokenguard.io")

            # Store encrypted OpenAI and Anthropic credentials
            assert (
                client.post(
                    "/api/v1/providers/credentials",
                    headers=user_headers,
                    json={
                        "provider": "openai",
                        "label": "OpenAI Prod",
                        "api_key": "sk-secret-openai-key-999",
                    },
                ).status_code
                == 201
            )
            assert (
                client.post(
                    "/api/v1/providers/credentials",
                    headers=user_headers,
                    json={
                        "provider": "anthropic",
                        "label": "Anthropic Prod",
                        "api_key": "sk-ant-secret-key-888",
                    },
                ).status_code
                == 201
            )

            # Create invoke-scoped key and read-only key
            key_resp = client.post(
                "/api/v1/gateway-keys",
                headers=user_headers,
                json={"name": "Invoke Key", "scopes": ["gateway:invoke"]},
            )
            assert key_resp.status_code == 201
            raw_key = key_resp.json()["raw_key"]
            key_id = key_resp.json()["id"]

            readonly_resp = client.post(
                "/api/v1/gateway-keys",
                headers=user_headers,
                json={"name": "ReadOnly Key", "scopes": ["usage:read"]},
            )
            assert readonly_resp.status_code == 201
            readonly_raw_key = readonly_resp.json()["raw_key"]

            chat_body = {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "Say hello"}],
            }

            # 1. Missing key -> 401; wrong scope -> 403
            assert (
                client.post("/api/v1/gateway/chat/completions", json=chat_body).status_code == 401
            )
            assert (
                client.post(
                    "/api/v1/gateway/chat/completions",
                    headers={"Authorization": f"Bearer {readonly_raw_key}"},
                    json=chat_body,
                ).status_code
                == 403
            )

            # 2. Configure 3 RPM rule + $3.00 daily hard-stop budget (50% soft alert)
            assert (
                client.post(
                    "/api/v1/rate-limits",
                    headers=user_headers,
                    json={"name": "Tight RPM", "gateway_key_id": key_id, "rpm_limit": 3},
                ).status_code
                == 201
            )
            assert (
                client.post(
                    "/api/v1/budgets",
                    headers=user_headers,
                    json={
                        "name": "Daily Guard",
                        "gateway_key_id": key_id,
                        "period": "daily",
                        "limit_amount": "3.00",
                        "soft_alert_ratio": "0.50",
                        "hard_stop": True,
                    },
                ).status_code
                == 201
            )

            # 3. Call 1 (OpenAI via Bearer):
            # billable_input = 1000 - 200 = 800 * $1000/1M = $0.80
            # cached = 200 * $500/1M = $0.10
            # output = 500 * $2000/1M = $1.00
            # total cost = $1.90
            r1 = client.post(
                "/api/v1/gateway/chat/completions",
                headers={
                    "Authorization": f"Bearer {raw_key}",
                    "Idempotency-Key": "gw-req-1",
                },
                json=chat_body,
            )
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["content"] == "Hello from OpenAI!"
            assert Decimal(d1["cost_amount"]) == Decimal("1.90000000")
            assert d1["cost_status"] == "complete"
            assert d1["currency"] == "USD"
            assert r1.headers["X-RateLimit-Limit"] == "3"
            assert r1.headers["X-RateLimit-Remaining"] == "2"
            assert "sk-secret-openai-key-999" not in r1.text

            # 4. Call 2 (Anthropic via X-API-Key): spend is now $1.90 / $3.00 (63.3% >= 50%)
            # -> emits X-TokenGuard-Budget-Warning header!
            # Anthropic input_includes_cached=False:
            # input = 1000 * $3000/1M = $3.00, cached = 2000 * $300/1M = $0.60,
            # output = 500 * $15000/1M = $7.50 -> total = $11.10
            r2 = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"X-API-Key": raw_key},
                json={
                    "provider": "anthropic",
                    "model": "claude-3-5-sonnet-20241022",
                    "messages": [{"role": "user", "content": "Hi Claude"}],
                },
            )
            assert r2.status_code == 200
            d2 = r2.json()
            assert d2["content"] == "Hello from Claude!"
            assert Decimal(d2["cost_amount"]) == Decimal("11.10000000")
            assert "X-TokenGuard-Budget-Warning" in r2.headers
            assert "Daily Guard" in r2.headers["X-TokenGuard-Budget-Warning"]
            assert r2.headers["X-RateLimit-Remaining"] == "1"

            # 5. Call 3 -> spend is now $13.00 >= $3.00 -> blocked with 402 BEFORE upstream call
            calls_before_budget_block = len(upstream_calls)
            r3 = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}"},
                json=chat_body,
            )
            assert r3.status_code == 402
            assert r3.headers["X-TokenGuard-Budget-Exceeded"] == "Daily Guard"
            assert len(upstream_calls) == calls_before_budget_block

            # 6. Call 4 -> 4th request in same minute -> blocked with 429 BEFORE upstream call
            r4 = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}"},
                json=chat_body,
            )
            assert r4.status_code == 429
            assert "Retry-After" in r4.headers
            assert r4.headers["X-RateLimit-Remaining"] == "0"
            assert len(upstream_calls) == calls_before_budget_block

            # 7. Delete budget & rate limit, simulate upstream 500 -> returns scrubbed 502
            # and persists failed UsageLog
            for b in client.get("/api/v1/budgets", headers=user_headers).json():
                client.delete(f"/api/v1/budgets/{b['id']}", headers=user_headers)
            for rl in client.get("/api/v1/rate-limits", headers=user_headers).json():
                client.delete(f"/api/v1/rate-limits/{rl['id']}", headers=user_headers)

            fail_next_upstream = True
            r_err = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}"},
                json=chat_body,
            )
            assert r_err.status_code == 502
            assert "sk-secret-openai-key-999" not in r_err.text
            assert "[REDACTED]" in r_err.text

            # 8. Revoke key -> 401
            assert (
                client.post(
                    f"/api/v1/gateway-keys/{key_id}/revoke",
                    headers=user_headers,
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/v1/gateway/chat/completions",
                    headers={"Authorization": f"Bearer {raw_key}"},
                    json=chat_body,
                ).status_code
                == 401
            )

        async with factory() as db:
            logs = list((await db.scalars(select(UsageLog).order_by(UsageLog.created_at))).all())
            assert len(logs) == 3
            assert [log.request_status for log in logs] == ["success", "success", "error"]
            assert logs[2].status_code == 502
    finally:
        app.dependency_overrides.clear()
        await mock_client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

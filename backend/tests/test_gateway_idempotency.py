"""Comprehensive tests for Central AI Gateway persistent idempotency and failure recovery."""

import asyncio
import base64
import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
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
from app.core.security import encrypt_secret, generate_gateway_key, hash_password
from app.db.models import (
    Budget,
    BudgetReservation,
    GatewayIdempotencyRecord,
    GatewayKey,
    ModelPricing,
    ProviderCredential,
    UsageLog,
    User,
)
from app.main import app
from app.modules.gateway.dependencies import (
    GatewayAuthContext,
    get_gateway_cache,
    get_provider_http_client,
)
from app.modules.gateway.idempotency import (
    IdempotencyConflictError,
    IdempotencyReplayError,
    InvalidIdempotencyKeyError,
    acquire_idempotency_claim,
    cleanup_expired_idempotency_records,
    compute_gateway_request_hash,
    validate_idempotency_key,
)
from app.modules.gateway.proxy import execute_gateway_chat
from app.modules.gateway.recovery import reconcile_interrupted_gateway_state
from app.modules.gateway.schemas import GatewayChatRequest
from app.modules.providers.base import ProviderChatMessage
from app.modules.providers.exceptions import ProviderError, ProviderTimeoutError


async def _setup_sqlite_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[async_sessionmaker[AsyncSession], User, GatewayKey, GatewayKey]:
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", enc_key)

    db_file = tmp_path / "idem_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user = User(
            email="idem@tokenguard.io",
            password_hash=hash_password("VerySecurePassword123!"),
            is_active=True,
        )
        db.add(user)
        await db.flush()

        _, prefix_a, hash_a = generate_gateway_key()
        key_a = GatewayKey(
            user_id=user.id,
            name="Key A",
            key_prefix=prefix_a,
            key_hash=hash_a,
            scopes=["gateway:invoke"],
            is_active=True,
        )
        _, prefix_b, hash_b = generate_gateway_key()
        key_b = GatewayKey(
            user_id=user.id,
            name="Key B",
            key_prefix=prefix_b,
            key_hash=hash_b,
            scopes=["gateway:invoke"],
            is_active=True,
        )
        cred = ProviderCredential(
            user_id=user.id,
            provider="openai",
            label="OpenAI Default",
            encrypted_api_key=encrypt_secret("sk-idem-secret-key"),
            key_hint="...-key",
            is_active=True,
        )
        pricing = ModelPricing(
            provider="openai",
            model_name="gpt-4o-mini",
            input_cost_per_million=Decimal("100.00000000"),
            output_cost_per_million=Decimal("200.00000000"),
            cached_input_cost_per_million=Decimal("50.00000000"),
            currency="USD",
            pricing_unit="per_1m_tokens",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            is_active=True,
        )
        db.add_all([key_a, key_b, cred, pricing])
        await db.commit()
        await db.refresh(user)
        await db.refresh(key_a)
        await db.refresh(key_b)

    return factory, user, key_a, key_b


def _openai_ok_response(content: str = "Hello idempotent!") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl_idem_1",
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
            },
        },
    )


def test_idempotency_key_validation_and_stable_hash() -> None:
    """Validate key character/length constraints and deterministic credential-free hashing."""
    assert validate_idempotency_key("  req-abc_123:45/6.7  ") == "req-abc_123:45/6.7"
    for bad in ["", "   ", "bad key with spaces", "bad\nkey", "a" * 129, "key?query=1"]:
        with pytest.raises(InvalidIdempotencyKeyError):
            validate_idempotency_key(bad)

    req1 = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Hi")],
        max_tokens=32,
        temperature=0.2,
    )
    req2 = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Hi")],
        max_tokens=32,
        temperature=0.2,
    )
    req_diff = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Different prompt")],
        max_tokens=32,
        temperature=0.2,
    )
    assert compute_gateway_request_hash(req1) == compute_gateway_request_hash(req2)
    assert compute_gateway_request_hash(req1) != compute_gateway_request_hash(req_diff)


async def test_idempotency_first_request_replay_mismatch_and_key_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify first execution, safe replay, 409 mismatch, and separate gateway-key namespaces."""
    factory, user, key_a, key_b = await _setup_sqlite_env(tmp_path, monkeypatch)
    cache = InMemoryCacheBackend()
    calls: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _openai_ok_response(f"Reply #{len(calls)}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Ping")],
        max_tokens=16,
    )
    other_payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Different")],
        max_tokens=16,
    )
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    try:
        # 1. First request with Key A dispatches once
        async with factory() as db:
            resp1, hdrs1 = await execute_gateway_chat(
                db,
                cache,
                auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                payload=payload,
                idempotency_key="order-001",
                http_client=client,
                now=t0,
            )
        assert len(calls) == 1
        assert resp1.content == "Reply #1"
        assert hdrs1["X-Idempotency-Status"] == "completed"
        assert "Idempotency-Replayed" not in hdrs1

        # 2. Replay same key + same payload -> returns stored response without calling provider
        async with factory() as db:
            resp2, hdrs2 = await execute_gateway_chat(
                db,
                cache,
                auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                payload=payload,
                idempotency_key="order-001",
                http_client=client,
                now=t0 + timedelta(seconds=5),
            )
        assert len(calls) == 1
        assert resp2.usage_log_id == resp1.usage_log_id
        assert resp2.content == "Reply #1"
        assert hdrs2["Idempotency-Replayed"] == "true"
        assert hdrs2["X-Idempotency-Status"] == "completed"

        # 3. Same key + different payload -> 409 payload_mismatch, zero provider dispatch
        async with factory() as db:
            with pytest.raises(IdempotencyConflictError) as exc_info:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=other_payload,
                    idempotency_key="order-001",
                    http_client=client,
                    now=t0 + timedelta(seconds=10),
                )
        assert exc_info.value.reason == "payload_mismatch"
        assert len(calls) == 1

        # 4. Separate gateway key (Key B) using the SAME Idempotency-Key -> independent namespace!
        async with factory() as db:
            resp_b, _ = await execute_gateway_chat(
                db,
                cache,
                auth_ctx=GatewayAuthContext(gateway_key=key_b, user=user),
                payload=payload,
                idempotency_key="order-001",
                http_client=client,
                now=t0 + timedelta(seconds=15),
            )
        assert len(calls) == 2
        assert resp_b.content == "Reply #2"
        assert resp_b.usage_log_id != resp1.usage_log_id

        # Verify only 2 UsageLogs exist (not 3)
        async with factory() as db:
            logs = list((await db.scalars(select(UsageLog))).all())
            assert len(logs) == 2
    finally:
        await client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_idempotency_concurrent_identical_and_conflicting_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent identical or conflicting requests must never dispatch a second provider call."""
    factory, user, key_a, _ = await _setup_sqlite_env(tmp_path, monkeypatch)
    cache = InMemoryCacheBackend()
    provider_entered = asyncio.Event()
    release_provider = asyncio.Event()
    provider_calls = 0

    class SlowMockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal provider_calls
            provider_calls += 1
            provider_entered.set()
            await release_provider.wait()
            return _openai_ok_response("Single dispatch")

    client = httpx.AsyncClient(transport=SlowMockTransport())
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Race me")],
    )
    different_payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Conflicting body")],
    )
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    try:
        async def first_worker() -> Any:
            async with factory() as db:
                return await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="concurrent-key-1",
                    http_client=client,
                    now=t0,
                )

        task1 = asyncio.create_task(first_worker())
        await provider_entered.wait()

        # While request 1 is in-flight: identical payload -> 409 in_progress
        async with factory() as db:
            with pytest.raises(IdempotencyConflictError) as exc_same:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="concurrent-key-1",
                    http_client=client,
                    now=t0,
                )
        assert exc_same.value.reason == "in_progress"
        assert exc_same.value.idempotency_status == "processing"

        # While request 1 is in-flight: different payload -> 409 payload_mismatch
        async with factory() as db:
            with pytest.raises(IdempotencyConflictError) as exc_diff:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=different_payload,
                    idempotency_key="concurrent-key-1",
                    http_client=client,
                    now=t0,
                )
        assert exc_diff.value.reason == "payload_mismatch"

        release_provider.set()
        resp1, _ = await task1
        assert resp1.content == "Single dispatch"
        assert provider_calls == 1
    finally:
        await client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_idempotency_provider_error_timeout_cancellation_and_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify definite provider error replay, timeout uncertain state, cancel, and expiry."""
    factory, user, key_a, _ = await _setup_sqlite_env(tmp_path, monkeypatch)
    cache = InMemoryCacheBackend()
    mode = "error_400"
    calls = 0

    class ModeTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if mode == "error_400":
                return httpx.Response(400, json={"error": {"message": "Bad model parameter"}})
            if mode == "timeout":
                raise httpx.ReadTimeout("upstream timed out")
            if mode == "cancel":
                raise asyncio.CancelledError()
            return _openai_ok_response("Recovered ok")

    client = httpx.AsyncClient(transport=ModeTransport())
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Test failure")],
    )
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    try:
        # 1. Definite provider 400 error -> stored as 'failed' and replayed without redispatch
        async with factory() as db:
            with pytest.raises(ProviderError) as err1:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="err-key-1",
                    http_client=client,
                    now=t0,
                )
        assert err1.value.status_code == 400
        assert calls == 1

        async with factory() as db:
            with pytest.raises(IdempotencyReplayError) as replay_err:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="err-key-1",
                    http_client=client,
                    now=t0 + timedelta(seconds=5),
                )
        assert replay_err.value.status_code == 400
        assert calls == 1

        # 2. Provider timeout -> marked 'uncertain'; retry returns 409 uncertain, never redispatched
        mode = "timeout"
        async with factory() as db:
            with pytest.raises(ProviderTimeoutError):
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="timeout-key-1",
                    http_client=client,
                    now=t0,
                )
        assert calls == 2

        async with factory() as db:
            with pytest.raises(IdempotencyConflictError) as uncertain_exc:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="timeout-key-1",
                    http_client=client,
                    now=t0 + timedelta(seconds=5),
                )
        assert uncertain_exc.value.reason == "uncertain"
        assert uncertain_exc.value.idempotency_status == "uncertain"
        assert calls == 2

        # 3. Client disconnect / CancelledError during dispatch -> marked 'uncertain'
        mode = "cancel"
        async with factory() as db:
            with pytest.raises(asyncio.CancelledError):
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="cancel-key-1",
                    http_client=client,
                    now=t0,
                )
        assert calls == 3
        async with factory() as db:
            rec = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "cancel-key-1"
                )
            )
            assert rec is not None
            assert rec.status == "uncertain"

        # 4. Simulated worker crash AFTER dispatch -> lease expires -> NEVER auto-redispatched!
        req_hash = compute_gateway_request_hash(payload)
        async with factory() as db:
            db.add(
                GatewayIdempotencyRecord(
                    user_id=user.id,
                    gateway_key_id=key_a.id,
                    idempotency_key="crashed-after-dispatch",
                    request_hash=req_hash,
                    status="processing",
                    dispatched_at=t0,
                    lease_expires_at=t0 + timedelta(seconds=60),
                    expires_at=t0 + timedelta(hours=24),
                    created_at=t0,
                    updated_at=t0,
                )
            )
            # Simulated worker crash BEFORE dispatch -> safe to reclaim!
            db.add(
                GatewayIdempotencyRecord(
                    user_id=user.id,
                    gateway_key_id=key_a.id,
                    idempotency_key="crashed-before-dispatch",
                    request_hash=req_hash,
                    status="processing",
                    dispatched_at=None,
                    lease_expires_at=t0 + timedelta(seconds=60),
                    expires_at=t0 + timedelta(hours=24),
                    created_at=t0,
                    updated_at=t0,
                )
            )
            await db.commit()

        mode = "ok"
        after_lease = t0 + timedelta(seconds=120)
        async with factory() as db:
            with pytest.raises(IdempotencyConflictError) as crashed_exc:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                    payload=payload,
                    idempotency_key="crashed-after-dispatch",
                    http_client=client,
                    now=after_lease,
                )
        assert crashed_exc.value.reason == "uncertain"
        assert calls == 3

        # Pre-dispatch crash can be reclaimed safely
        async with factory() as db:
            reclaimed_resp, _ = await execute_gateway_chat(
                db,
                cache,
                auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                payload=payload,
                idempotency_key="crashed-before-dispatch",
                http_client=client,
                now=after_lease,
            )
        assert reclaimed_resp.content == "Recovered ok"
        assert calls == 4

        # 5. Expiration & cleanup past TTL deletes resolved records while preserving 'uncertain'
        after_ttl = t0 + timedelta(hours=25)
        async with factory() as db:
            counts = await cleanup_expired_idempotency_records(db, now=after_ttl)
            uncertain_still_present = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "timeout-key-1"
                )
            )
        assert counts["deleted_expired"] == 2
        assert uncertain_still_present is not None
        assert uncertain_still_present.status == "uncertain"

        async with factory() as db:
            reused_resp, _ = await execute_gateway_chat(
                db,
                cache,
                auth_ctx=GatewayAuthContext(gateway_key=key_a, user=user),
                payload=payload,
                idempotency_key="err-key-1",
                http_client=client,
                now=after_ttl,
            )
        assert reused_resp.content == "Recovered ok"
        assert calls == 5
    finally:
        await client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_idempotency_http_router_contract_and_reconciliation_sweep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HTTP 400/409/replayed headers at the FastAPI router boundary and reconciliation."""
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", enc_key)

    db_file = tmp_path / "idem_http.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    cache = InMemoryCacheBackend()
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _openai_ok_response("HTTP replay works")

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_gateway_cache] = lambda: cache
    app.dependency_overrides[get_provider_http_client] = lambda: mock_client

    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "idem-http@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert reg.status_code == 201
            login = client.post(
                "/api/v1/auth/login",
                json={"email": "idem-http@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            user_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            assert (
                client.post(
                    "/api/v1/providers/credentials",
                    headers=user_headers,
                    json={"provider": "openai", "label": "Default", "api_key": "sk-test-123"},
                ).status_code
                == 201
            )
            raw_key = client.post(
                "/api/v1/gateway-keys",
                headers=user_headers,
                json={"name": "GW", "scopes": ["gateway:invoke"]},
            ).json()["raw_key"]

            body = {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "Hello"}],
            }

            # Invalid Idempotency-Key -> 400
            bad_resp = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "invalid key!"},
                json=body,
            )
            assert bad_resp.status_code == 400

            # First valid call -> 200
            r1 = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "http-key-1"},
                json=body,
            )
            assert r1.status_code == 200
            assert r1.headers["X-Idempotency-Status"] == "completed"
            assert calls == 1

            # Replay -> 200 with Idempotency-Replayed: true
            r2 = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "http-key-1"},
                json=body,
            )
            assert r2.status_code == 200
            assert r2.headers["Idempotency-Replayed"] == "true"
            assert r2.json()["usage_log_id"] == r1.json()["usage_log_id"]
            assert calls == 1

            # Different payload -> 409
            r3 = client.post(
                "/api/v1/gateway/chat/completions",
                headers={"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "http-key-1"},
                json={
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "Mutated"}],
                },
            )
            assert r3.status_code == 409
            assert calls == 1

        # Verify reconcile_interrupted_gateway_state handles abandoned records + reservations
        t_now = datetime(2026, 6, 20, 0, 0, 0, tzinfo=UTC)
        async with factory() as db:
            user_row = await db.scalar(select(User))
            gw_row = await db.scalar(select(GatewayKey))
            assert user_row is not None and gw_row is not None
            budget = Budget(
                user_id=user_row.id,
                name="Daily",
                period="daily",
                limit_amount=Decimal("5.00000000"),
                hard_stop=True,
                is_active=True,
            )
            db.add(budget)
            await db.flush()
            db.add_all(
                [
                    GatewayIdempotencyRecord(
                        user_id=user_row.id,
                        gateway_key_id=gw_row.id,
                        idempotency_key="abandoned-dispatched",
                        request_hash="a" * 64,
                        status="processing",
                        dispatched_at=t_now - timedelta(minutes=10),
                        lease_expires_at=t_now - timedelta(minutes=5),
                        expires_at=t_now + timedelta(hours=10),
                    ),
                    BudgetReservation(
                        budget_id=budget.id,
                        user_id=user_row.id,
                        gateway_key_id=gw_row.id,
                        request_token="abandoned-tok",
                        period="daily",
                        period_start=t_now,
                        reserved_amount=Decimal("1.50000000"),
                        status="active",
                        expires_at=t_now - timedelta(minutes=1),
                    ),
                ]
            )
            await db.commit()

        async with factory() as db:
            report = await reconcile_interrupted_gateway_state(db, now=t_now)
            assert report.idempotency_marked_uncertain == 1
            assert report.budget_reservations_expired == 1
            # Second sweep is idempotent (0 remaining)
            report2 = await reconcile_interrupted_gateway_state(db, now=t_now)
            assert report2.idempotency_marked_uncertain == 0
            assert report2.budget_reservations_expired == 0
    finally:
        app.dependency_overrides.clear()
        await mock_client.aclose()
        await cache.aclose()
        await engine.dispose()


async def test_idempotency_database_uniqueness_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simultaneous acquire_idempotency_claim calls must yield strictly 1 owner."""
    factory, user, key_a, _ = await _setup_sqlite_env(tmp_path, monkeypatch)
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    req_hash = "b" * 64

    try:
        async def claim_worker() -> str:
            async with factory() as db:
                try:
                    res = await acquire_idempotency_claim(
                        db,
                        user_id=user.id,
                        gateway_key_id=key_a.id,
                        idempotency_key="uniq-race-key",
                        request_hash=req_hash,
                        now=t0,
                    )
                    return res.mode
                except IdempotencyConflictError as exc:
                    return exc.reason

        outcomes = await asyncio.gather(claim_worker(), claim_worker(), claim_worker())
        assert outcomes.count("acquired") == 1
        assert outcomes.count("in_progress") == 2
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

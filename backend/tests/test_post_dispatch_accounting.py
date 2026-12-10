"""Phase 7.3.2 regression & live PostgreSQL tests for post-dispatch accounting integrity."""

import asyncio
import base64
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
from app.cli import build_parser
from app.core.config import settings
from app.core.database import Base
from app.core.redis import InMemoryCacheBackend
from app.core.security import encrypt_secret, generate_gateway_key, hash_password
from app.db.models import (
    AuditLog,
    Budget,
    BudgetReservation,
    GatewayIdempotencyRecord,
    GatewayKey,
    ModelPricing,
    ProviderCredential,
    UsageLog,
    User,
)
from app.modules.budgets.service import (
    BudgetExceededError,
    get_budget_reserved_spend,
    get_budget_spend,
    mark_budget_reservations_dispatched,
    reserve_budgets_preflight,
)
from app.modules.gateway.dependencies import GatewayAuthContext
from app.modules.gateway.idempotency import (
    IdempotencyConflictError,
    cleanup_expired_idempotency_records,
)
from app.modules.gateway.proxy import GatewaySettlementConflictError, execute_gateway_chat
from app.modules.gateway.recovery import (
    InvalidReconciliationInputError,
    InvalidReconciliationStateError,
    reconcile_interrupted_gateway_state,
    reconcile_uncertain_request,
    validate_reconciliation_cost,
)
from app.modules.gateway.schemas import GatewayChatRequest
from app.modules.providers.base import ProviderChatMessage
from app.modules.providers.exceptions import (
    ProviderAuthError,
    ProviderBadResponseError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from tests.pg_test_utils import (
    create_isolated_pg_engine,
    generate_isolated_schema_name,
    normalize_asyncpg_url,
    validate_isolated_schema_name,
)


async def _make_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    budget_limit: Decimal = Decimal("1.00000000"),
) -> tuple[async_sessionmaker[AsyncSession], User, GatewayKey, Budget]:
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", enc_key)

    db_file = tmp_path / "post_dispatch.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user = User(
            email="acct@tokenguard.io",
            password_hash=hash_password("VerySecurePassword123!"),
            is_active=True,
        )
        db.add(user)
        await db.flush()

        _, prefix, key_hash = generate_gateway_key()
        gw_key = GatewayKey(
            user_id=user.id,
            name="Accounting Key",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=["gateway:invoke"],
            is_active=True,
        )
        cred = ProviderCredential(
            user_id=user.id,
            provider="openai",
            label="OpenAI",
            encrypted_api_key=encrypt_secret("sk-acct-secret"),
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
        await db.flush()

        budget = Budget(
            user_id=user.id,
            gateway_key_id=gw_key.id,
            name="Strict $1 Cap",
            period="daily",
            limit_amount=budget_limit,
            hard_stop=True,
            is_active=True,
        )
        db.add(budget)
        await db.commit()
        await db.refresh(user)
        await db.refresh(gw_key)
        await db.refresh(budget)
    return factory, user, gw_key, budget


def _ok_openai_response(prompt_tokens: int = 100, completion_tokens: int = 100) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl_late_1",
            "model": "gpt-4o-mini",
            "choices": [
                {"message": {"role": "assistant", "content": "Settled!"}, "finish_reason": "stop"}
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    )


async def test_dispatched_vs_undispatched_expiry_and_new_key_cannot_bypass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Undispatched leases expire and free capacity; dispatched leases stay uncertain and block."""
    factory, user, gw_key, budget = await _make_env(tmp_path, monkeypatch)
    t0 = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)

    try:
        # 1. Undispatched reservation ($0.80) expires -> capacity restored
        async with factory() as db:
            pre_res = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("0.80"),
                now=t0,
                lease_seconds=30,
            )
        after_lease = t0 + timedelta(seconds=60)
        async with factory() as db:
            report = await reconcile_interrupted_gateway_state(db, now=after_lease)
            assert report.budget_reservations_expired == 1
            assert report.budget_reservations_marked_uncertain == 0
            row = await db.scalar(
                select(BudgetReservation).where(BudgetReservation.id == pre_res.reservation_ids[0])
            )
            assert row is not None and row.status == "expired"
            assert await get_budget_reserved_spend(db, budget, now=after_lease) == Decimal(
                "0.00000000"
            )

        # 2. Dispatched reservation ($0.80, NO Idempotency-Key) expires -> becomes 'uncertain'
        async with factory() as db:
            disp_res = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("0.80"),
                now=after_lease,
                lease_seconds=30,
            )
            await mark_budget_reservations_dispatched(
                db,
                reservation_ids=disp_res.reservation_ids,
                now=after_lease,
            )

        much_later = after_lease + timedelta(hours=3)
        async with factory() as db:
            report2 = await reconcile_interrupted_gateway_state(db, now=much_later)
            assert report2.budget_reservations_expired == 0
            assert report2.budget_reservations_marked_uncertain == 1
            row2 = await db.scalar(
                select(BudgetReservation).where(BudgetReservation.id == disp_res.reservation_ids[0])
            )
            assert row2 is not None and row2.status == "uncertain"
            # Still counted against budget even hours past lease expiry!
            assert await get_budget_reserved_spend(db, budget, now=much_later) == Decimal(
                "0.80000000"
            )

            # New reservation for $0.30 MUST be blocked ($0.80 + $0.30 > $1.00)
            with pytest.raises(BudgetExceededError):
                await reserve_budgets_preflight(
                    db,
                    user_id=user.id,
                    gateway_key_id=gw_key.id,
                    estimated_cost=Decimal("0.30"),
                    now=much_later,
                )
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_provider_error_classification_definite_vs_ambiguous_outcomes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Definite 4xx/429 rejections release capacity; timeout/5xx/bad-200/transport/cancel hold."""
    factory, user, gw_key, budget = await _make_env(
        tmp_path,
        monkeypatch,
        budget_limit=Decimal("10.00000000"),
    )
    cache = InMemoryCacheBackend()
    mode = "400"
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    class ErrorModeTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if mode == "400":
                return httpx.Response(400, json={"error": {"message": "bad request"}})
            if mode == "401":
                return httpx.Response(401, json={"error": {"message": "invalid key"}})
            if mode == "429":
                return httpx.Response(429, json={"error": {"message": "rate limited"}})
            if mode == "500":
                return httpx.Response(500, json={"error": {"message": "server error"}})
            if mode == "bad_200":
                return httpx.Response(200, content=b"{truncated-json")
            if mode == "transport":
                raise httpx.ReadError("connection reset after send")
            if mode == "timeout":
                raise httpx.ReadTimeout("timed out")
            if mode == "cancel":
                raise asyncio.CancelledError()
            return _ok_openai_response()

    client = httpx.AsyncClient(transport=ErrorModeTransport())
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Classify")],
    )

    try:
        # Definite rejections: 400, 401, 429 -> reservation released, reserved spend stays $0.00
        for m, expected_exc in [
            ("400", ProviderInvalidRequestError),
            ("401", ProviderAuthError),
            ("429", ProviderRateLimitError),
        ]:
            mode = m
            async with factory() as db:
                with pytest.raises(expected_exc):
                    await execute_gateway_chat(
                        db,
                        cache,
                        auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                        payload=payload,
                        idempotency_key=f"def-{m}",
                        http_client=client,
                        now=t0,
                        estimated_cost_override=Decimal("1.00"),
                    )
        async with factory() as db:
            assert await get_budget_reserved_spend(db, budget, now=t0) == Decimal("0.00000000")

        # Ambiguous outcomes: 500, malformed 200 JSON, ReadError, timeout, CancelledError
        # Each $1.00 reservation MUST transition to 'uncertain' and remain counted!
        for idx, (m, expected_exc) in enumerate(
            [
                ("500", ProviderError),
                ("bad_200", ProviderBadResponseError),
                ("transport", ProviderError),
                ("timeout", ProviderTimeoutError),
                ("cancel", asyncio.CancelledError),
            ],
            start=1,
        ):
            mode = m
            async with factory() as db:
                with pytest.raises(expected_exc):
                    await execute_gateway_chat(
                        db,
                        cache,
                        auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                        payload=payload,
                        idempotency_key=f"ambig-{m}",
                        http_client=client,
                        now=t0,
                        estimated_cost_override=Decimal("1.00"),
                    )
            async with factory() as db:
                reserved_now = await get_budget_reserved_spend(db, budget, now=t0)
                assert reserved_now == Decimal(f"{idx}.00000000")

        # Verify timeout key cannot be bypassed with a new key when budget is full ($5 + $6 > $10)
        mode = "ok"
        async with factory() as db:
            with pytest.raises(BudgetExceededError):
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                    payload=payload,
                    idempotency_key="new-key-bypass-attempt",
                    http_client=client,
                    now=t0,
                    estimated_cost_override=Decimal("6.00"),
                )

        # Verify unresolved 'uncertain' idempotency records survive TTL cleanup past 24h
        async with factory() as db:
            await cleanup_expired_idempotency_records(db, now=t0 + timedelta(hours=48))
            with pytest.raises(IdempotencyConflictError) as exc_info:
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                    payload=payload,
                    idempotency_key="ambig-timeout",
                    http_client=client,
                    now=t0 + timedelta(hours=48),
                    estimated_cost_override=Decimal("1.00"),
                )
            assert exc_info.value.idempotency_status == "uncertain"
    finally:
        await client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_late_success_settles_uncertain_and_rejects_after_operator_reconciliation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Late 200 settles uncertain cleanly, but fails with 409 if operator reconciled first."""
    factory, user, gw_key, budget = await _make_env(tmp_path, monkeypatch)
    cache = InMemoryCacheBackend()
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Slow provider")],
    )

    entered = asyncio.Event()
    release = asyncio.Event()

    class GatedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            entered.set()
            await release.wait()
            # 100 input ($0.10) + 100 output ($0.20) = $0.30
            return _ok_openai_response(100, 100)

    client = httpx.AsyncClient(transport=GatedTransport())

    try:
        # Case 1: Recovery marks dispatched reservation 'uncertain', then late 200 OK arrives
        async def slow_call(idem_key: str) -> object:
            async with factory() as db:
                return await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                    payload=payload,
                    idempotency_key=idem_key,
                    http_client=client,
                    now=t0,
                    estimated_cost_override=Decimal("0.40"),
                )

        task1 = asyncio.create_task(slow_call("late-settle-1"))
        await entered.wait()

        # Run recovery sweep past lease expiry while provider is still working
        async with factory() as db:
            rep = await reconcile_interrupted_gateway_state(db, now=t0 + timedelta(minutes=10))
            assert rep.idempotency_marked_uncertain == 1
            assert rep.budget_reservations_marked_uncertain == 1

        # Now late 200 arrives -> atomically settles uncertain -> finalized + completed!
        release.set()
        resp1, _ = await task1  # type: ignore[misc]
        assert resp1.cost_amount == Decimal("0.30000000")

        async with factory() as db:
            logs = list((await db.scalars(select(UsageLog))).all())
            assert len(logs) == 1
            res = await db.scalar(select(BudgetReservation))
            assert res is not None and res.status == "finalized"
            idem = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "late-settle-1"
                )
            )
            assert idem is not None and idem.status == "completed"
            assert await get_budget_spend(db, budget, now=t0) == Decimal("0.30000000")
            assert await get_budget_reserved_spend(db, budget, now=t0) == Decimal("0.00000000")

        # Case 2: Operator reconciles uncertain -> released BEFORE late 200 arrives -> 409 conflict!
        entered.clear()
        release.clear()
        task2 = asyncio.create_task(slow_call("late-after-op-2"))
        await entered.wait()

        async with factory() as db:
            await reconcile_interrupted_gateway_state(db, now=t0 + timedelta(minutes=10))
            idem2 = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "late-after-op-2"
                )
            )
            assert idem2 is not None
            op_res = await reconcile_uncertain_request(
                db,
                request_token=idem2.id.hex,
                outcome="released",
                operator="ops@tokenguard.io",
                reason="confirmed_no_charge",
                now=t0 + timedelta(minutes=11),
            )
            assert op_res.updated_reservations == 1

        release.set()
        with pytest.raises(GatewaySettlementConflictError):
            await task2

        # Existing operator decision and UsageLog count must remain untouched!
        async with factory() as db:
            logs_after = list((await db.scalars(select(UsageLog))).all())
            assert len(logs_after) == 1
            res2 = await db.scalar(
                select(BudgetReservation).where(BudgetReservation.request_token == idem2.id.hex)
            )
            assert res2 is not None and res2.status == "released"
    finally:
        await client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_operator_reconciliation_idempotency_validation_and_cli_parser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify operator confirm-charge & confirm-no-charge idempotency, state guards, and CLI."""
    factory, user, gw_key, budget = await _make_env(tmp_path, monkeypatch)
    cache = InMemoryCacheBackend()
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    class TimeoutTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timeout")

    client = httpx.AsyncClient(transport=TimeoutTransport())
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Reconcile me")],
    )

    try:
        # Create two uncertain requests via timeout (one confirm-charge, one confirm-no-charge)
        for key in ("op-charge-1", "op-release-1"):
            async with factory() as db:
                with pytest.raises(ProviderTimeoutError):
                    await execute_gateway_chat(
                        db,
                        cache,
                        auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                        payload=payload,
                        idempotency_key=key,
                        http_client=client,
                        now=t0,
                        estimated_cost_override=Decimal("0.45"),
                    )

        async with factory() as db:
            rec_charge = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "op-charge-1"
                )
            )
            rec_release = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "op-release-1"
                )
            )
            assert rec_charge is not None and rec_release is not None
            tok_charge = rec_charge.id.hex
            tok_release = rec_release.id.hex

            # 1. Confirm charge twice -> exactly 1 complete UsageLog, zero double-counting
            c1 = await reconcile_uncertain_request(
                db,
                request_token=tok_charge,
                outcome="finalized",
                operator="ops@tokenguard.io",
                actual_cost=Decimal("0.55"),
                currency="USD",
                reason="provider_invoice_verified",
                now=t0 + timedelta(minutes=5),
            )
            assert c1.updated_reservations == 1 and not c1.already_reconciled
            c2 = await reconcile_uncertain_request(
                db,
                request_token=tok_charge,
                outcome="finalized",
                operator="ops@tokenguard.io",
                actual_cost=Decimal("0.55"),
                currency="USD",
                now=t0 + timedelta(minutes=6),
            )
            assert c2.updated_reservations == 0 and c2.already_reconciled
            assert c2.usage_log_id == c1.usage_log_id

            # Conflicting transition (released after finalized) is rejected
            with pytest.raises(InvalidReconciliationStateError):
                await reconcile_uncertain_request(
                    db,
                    request_token=tok_charge,
                    outcome="released",
                    operator="ops@tokenguard.io",
                    now=t0 + timedelta(minutes=7),
                )

            # 2. Confirm no-charge twice -> released once, second is idempotent no-op
            r1 = await reconcile_uncertain_request(
                db,
                request_token=tok_release,
                outcome="released",
                operator="ops@tokenguard.io",
                reason="provider_confirmed_no_charge",
                now=t0 + timedelta(minutes=5),
            )
            assert r1.updated_reservations == 1 and not r1.already_reconciled
            r2 = await reconcile_uncertain_request(
                db,
                request_token=tok_release,
                outcome="released",
                operator="ops@tokenguard.io",
                now=t0 + timedelta(minutes=6),
            )
            assert r2.updated_reservations == 0 and r2.already_reconciled

            # Verify exact accounting: $0.55 finalized spend, $0.00 reserved spend
            assert await get_budget_spend(db, budget, now=t0) == Decimal("0.55000000")
            assert await get_budget_reserved_spend(db, budget, now=t0) == Decimal("0.00000000")

            # Verify immutable AuditLog: strictly 2 events (1 finalized + 1 released), no duplicates
            audit_rows = list(
                (
                    await db.scalars(
                        select(AuditLog)
                        .where(AuditLog.event_type == "budget.reservation_reconciled")
                        .order_by(AuditLog.created_at.asc())
                    )
                ).all()
            )
            assert len(audit_rows) == 2
            by_outcome = {row.metadata_json["outcome"]: row.metadata_json for row in audit_rows}
            assert by_outcome["finalized"]["operator"] == "ops@tokenguard.io"
            assert by_outcome["finalized"]["actual_cost"] == "0.55000000"
            assert by_outcome["finalized"]["reason"] == "provider_invoice_verified"
            assert by_outcome["released"]["operator"] == "ops@tokenguard.io"
            assert by_outcome["released"]["reason"] == "provider_confirmed_no_charge"
            assert "actual_cost" not in by_outcome["released"]

        # Verify CLI parser for reconcile-uncertain
        parser = build_parser()
        args = parser.parse_args(
            [
                "reconcile-uncertain",
                "--request-token",
                tok_charge,
                "--outcome",
                "finalized",
                "--operator",
                "ops@tokenguard.io",
                "--actual-cost",
                "0.55",
                "--currency",
                "USD",
            ]
        )
        assert args.command == "reconcile-uncertain"
        assert args.outcome == "finalized"
        assert args.operator == "ops@tokenguard.io"
        assert args.actual_cost == "0.55"
    finally:
        await client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_multi_budget_reconciliation_uses_dispatch_timestamp_when_monthly_sorts_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1 regression: reconciled UsageLog must use dispatched_at, never monthly period_start."""
    import uuid as _uuid

    factory, user, gw_key, daily_budget = await _make_env(
        tmp_path,
        monkeypatch,
        budget_limit=Decimal("1.00000000"),
    )
    t_dispatch = datetime(2026, 6, 15, 14, 30, 0, tzinfo=UTC)
    t_reconcile = datetime(2026, 6, 15, 15, 0, 0, tzinfo=UTC)

    try:
        async with factory() as db:
            monthly_budget = Budget(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                name="Monthly Cap",
                period="monthly",
                limit_amount=Decimal("50.00000000"),
                hard_stop=True,
                is_active=True,
            )
            db.add(monthly_budget)
            await db.flush()

            # Force monthly reservation UUID to sort strictly BEFORE daily reservation UUID.
            monthly_res_id = _uuid.UUID("00000000-0000-4000-8000-000000000001")
            daily_res_id = _uuid.UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")
            req_token = "f1-multi-budget-token"

            db.add_all(
                [
                    BudgetReservation(
                        id=monthly_res_id,
                        budget_id=monthly_budget.id,
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        request_token=req_token,
                        period="monthly",
                        period_start=datetime(2026, 6, 1, 0, 0, 0, tzinfo=UTC),
                        reserved_amount=Decimal("0.80000000"),
                        status="uncertain",
                        dispatched_at=t_dispatch,
                        expires_at=t_dispatch + timedelta(seconds=180),
                        created_at=t_dispatch,
                        updated_at=t_dispatch,
                    ),
                    BudgetReservation(
                        id=daily_res_id,
                        budget_id=daily_budget.id,
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        request_token=req_token,
                        period="daily",
                        period_start=datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC),
                        reserved_amount=Decimal("0.80000000"),
                        status="uncertain",
                        dispatched_at=t_dispatch,
                        expires_at=t_dispatch + timedelta(seconds=180),
                        created_at=t_dispatch,
                        updated_at=t_dispatch,
                    ),
                ]
            )
            await db.commit()
            await db.refresh(monthly_budget)

        async with factory() as db:
            out = await reconcile_uncertain_request(
                db,
                request_token=req_token,
                outcome="finalized",
                operator="ops@tokenguard.io",
                actual_cost=Decimal("0.80"),
                currency="USD",
                provider="openai",
                model_name="gpt-4o-mini",
                now=t_reconcile,
            )
            assert out.updated_reservations == 2
            assert out.usage_log_id is not None

            log = await db.scalar(select(UsageLog).where(UsageLog.id == out.usage_log_id))
            assert log is not None
            log_ts = (
                log.created_at.replace(tzinfo=UTC)
                if log.created_at.tzinfo is None
                else log.created_at.astimezone(UTC)
            )
            assert log_ts == t_dispatch

            # Both daily and monthly budgets MUST include the $0.80 reconciled charge!
            assert await get_budget_spend(db, daily_budget, now=t_reconcile) == Decimal(
                "0.80000000"
            )
            assert await get_budget_spend(db, monthly_budget, now=t_reconcile) == Decimal(
                "0.80000000"
            )
            assert await get_budget_reserved_spend(db, daily_budget, now=t_reconcile) == Decimal(
                "0.00000000"
            )

        # Inconsistent dispatched_at across reservations for one request must raise explicitly
        async with factory() as db:
            bad_tok = "f1-inconsistent-dispatch"
            db.add_all(
                [
                    BudgetReservation(
                        budget_id=monthly_budget.id,
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        request_token=bad_tok,
                        period="monthly",
                        period_start=datetime(2026, 6, 1, 0, 0, 0, tzinfo=UTC),
                        reserved_amount=Decimal("0.50000000"),
                        status="uncertain",
                        dispatched_at=t_dispatch,
                        expires_at=t_dispatch + timedelta(seconds=180),
                    ),
                    BudgetReservation(
                        budget_id=daily_budget.id,
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        request_token=bad_tok,
                        period="daily",
                        period_start=datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC),
                        reserved_amount=Decimal("0.50000000"),
                        status="uncertain",
                        dispatched_at=t_dispatch + timedelta(minutes=10),
                        expires_at=t_dispatch + timedelta(seconds=180),
                    ),
                ]
            )
            await db.commit()
            with pytest.raises(InvalidReconciliationStateError):
                await reconcile_uncertain_request(
                    db,
                    request_token=bad_tok,
                    outcome="finalized",
                    operator="ops@tokenguard.io",
                    actual_cost=Decimal("0.50"),
                    now=t_reconcile,
                )
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_reconciliation_cost_validation_boundaries_and_zero_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F2 regression: reject NaN, +/-Inf, negative, overflow, >8 decimals, and bad CLI costs."""
    from app import cli as app_cli

    # 1. Valid boundaries: zero and max Numeric(18, 8) value
    assert validate_reconciliation_cost(Decimal("0")) == Decimal("0.00000000")
    assert validate_reconciliation_cost(Decimal("9999999999.99999999")) == Decimal(
        "9999999999.99999999"
    )
    assert validate_reconciliation_cost(Decimal("0.1234567800")) == Decimal("0.12345678")

    # 2. Invalid values rejected before any DB access
    invalid_costs = [
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("-0.01"),
        Decimal("10000000000"),
        Decimal("10000000000.00000001"),
        Decimal("0.000000001"),
    ]
    for bad in invalid_costs:
        with pytest.raises(InvalidReconciliationInputError):
            validate_reconciliation_cost(bad)

    # 3. Verify invalid cost or blank operator never mutates reservations, UsageLog, or AuditLog
    factory, user, gw_key, budget = await _make_env(tmp_path, monkeypatch)
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    tok = "f2-zero-mutation-tok"

    try:
        async with factory() as db:
            db.add(
                BudgetReservation(
                    budget_id=budget.id,
                    user_id=user.id,
                    gateway_key_id=gw_key.id,
                    request_token=tok,
                    period="daily",
                    period_start=datetime(2026, 6, 15, 0, 0, 0, tzinfo=UTC),
                    reserved_amount=Decimal("0.50000000"),
                    status="uncertain",
                    dispatched_at=t0,
                    expires_at=t0 + timedelta(seconds=180),
                )
            )
            await db.commit()

        # Blank operator rejected
        async with factory() as db:
            with pytest.raises(InvalidReconciliationInputError):
                await reconcile_uncertain_request(
                    db,
                    request_token=tok,
                    outcome="released",
                    operator="   ",
                    now=t0,
                )

        for bad in invalid_costs:
            async with factory() as db:
                with pytest.raises(InvalidReconciliationInputError):
                    await reconcile_uncertain_request(
                        db,
                        request_token=tok,
                        outcome="finalized",
                        operator="ops@tokenguard.io",
                        actual_cost=bad,
                        now=t0,
                    )

        # Reservation remains untouched 'uncertain' and zero UsageLogs/AuditLogs were created
        async with factory() as db:
            row = await db.scalar(
                select(BudgetReservation).where(BudgetReservation.request_token == tok)
            )
            assert row is not None and row.status == "uncertain"
            logs = list((await db.scalars(select(UsageLog))).all())
            assert len(logs) == 0
            audits = list(
                (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.event_type == "budget.reservation_reconciled"
                        )
                    )
                ).all()
            )
            assert len(audits) == 0

        # Zero cost finalized succeeds cleanly and creates 1 AuditLog
        async with factory() as db:
            zero_res = await reconcile_uncertain_request(
                db,
                request_token=tok,
                outcome="finalized",
                operator="ops@tokenguard.io",
                actual_cost=Decimal("0"),
                now=t0,
            )
            assert zero_res.updated_reservations == 1
            assert zero_res.actual_cost == Decimal("0.00000000")

        # Malformed CLI values raise ValueError / InvalidReconciliationInputError cleanly
        class _NoopEngine:
            async def dispose(self) -> None:
                return None

        monkeypatch.setattr(app_cli, "AsyncSessionLocal", factory)
        monkeypatch.setattr(app_cli, "engine", _NoopEngine())
        parser = app_cli.build_parser()
        for bad_cli in ("not-a-number", "NaN", "Infinity", "-5.00", "10000000000", "0.000000001"):
            args = parser.parse_args(
                [
                    "reconcile-uncertain",
                    "--request-token",
                    tok,
                    "--outcome",
                    "finalized",
                    "--operator",
                    "ops@tokenguard.io",
                    "--actual-cost",
                    bad_cli,
                ]
            )
            with pytest.raises(ValueError):
                await app_cli._run_cli(args)
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set; skipping live PostgreSQL reconciliation race test",
)
async def test_postgres_live_uncertain_reconciliation_and_budget_race() -> None:
    """Verify real PostgreSQL row locking across uncertain expiry, reconciliation, and new spend.

    Runs strictly inside an ephemeral isolated tokenguard_test_* schema on tokenguard-test
    and drops the schema unconditionally in finally.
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
                email="pg-recon@tokenguard.io",
                password_hash=hash_password("VerySecurePassword123!"),
                is_active=True,
            )
            db.add(user)
            await db.flush()
            _, prefix, key_hash = generate_gateway_key()
            gw_key = GatewayKey(
                user_id=user.id,
                name="PG Recon Key",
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
            user_id, gw_key_id, budget_id = user.id, gw_key.id, budget.id

        # 1. Dispatched reservation expires -> transitions to 'uncertain' & blocks new $0.50 request
        async with factory() as db:
            res = await reserve_budgets_preflight(
                db,
                user_id=user_id,
                gateway_key_id=gw_key_id,
                estimated_cost=Decimal("0.80"),
                now=t0,
                lease_seconds=30,
            )
            await mark_budget_reservations_dispatched(
                db,
                reservation_ids=res.reservation_ids,
                now=t0,
            )
            tok = res.request_token

        t_expired = t0 + timedelta(minutes=5)
        async with factory() as db:
            rep = await reconcile_interrupted_gateway_state(db, now=t_expired)
            assert rep.budget_reservations_marked_uncertain == 1
            with pytest.raises(BudgetExceededError):
                await reserve_budgets_preflight(
                    db,
                    user_id=user_id,
                    gateway_key_id=gw_key_id,
                    estimated_cost=Decimal("0.50"),
                    now=t_expired,
                )

        # 2. Concurrent operator confirm-charge across 3 PostgreSQL sessions -> strictly 1 update
        async def op_finalize_worker() -> tuple[int, bool]:
            async with factory() as db:
                out = await reconcile_uncertain_request(
                    db,
                    request_token=tok,
                    outcome="finalized",
                    operator="ops@tokenguard.io",
                    actual_cost=Decimal("0.60"),
                    currency="USD",
                    provider="openai",
                    model_name="gpt-4o-mini",
                    now=t_expired,
                )
                return out.updated_reservations, out.already_reconciled

        outcomes = await asyncio.gather(
            op_finalize_worker(),
            op_finalize_worker(),
            op_finalize_worker(),
        )
        assert [o[0] for o in outcomes].count(1) == 1
        assert [o[1] for o in outcomes].count(True) == 2

        async with factory() as db:
            logs_res = await db.scalars(select(UsageLog).where(UsageLog.user_id == user_id))
            logs = list(logs_res.all())
            assert len(logs) == 1
            assert logs[0].cost_amount == Decimal("0.60000000")
            audit_res = await db.scalars(
                select(AuditLog).where(
                    AuditLog.user_id == user_id,
                    AuditLog.event_type == "budget.reservation_reconciled",
                )
            )
            assert len(list(audit_res.all())) == 1
            b_row = await db.scalar(select(Budget).where(Budget.id == budget_id))
            assert b_row is not None
            assert await get_budget_spend(db, b_row, now=t_expired) == Decimal("0.60000000")
            res_after = await get_budget_reserved_spend(db, b_row, now=t_expired)
            assert res_after == Decimal("0.00000000")

        # 3. Remaining $0.40 fits, then concurrent release + new reservation stays consistent
        async with factory() as db:
            res2 = await reserve_budgets_preflight(
                db,
                user_id=user_id,
                gateway_key_id=gw_key_id,
                estimated_cost=Decimal("0.40"),
                now=t_expired,
                lease_seconds=10,
            )
            await mark_budget_reservations_dispatched(
                db,
                reservation_ids=res2.reservation_ids,
                now=t_expired,
            )
            tok2 = res2.request_token
            await reconcile_interrupted_gateway_state(db, now=t_expired + timedelta(seconds=30))

        async def op_release_worker() -> int:
            async with factory() as db:
                out = await reconcile_uncertain_request(
                    db,
                    request_token=tok2,
                    outcome="released",
                    operator="ops@tokenguard.io",
                    now=t_expired + timedelta(seconds=35),
                )
                return out.updated_reservations

        async def new_reserve_worker() -> str:
            async with factory() as db:
                try:
                    await reserve_budgets_preflight(
                        db,
                        user_id=user_id,
                        gateway_key_id=gw_key_id,
                        estimated_cost=Decimal("0.40"),
                        now=t_expired + timedelta(seconds=35),
                    )
                    return "reserved"
                except BudgetExceededError:
                    return "blocked"

        rel_count, reserve_outcome = await asyncio.gather(
            op_release_worker(),
            new_reserve_worker(),
        )
        assert rel_count == 1
        assert reserve_outcome in ("reserved", "blocked")
    finally:
        await isolated_engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin_engine.dispose()


async def test_db_failure_during_finalization_preserves_uncertain_and_blocks_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SQLite: DB failure after provider 200 leaves reservation & idempotency uncertain."""
    from app.modules.gateway import proxy as proxy_mod

    factory, user, gw_key, budget = await _make_env(
        tmp_path,
        monkeypatch,
        budget_limit=Decimal("1.00000000"),
    )
    cache = InMemoryCacheBackend()
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _req: _ok_openai_response()))
    payload = GatewayChatRequest(
        provider="openai",
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Fail DB finalization")],
    )

    orig_record_usage = proxy_mod.record_usage

    async def boom_record_usage(*args: object, **kwargs: object) -> object:
        raise RuntimeError("simulated DB failure during finalization")

    monkeypatch.setattr(proxy_mod, "record_usage", boom_record_usage)
    try:
        async with factory() as db:
            with pytest.raises(RuntimeError, match="simulated DB failure"):
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                    payload=payload,
                    idempotency_key="db-fail-finalization-1",
                    http_client=client,
                    now=t0,
                    estimated_cost_override=Decimal("0.80"),
                )

        # Reservation & idempotency MUST be 'uncertain', reserved spend retained, 0 UsageLogs
        async with factory() as db:
            res_row = await db.scalar(select(BudgetReservation))
            idem_row = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "db-fail-finalization-1"
                )
            )
            assert res_row is not None and res_row.status == "uncertain"
            assert idem_row is not None and idem_row.status == "uncertain"
            assert len(list((await db.scalars(select(UsageLog))).all())) == 0
            assert await get_budget_reserved_spend(db, budget, now=t0) == Decimal("0.80000000")

            # New request for $0.30 is blocked by retained uncertain spend
            monkeypatch.setattr(proxy_mod, "record_usage", orig_record_usage)
            with pytest.raises(BudgetExceededError):
                await execute_gateway_chat(
                    db,
                    cache,
                    auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                    payload=payload,
                    idempotency_key="db-fail-bypass-attempt",
                    http_client=client,
                    now=t0,
                    estimated_cost_override=Decimal("0.30"),
                )
    finally:
        monkeypatch.setattr(proxy_mod, "record_usage", orig_record_usage)
        await client.aclose()
        await cache.aclose()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


async def test_multi_budget_daily_weekly_monthly_and_repeat_recovery_idempotency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SQLite: daily/weekly/monthly budgets include reconciled UsageLog; repeat recovery safe."""
    factory, user, gw_key, daily_budget = await _make_env(
        tmp_path,
        monkeypatch,
        budget_limit=Decimal("5.00000000"),
    )
    t_dispatch = datetime(2026, 6, 17, 15, 0, 0, tzinfo=UTC)  # Wednesday
    t_after = t_dispatch + timedelta(minutes=10)

    try:
        async with factory() as db:
            weekly_budget = Budget(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                name="Weekly Cap",
                period="weekly",
                limit_amount=Decimal("20.00000000"),
                hard_stop=True,
                is_active=True,
            )
            monthly_budget = Budget(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                name="Monthly Cap",
                period="monthly",
                limit_amount=Decimal("100.00000000"),
                hard_stop=True,
                is_active=True,
            )
            db.add_all([weekly_budget, monthly_budget])
            await db.commit()
            await db.refresh(weekly_budget)
            await db.refresh(monthly_budget)

            res = await reserve_budgets_preflight(
                db,
                user_id=user.id,
                gateway_key_id=gw_key.id,
                estimated_cost=Decimal("1.25"),
                now=t_dispatch,
                lease_seconds=30,
            )
            assert len(res.reservation_ids) == 3
            await mark_budget_reservations_dispatched(
                db,
                reservation_ids=res.reservation_ids,
                now=t_dispatch,
            )
            tok = res.request_token

            # Repeated recovery sweeps are idempotent
            rep1 = await reconcile_interrupted_gateway_state(db, now=t_after)
            rep2 = await reconcile_interrupted_gateway_state(db, now=t_after)
            assert rep1.budget_reservations_marked_uncertain == 3
            assert rep2.budget_reservations_marked_uncertain == 0

            # Reconcile finalized -> all 3 budgets include the single $1.10 UsageLog
            out = await reconcile_uncertain_request(
                db,
                request_token=tok,
                outcome="finalized",
                operator="ops@tokenguard.io",
                actual_cost=Decimal("1.10"),
                currency="USD",
                provider="openai",
                model_name="gpt-4o-mini",
                now=t_after,
            )
            assert out.updated_reservations == 3
            assert len(list((await db.scalars(select(UsageLog))).all())) == 1
            for b in (daily_budget, weekly_budget, monthly_budget):
                assert await get_budget_spend(db, b, now=t_after) == Decimal("1.10000000")
                assert await get_budget_reserved_spend(db, b, now=t_after) == Decimal("0.00000000")
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL not set; skipping live PostgreSQL late-vs-operator race test",
)
async def test_postgres_live_late_provider_success_vs_operator_reconciliation_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live Neon PostgreSQL: late provider 200 racing directly with operator reconciliation."""
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", enc_key)

    raw_url = os.environ["TEST_POSTGRES_URL"]
    pg_url, connect_args = normalize_asyncpg_url(raw_url)
    schema = validate_isolated_schema_name(generate_isolated_schema_name())

    admin_engine = create_async_engine(pg_url, connect_args=connect_args)
    isolated_engine = create_isolated_pg_engine(pg_url, connect_args, schema)
    cache = InMemoryCacheBackend()
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    entered = asyncio.Event()
    release = asyncio.Event()

    class GatedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            entered.set()
            await release.wait()
            return _ok_openai_response(100, 100)  # $0.30

    client = httpx.AsyncClient(transport=GatedTransport())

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
                email="pg-late-race@tokenguard.io",
                password_hash=hash_password("VerySecurePassword123!"),
                is_active=True,
            )
            db.add(user)
            await db.flush()
            _, prefix, key_hash = generate_gateway_key()
            gw_key = GatewayKey(
                user_id=user.id,
                name="PG Late Key",
                key_prefix=prefix,
                key_hash=key_hash,
                scopes=["gateway:invoke"],
                is_active=True,
            )
            cred = ProviderCredential(
                user_id=user.id,
                provider="openai",
                label="OpenAI",
                encrypted_api_key=encrypt_secret("sk-pg-late-secret"),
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
            await db.flush()
            budget = Budget(
                user_id=user.id,
                gateway_key_id=gw_key.id,
                name="PG Late Cap",
                period="daily",
                limit_amount=Decimal("2.00000000"),
                hard_stop=True,
                is_active=True,
            )
            db.add(budget)
            await db.commit()
            await db.refresh(user)
            await db.refresh(gw_key)

        payload = GatewayChatRequest(
            provider="openai",
            model="gpt-4o-mini",
            messages=[ProviderChatMessage(role="user", content="Race late vs operator")],
        )

        async def late_gateway_worker() -> str:
            async with factory() as db:
                try:
                    await execute_gateway_chat(
                        db,
                        cache,
                        auth_ctx=GatewayAuthContext(gateway_key=gw_key, user=user),
                        payload=payload,
                        idempotency_key="pg-late-race-key",
                        http_client=client,
                        now=t0,
                        estimated_cost_override=Decimal("0.40"),
                    )
                    return "gateway_settled"
                except GatewaySettlementConflictError:
                    return "gateway_conflict"

        gw_task = asyncio.create_task(late_gateway_worker())
        await entered.wait()

        # Recovery marks dispatched reservation + idempotency uncertain before the race
        t_after = t0 + timedelta(minutes=10)
        async with factory() as db:
            await reconcile_interrupted_gateway_state(db, now=t_after)
            idem = await db.scalar(
                select(GatewayIdempotencyRecord).where(
                    GatewayIdempotencyRecord.idempotency_key == "pg-late-race-key"
                )
            )
            assert idem is not None
            req_token = idem.id.hex

        async def operator_worker() -> str:
            async with factory() as db:
                try:
                    res = await reconcile_uncertain_request(
                        db,
                        request_token=req_token,
                        outcome="finalized",
                        operator="ops@tokenguard.io",
                        actual_cost=Decimal("0.30"),
                        currency="USD",
                        provider="openai",
                        model_name="gpt-4o-mini",
                        now=t_after,
                    )
                    return "operator_already" if res.already_reconciled else "operator_settled"
                except InvalidReconciliationStateError:
                    return "operator_conflict"

        # Release late provider response and launch operator reconciliation simultaneously!
        release.set()
        gw_outcome, op_outcome = await asyncio.gather(gw_task, operator_worker())

        # Strictly one writer wins; loser receives a controlled conflict / already-reconciled
        assert (gw_outcome, op_outcome) in {
            ("gateway_settled", "operator_already"),
            ("gateway_settled", "operator_conflict"),
            ("gateway_conflict", "operator_settled"),
        }

        async with factory() as db:
            logs = list(
                (await db.scalars(select(UsageLog).where(UsageLog.user_id == user.id))).all()
            )
            assert len(logs) == 1
            assert logs[0].cost_amount == Decimal("0.30000000")
            audits = list(
                (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.user_id == user.id,
                            AuditLog.event_type == "budget.reservation_reconciled",
                        )
                    )
                ).all()
            )
            expected_audits = 1 if op_outcome == "operator_settled" else 0
            assert len(audits) == expected_audits
            res_row = await db.scalar(
                select(BudgetReservation).where(BudgetReservation.request_token == req_token)
            )
            assert res_row is not None and res_row.status == "finalized"
    finally:
        await client.aclose()
        await cache.aclose()
        await isolated_engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin_engine.dispose()


async def test_usd_only_budget_and_reconciliation_currency_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F3 regression: USD-only budget spend, estimation, and reconciliation never mix currencies."""
    from app.modules.budgets.service import (
        UnsupportedBudgetCurrencyError,
        estimate_request_cost,
    )

    factory, user, gw_key, budget = await _make_env(tmp_path, monkeypatch)
    t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)

    try:
        async with factory() as db:
            # 1. EUR pricing is rejected by estimate_request_cost instead of mixing into USD
            db.add(
                ModelPricing(
                    provider="openai",
                    model_name="gpt-eur-only",
                    input_cost_per_million=Decimal("10.00000000"),
                    output_cost_per_million=Decimal("20.00000000"),
                    currency="EUR",
                    pricing_unit="per_1m_tokens",
                    effective_from=datetime(2026, 1, 1, tzinfo=UTC),
                    is_active=True,
                )
            )
            # 2. EUR UsageLog is NEVER silently summed into USD get_budget_spend
            db.add_all(
                [
                    UsageLog(
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        provider="openai",
                        model_name="gpt-4o-mini",
                        usage_source="provider_reported",
                        request_status="success",
                        cost_amount=Decimal("0.25000000"),
                        cost_status="complete",
                        currency="USD",
                        created_at=t0,
                    ),
                    UsageLog(
                        user_id=user.id,
                        gateway_key_id=gw_key.id,
                        provider="openai",
                        model_name="gpt-eur-only",
                        usage_source="provider_reported",
                        request_status="success",
                        cost_amount=Decimal("9.00000000"),
                        cost_status="complete",
                        currency="EUR",
                        created_at=t0,
                    ),
                ]
            )
            await db.commit()

            assert await get_budget_spend(db, budget, now=t0) == Decimal("0.25000000")

            with pytest.raises(UnsupportedBudgetCurrencyError):
                await estimate_request_cost(
                    db,
                    provider="openai",
                    model_name="gpt-eur-only",
                    messages=[ProviderChatMessage(role="user", content="Hello")],
                    now=t0,
                )

            # 3. Non-USD currency rejected by reconcile_uncertain_request
            with pytest.raises(InvalidReconciliationInputError, match="Only USD"):
                await reconcile_uncertain_request(
                    db,
                    request_token="any-token",
                    outcome="finalized",
                    operator="ops@tokenguard.io",
                    actual_cost=Decimal("1.00"),
                    currency="EUR",
                    now=t0,
                )
    finally:
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

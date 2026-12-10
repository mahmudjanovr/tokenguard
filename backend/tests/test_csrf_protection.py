"""Tests for Origin and X-Requested-With CSRF protection on cookie-authenticated mutations."""

from collections.abc import AsyncGenerator
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.db.models import User
from app.main import app


async def _make_session_factory(tmp_path: Path) -> async_sessionmaker[AsyncSession]:
    db_file = tmp_path / "csrf_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def test_csrf_protection_across_methods_origins_cookies_and_bearer(tmp_path: Path) -> None:
    """Verify Origin + X-Requested-With enforcement on cookie mutations while preserving Bearer."""
    factory = await _make_session_factory(tmp_path)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    valid_csrf = {
        "Origin": "http://localhost:3000",
        "X-Requested-With": "XMLHttpRequest",
    }
    try:
        with TestClient(app) as client:
            # CORS preflight allows X-Requested-With from configured frontend origin
            preflight = client.options(
                "/api/v1/budgets",
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type, x-requested-with",
                },
            )
            assert preflight.status_code == 200
            assert "x-requested-with" in preflight.headers.get(
                "access-control-allow-headers", ""
            ).lower()

            # Register & login (sets HttpOnly cookie AND returns Bearer JWT)
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "csrf@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert reg.status_code == 201
            login = client.post(
                "/api/v1/auth/login",
                json={"email": "csrf@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert login.status_code == 200
            bearer = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # Promote user to admin so PUT /api/v1/pricing/{id} can also be tested
            async with factory() as db:
                user = await db.scalar(select(User).where(User.email == "csrf@tokenguard.io"))
                assert user is not None
                user.is_admin = True
                await db.commit()

            # Safe GET with cookie only (no Origin/CSRF headers) succeeds
            assert client.get("/api/v1/auth/me").status_code == 200
            assert client.get("/api/v1/budgets").status_code == 200

            budget_payload = {
                "name": "CSRF Budget",
                "period": "monthly",
                "limit_amount": "10.00",
            }

            # 1. Missing Origin -> 403
            r_no_origin = client.post(
                "/api/v1/budgets",
                headers={"X-Requested-With": "XMLHttpRequest"},
                json=budget_payload,
            )
            assert r_no_origin.status_code == 403
            assert "Origin" in r_no_origin.json()["detail"]

            # 2. Untrusted cross-site Origin -> 403
            r_bad_origin = client.post(
                "/api/v1/budgets",
                headers={"Origin": "https://evil.example", "X-Requested-With": "XMLHttpRequest"},
                json=budget_payload,
            )
            assert r_bad_origin.status_code == 403
            assert "Origin" in r_bad_origin.json()["detail"]

            # 3. Valid Origin but missing X-Requested-With -> 403
            r_no_xrw = client.post(
                "/api/v1/budgets",
                headers={"Origin": "http://localhost:3000"},
                json=budget_payload,
            )
            assert r_no_xrw.status_code == 403
            assert "X-Requested-With" in r_no_xrw.json()["detail"]

            # 4. Valid Origin + wrong X-Requested-With -> 403
            r_wrong_xrw = client.post(
                "/api/v1/budgets",
                headers={"Origin": "http://localhost:3000", "X-Requested-With": "fetch"},
                json=budget_payload,
            )
            assert r_wrong_xrw.status_code == 403

            # 5. Valid cookie + valid Origin + valid X-Requested-With -> POST / PATCH / DELETE work
            r_post = client.post("/api/v1/budgets", headers=valid_csrf, json=budget_payload)
            assert r_post.status_code == 201
            budget_id = r_post.json()["id"]

            # PATCH blocked without CSRF headers, allowed with valid CSRF headers
            assert (
                client.patch(
                    f"/api/v1/budgets/{budget_id}",
                    json={"limit_amount": "20.00"},
                ).status_code
                == 403
            )
            assert (
                client.patch(
                    f"/api/v1/budgets/{budget_id}",
                    headers=valid_csrf,
                    json={"limit_amount": "20.00"},
                ).status_code
                == 200
            )

            # DELETE blocked without CSRF headers, allowed with valid CSRF headers
            assert client.delete(f"/api/v1/budgets/{budget_id}").status_code == 403
            assert (
                client.delete(f"/api/v1/budgets/{budget_id}", headers=valid_csrf).status_code
                == 204
            )

            # PUT (admin pricing) blocked without CSRF headers, allowed with valid CSRF headers
            p_create = client.post(
                "/api/v1/pricing",
                headers=valid_csrf,
                json={
                    "provider": "openai",
                    "model_name": "gpt-4o-mini",
                    "input_cost_per_million": "0.15",
                    "output_cost_per_million": "0.60",
                    "effective_from": "2026-01-01T00:00:00Z",
                },
            )
            assert p_create.status_code == 201
            pricing_id = p_create.json()["id"]
            assert (
                client.put(
                    f"/api/v1/pricing/{pricing_id}",
                    json={"source_url": "https://openai.com/api/pricing/"},
                ).status_code
                == 403
            )
            assert (
                client.put(
                    f"/api/v1/pricing/{pricing_id}",
                    headers=valid_csrf,
                    json={"source_url": "https://openai.com/api/pricing/"},
                ).status_code
                == 200
            )

            # Bodyless POST endpoints (gateway key revoke & logout) protected against CSRF
            k_resp = client.post(
                "/api/v1/gateway-keys",
                headers=valid_csrf,
                json={"name": "Key CSRF"},
            )
            assert k_resp.status_code == 201
            key_id = k_resp.json()["id"]
            assert client.post(f"/api/v1/gateway-keys/{key_id}/revoke").status_code == 403
            assert (
                client.post(
                    f"/api/v1/gateway-keys/{key_id}/revoke",
                    headers=valid_csrf,
                ).status_code
                == 200
            )

            # Programmatic Bearer requests work without Origin or X-Requested-With
            r_bearer = client.post(
                "/api/v1/rate-limits",
                headers=bearer,
                json={"name": "CLI Rule", "rpm_limit": 20},
            )
            assert r_bearer.status_code == 201
            rl_id = r_bearer.json()["id"]
            assert client.delete(f"/api/v1/rate-limits/{rl_id}", headers=bearer).status_code == 204

            # Logout blocked without CSRF headers, succeeds with valid CSRF headers
            assert client.post("/api/v1/auth/logout").status_code == 403
            assert client.post("/api/v1/auth/logout", headers=valid_csrf).status_code == 204
    finally:
        app.dependency_overrides.clear()
        await factory.kw["bind"].dispose()  # type: ignore[union-attr]

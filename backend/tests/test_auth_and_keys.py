"""Integration tests for auth, gateway API keys, and audit logging."""

from collections.abc import AsyncGenerator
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
from app.db.models import AuditLog, GatewayKey
from app.main import app
from app.modules.audit.service import record_audit_event
from app.modules.gateway.service import verify_gateway_key


async def _make_test_client(
    tmp_path: Path,
) -> tuple[
    TestClient,
    async_sessionmaker[AsyncSession],
    AsyncEngine,
]:
    db_path = tmp_path / "api_test.db"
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


async def test_auth_gateway_keys_and_audit_flow(tmp_path: Path) -> None:
    """Verify registration, duplicate rejection, login, /me, key lifecycle, and audit logs."""
    client, session_factory, engine = await _make_test_client(tmp_path)
    try:
        with client:
            # 1. Register user
            reg = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "Dev@TokenGuard.io",
                    "password": "SuperSecurePassword123!",
                    "full_name": "Dev User",
                },
            )
            assert reg.status_code == 201
            reg_data = reg.json()
            assert reg_data["email"] == "dev@tokenguard.io"
            assert "password_hash" not in reg_data
            assert "password" not in reg_data

            # 2. Duplicate registration rejected
            dup = client.post(
                "/api/v1/auth/register",
                json={"email": "dev@tokenguard.io", "password": "SuperSecurePassword123!"},
            )
            assert dup.status_code == 409

            # 3. Invalid login rejected
            bad_login = client.post(
                "/api/v1/auth/login",
                json={"email": "dev@tokenguard.io", "password": "WrongPassword123!"},
            )
            assert bad_login.status_code == 401

            # 4. Valid login returns JWT
            login = client.post(
                "/api/v1/auth/login",
                json={"email": "dev@tokenguard.io", "password": "SuperSecurePassword123!"},
            )
            assert login.status_code == 200
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 5. /me requires valid token (after clearing session cookie)
            client.cookies.clear()
            assert client.get("/api/v1/auth/me").status_code == 401
            assert client.get(
                "/api/v1/auth/me",
                headers={"Authorization": "Bearer invalid.token.here"},
            ).status_code == 401
            me = client.get("/api/v1/auth/me", headers=headers)
            assert me.status_code == 200
            assert me.json()["email"] == "dev@tokenguard.io"

            # 6. Create gateway API key (raw key returned once)
            created_key = client.post(
                "/api/v1/gateway-keys",
                headers=headers,
                json={"name": "CLI Key", "scopes": ["gateway:invoke"]},
            )
            assert created_key.status_code == 201
            key_body = created_key.json()
            raw_key = key_body["raw_key"]
            assert raw_key.startswith("tg_live_")
            assert "key_hash" not in key_body

            # 7. List gateway keys never exposes raw_key or key_hash
            listed = client.get("/api/v1/gateway-keys", headers=headers)
            assert listed.status_code == 200
            assert len(listed.json()) == 1
            assert "raw_key" not in listed.json()[0]
            assert "key_hash" not in listed.json()[0]

            # 8. Verify raw key via service, then revoke and confirm verification fails
            async with session_factory() as db:
                verified = await verify_gateway_key(db, raw_key)
                assert verified is not None
                assert verified.last_used_at is not None
                stored = await db.scalar(select(GatewayKey).where(GatewayKey.id == verified.id))
                assert stored is not None
                assert stored.key_hash != raw_key

            revoked = client.post(
                f"/api/v1/gateway-keys/{key_body['id']}/revoke",
                headers=headers,
            )
            assert revoked.status_code == 200
            assert revoked.json()["is_active"] is False
            assert revoked.json()["revoked_at"] is not None

            async with session_factory() as db:
                assert await verify_gateway_key(db, raw_key) is None

                # 9. Audit logs recorded and secret redaction works (including nested lists)
                await record_audit_event(
                    db,
                    event_type="security.test",
                    metadata={
                        "api_key": "sk-should-redact",
                        "nested": [{"provider_token": "tok-123"}, {"ok": "yes"}],
                        "safe_field": "ok",
                    },
                )
                await db.commit()
                logs = list((await db.scalars(select(AuditLog))).all())
                event_types = {log.event_type for log in logs}
                assert {
                    "auth.register",
                    "auth.login.failed",
                    "auth.login.success",
                    "gateway_key.created",
                    "gateway_key.revoked",
                    "security.test",
                }.issubset(event_types)
                sec_log = next(log for log in logs if log.event_type == "security.test")
                assert sec_log.metadata_json["api_key"] == "[REDACTED]"
                assert sec_log.metadata_json["nested"] == [
                    {"provider_token": "[REDACTED]"},
                    {"ok": "yes"},
                ]
                assert sec_log.metadata_json["safe_field"] == "ok"

            # 10. Cross-user isolation: User B cannot list or revoke User A's gateway key
            reg_b = client.post(
                "/api/v1/auth/register",
                json={"email": "other@tokenguard.io", "password": "AnotherSecurePassword123!"},
            )
            assert reg_b.status_code == 201
            login_b = client.post(
                "/api/v1/auth/login",
                json={"email": "other@tokenguard.io", "password": "AnotherSecurePassword123!"},
            )
            assert login_b.status_code == 200
            headers_b = {"Authorization": f"Bearer {login_b.json()['access_token']}"}
            assert client.get("/api/v1/gateway-keys", headers=headers_b).json() == []
            assert (
                client.post(
                    f"/api/v1/gateway-keys/{key_body['id']}/revoke",
                    headers=headers_b,
                ).status_code
                == 404
            )
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_httponly_cookie_session_and_logout(tmp_path: Path) -> None:
    """Verify /auth/login sets an HttpOnly cookie, /auth/me accepts it, and /auth/logout clears."""
    db_file = tmp_path / "cookie_auth_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "cookie@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert reg.status_code == 201
            assert reg.json()["is_admin"] is False

            login = client.post(
                "/api/v1/auth/login",
                json={"email": "cookie@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert login.status_code == 200
            set_cookie = login.headers.get("set-cookie", "")
            assert "tg_access_token=" in set_cookie
            assert "HttpOnly" in set_cookie

            # Authenticated via HttpOnly cookie without Authorization header
            me = client.get("/api/v1/auth/me")
            assert me.status_code == 200
            assert me.json()["email"] == "cookie@tokenguard.io"
            assert me.json()["is_admin"] is False

            # Logout clears the cookie (with valid CSRF headers) and subsequent /auth/me returns 401
            logout_resp = client.post(
                "/api/v1/auth/logout",
                headers={
                    "Origin": "http://localhost:3000",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            assert logout_resp.status_code == 204
            assert client.get("/api/v1/auth/me").status_code == 401
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


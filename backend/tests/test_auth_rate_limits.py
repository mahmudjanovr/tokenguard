"""Tests for per-IP rate limiting on authentication login and registration endpoints."""

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.redis import InMemoryCacheBackend
from app.main import app
from app.modules.auth.rate_limit import (
    AuthRateLimitExceededError,
    AuthRateLimitUnavailableError,
    enforce_auth_rate_limit,
    get_auth_cache,
)


class _FailingCache:
    async def get(self, key: str) -> str | None:
        raise RedisConnectionError("Redis offline")

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        raise RedisConnectionError("Redis offline")

    async def delete(self, key: str) -> int:
        raise RedisConnectionError("Redis offline")

    async def incr(self, key: str, amount: int = 1) -> int:
        raise RedisConnectionError("Redis offline")

    async def expire(self, key: str, seconds: int) -> bool:
        raise RedisConnectionError("Redis offline")

    async def ttl(self, key: str) -> int:
        raise RedisConnectionError("Redis offline")

    async def ping(self) -> bool:
        raise RedisConnectionError("Redis offline")

    async def aclose(self) -> None:
        return None


async def test_auth_rate_limit_window_and_reset() -> None:
    """Verify per-IP counter blocks after limit and resets on next window."""
    cache = InMemoryCacheBackend()
    try:
        t0 = 1_800_000_010.0
        h1 = await enforce_auth_rate_limit(
            cache, action="login", ip_address="198.51.100.1", limit=2, window_seconds=60, now_ts=t0
        )
        assert h1["X-RateLimit-Limit"] == "2"
        assert h1["X-RateLimit-Remaining"] == "1"

        h2 = await enforce_auth_rate_limit(
            cache,
            action="login",
            ip_address="198.51.100.1",
            limit=2,
            window_seconds=60,
            now_ts=t0 + 1,
        )
        assert h2["X-RateLimit-Remaining"] == "0"

        with pytest.raises(AuthRateLimitExceededError) as exc_info:
            await enforce_auth_rate_limit(
                cache,
                action="login",
                ip_address="198.51.100.1",
                limit=2,
                window_seconds=60,
                now_ts=t0 + 2,
            )
        assert exc_info.value.retry_after_seconds == 48

        # Different IP is unaffected
        h_other = await enforce_auth_rate_limit(
            cache,
            action="login",
            ip_address="198.51.100.2",
            limit=2,
            window_seconds=60,
            now_ts=t0 + 2,
        )
        assert h_other["X-RateLimit-Remaining"] == "1"

        # Window reset allows requests again
        h_reset = await enforce_auth_rate_limit(
            cache,
            action="login",
            ip_address="198.51.100.1",
            limit=2,
            window_seconds=60,
            now_ts=t0 + 60,
        )
        assert h_reset["X-RateLimit-Remaining"] == "1"
    finally:
        await cache.aclose()


async def test_auth_rate_limit_fails_closed_in_production_when_redis_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In production, Redis outages fail closed with AuthRateLimitUnavailableError."""
    monkeypatch.setattr(settings, "APP_ENV", "production")
    with pytest.raises(AuthRateLimitUnavailableError):
        await enforce_auth_rate_limit(
            _FailingCache(),
            action="login",
            ip_address="203.0.113.10",
            limit=5,
        )


async def test_login_and_register_http_429_and_headers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HTTP 429 + Retry-After on brute-force login and registration bursts."""
    monkeypatch.setattr(settings, "AUTH_LOGIN_RATE_LIMIT_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "AUTH_REGISTER_RATE_LIMIT_PER_MINUTE", 2)

    db_file = tmp_path / "auth_rl_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    cache = InMemoryCacheBackend()

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_auth_cache] = lambda: cache
    try:
        with TestClient(app) as client:
            ip_headers = {"X-Forwarded-For": "203.0.113.42"}
            r1 = client.post(
                "/api/v1/auth/register",
                headers=ip_headers,
                json={"email": "u1@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert r1.status_code == 201
            assert r1.headers["X-RateLimit-Remaining"] == "1"

            r2 = client.post(
                "/api/v1/auth/register",
                headers=ip_headers,
                json={"email": "u2@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert r2.status_code == 201
            assert r2.headers["X-RateLimit-Remaining"] == "0"

            r3 = client.post(
                "/api/v1/auth/register",
                headers=ip_headers,
                json={"email": "u3@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert r3.status_code == 429
            assert "Retry-After" in r3.headers
            assert r3.headers["X-RateLimit-Remaining"] == "0"

            # Brute-force login attempts from same IP hit 429 on 3rd attempt
            for _ in range(2):
                bad = client.post(
                    "/api/v1/auth/login",
                    headers=ip_headers,
                    json={"email": "u1@tokenguard.io", "password": "WrongPassword123!"},
                )
                assert bad.status_code == 401

            blocked = client.post(
                "/api/v1/auth/login",
                headers=ip_headers,
                json={"email": "u1@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert blocked.status_code == 429
            assert "Retry-After" in blocked.headers

            # Different IP can still log in legitimately
            ok = client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "203.0.113.99"},
                json={"email": "u1@tokenguard.io", "password": "VerySecurePassword123!"},
            )
            assert ok.status_code == 200
    finally:
        app.dependency_overrides.clear()
        await cache.aclose()
        await engine.dispose()

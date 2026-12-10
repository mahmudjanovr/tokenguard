"""Tests for trusted reverse-proxy boundaries and spoofed X-Forwarded-For defense."""

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings, settings
from app.core.database import Base, get_db
from app.core.network import resolve_client_ip_from_values
from app.core.redis import InMemoryCacheBackend
from app.main import app
from app.modules.auth.rate_limit import get_auth_cache


def test_trusted_proxies_setting_validation() -> None:
    """Settings validates IPv4/IPv6 IPs and CIDRs and rejects invalid entries."""
    default_cfg = Settings()
    assert default_cfg.TRUSTED_PROXIES == []

    parsed = Settings(TRUSTED_PROXIES="127.0.0.1, 10.0.0.0/8, fd00::/8")
    assert parsed.TRUSTED_PROXIES == ["127.0.0.1/32", "10.0.0.0/8", "fd00::/8"]

    parsed_json = Settings(TRUSTED_PROXIES='["192.168.1.10", "::1"]')
    assert parsed_json.TRUSTED_PROXIES == ["192.168.1.10/32", "::1/128"]

    with pytest.raises(ValueError, match="Invalid TRUSTED_PROXIES"):
        Settings(TRUSTED_PROXIES="not-an-ip")


def test_direct_requests_and_spoofed_xff_from_untrusted_peer() -> None:
    """Direct requests and spoofed X-Forwarded-For from untrusted peers never override peer IP."""
    # 1. Direct request without forwarded headers
    assert resolve_client_ip_from_values("198.51.100.7", None, trusted_proxies=[]) == "198.51.100.7"

    # 2. Spoofed X-Forwarded-For when TRUSTED_PROXIES is empty
    assert (
        resolve_client_ip_from_values("198.51.100.7", "203.0.113.99", trusted_proxies=[])
        == "198.51.100.7"
    )

    # 3. Spoofed X-Forwarded-For when peer is NOT in TRUSTED_PROXIES
    assert (
        resolve_client_ip_from_values(
            "198.51.100.7",
            "203.0.113.99",
            trusted_proxies=["10.0.0.0/8", "127.0.0.1"],
        )
        == "198.51.100.7"
    )


def test_trusted_proxy_single_and_multi_hop_right_to_left_resolution() -> None:
    """Walk X-Forwarded-For right-to-left, skipping trusted proxies, ignoring spoofed left hops."""
    trusted = ["10.0.0.0/8", "172.16.0.0/12"]

    # Single trusted proxy forwarding real client IP
    assert (
        resolve_client_ip_from_values("10.0.1.5", "203.0.113.42", trusted_proxies=trusted)
        == "203.0.113.42"
    )

    # Multiple trusted proxy hops + attacker-spoofed leftmost IP ("1.2.3.4")
    # Chain: attacker spoofed 1.2.3.4, real client 198.51.100.20, edge proxy 172.16.0.9
    assert (
        resolve_client_ip_from_values(
            "10.0.1.5",
            "1.2.3.4, 198.51.100.20, 172.16.0.9",
            trusted_proxies=trusted,
        )
        == "198.51.100.20"
    )


def test_malformed_empty_missing_headers_and_ipv6() -> None:
    """Handle malformed IPs, empty/missing headers, and IPv6 addresses & CIDRs safely."""
    trusted = ["10.0.0.0/8", "fd00::/8", "::1"]

    # Empty / whitespace / missing XFF falls back to peer IP
    assert resolve_client_ip_from_values("10.0.0.1", None, trusted_proxies=trusted) == "10.0.0.1"
    assert resolve_client_ip_from_values("10.0.0.1", "   ", trusted_proxies=trusted) == "10.0.0.1"
    assert resolve_client_ip_from_values("10.0.0.1", " , , ", trusted_proxies=trusted) == "10.0.0.1"

    # Malformed rightmost hop fails safe to peer IP (never trusts arbitrary strings)
    assert (
        resolve_client_ip_from_values(
            "10.0.0.1",
            "203.0.113.10, garbage-hop",
            trusted_proxies=trusted,
        )
        == "10.0.0.1"
    )

    # IPv6 trusted proxy forwarding canonicalized IPv6 client address
    assert (
        resolve_client_ip_from_values(
            "fd00::10",
            "2001:0db8:0000:0000::0001, fd00::20",
            trusted_proxies=trusted,
        )
        == "2001:db8::1"
    )

    # IPv6 loopback proxy forwarding IPv4 client
    assert (
        resolve_client_ip_from_values("::1", "198.51.100.55", trusted_proxies=trusted)
        == "198.51.100.55"
    )


async def test_forged_xff_cannot_bypass_auth_rate_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rotating forged X-Forwarded-For headers from an untrusted peer cannot bypass HTTP 429."""
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", [])
    monkeypatch.setattr(settings, "AUTH_LOGIN_RATE_LIMIT_PER_MINUTE", 2)
    monkeypatch.setattr("app.modules.auth.rate_limit.time.time", lambda: 1_800_000_010.0)

    db_file = tmp_path / "xff_bypass_test.db"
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
            # 3 attempts each with a DIFFERENT forged X-Forwarded-For IP
            r1 = client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "203.0.113.1"},
                json={"email": "victim@tokenguard.io", "password": "WrongPassword123!"},
            )
            assert r1.status_code == 401

            r2 = client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "203.0.113.2"},
                json={"email": "victim@tokenguard.io", "password": "WrongPassword123!"},
            )
            assert r2.status_code == 401

            r3 = client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "203.0.113.3"},
                json={"email": "victim@tokenguard.io", "password": "WrongPassword123!"},
            )
            assert r3.status_code == 429
            assert "Retry-After" in r3.headers
    finally:
        app.dependency_overrides.clear()
        await cache.aclose()
        await engine.dispose()

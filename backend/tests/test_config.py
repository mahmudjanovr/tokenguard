"""Tests for environment and production security validation."""

import base64

import pytest
from pydantic import ValidationError

from app.core.config import Settings

_VALID_AES_KEY = base64.urlsafe_b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

VALID_PROD_KWARGS = {
    "_env_file": None,
    "APP_ENV": "production",
    "DEBUG": False,
    "SECRET_KEY": "a-very-strong-production-secret-key-with-32-plus-chars",
    "CREDENTIALS_ENCRYPTION_KEY": _VALID_AES_KEY,
    "DATABASE_URL": "postgresql+asyncpg://user:pass@localhost:5432/tokenguard",
    "CACHE_BACKEND": "redis",
    "REDIS_URL": "redis://:pass@localhost:6379/0",
}


def test_production_defaults_pass_with_postgres_and_redis() -> None:
    """Production settings succeed when PostgreSQL, Redis, and strong secrets are set."""
    cfg = Settings(**VALID_PROD_KWARGS)
    assert cfg.APP_ENV == "production"
    assert cfg.CACHE_BACKEND == "redis"


def test_production_rejects_sqlite() -> None:
    """Production startup must fail if SQLite is configured."""
    with pytest.raises(ValidationError, match="SQLite DATABASE_URL"):
        Settings(**{**VALID_PROD_KWARGS, "DATABASE_URL": "sqlite+aiosqlite:///./dev.db"})


def test_production_rejects_in_memory_cache() -> None:
    """Production startup must fail if in-memory cache is configured."""
    with pytest.raises(ValidationError, match="CACHE_BACKEND='memory'"):
        Settings(**{**VALID_PROD_KWARGS, "CACHE_BACKEND": "memory"})


def test_staging_rejects_sqlite_and_memory_cache() -> None:
    """Staging also disallows SQLite and in-memory cache."""
    with pytest.raises(ValidationError, match="SQLite DATABASE_URL"):
        Settings(
            **{
                **VALID_PROD_KWARGS,
                "APP_ENV": "staging",
                "DATABASE_URL": "sqlite+aiosqlite:///./dev.db",
            }
        )
    with pytest.raises(ValidationError, match="CACHE_BACKEND='memory'"):
        Settings(**{**VALID_PROD_KWARGS, "APP_ENV": "staging", "CACHE_BACKEND": "memory"})


def test_production_rejects_debug_and_weak_secrets() -> None:
    """Production rejects DEBUG=True, placeholder SECRET_KEY, and empty encryption key."""
    with pytest.raises(ValidationError, match="DEBUG must be False"):
        Settings(**{**VALID_PROD_KWARGS, "DEBUG": True})

    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(**{**VALID_PROD_KWARGS, "SECRET_KEY": "change-me-in-production"})

    with pytest.raises(ValidationError, match="CREDENTIALS_ENCRYPTION_KEY"):
        Settings(**{**VALID_PROD_KWARGS, "CREDENTIALS_ENCRYPTION_KEY": ""})

    short_key = base64.urlsafe_b64encode(b"too-short").decode("ascii")
    with pytest.raises(ValidationError, match="32 bytes"):
        Settings(**{**VALID_PROD_KWARGS, "CREDENTIALS_ENCRYPTION_KEY": short_key})


def test_development_allows_sqlite_and_memory_cache() -> None:
    """Development and testing environments allow SQLite and in-memory cache."""
    for env in ("development", "testing"):
        cfg = Settings(
            _env_file=None,
            APP_ENV=env,
            DATABASE_URL="sqlite+aiosqlite:///./tokenguard_dev.db",
            CACHE_BACKEND="memory",
        )
        assert cfg.APP_ENV in ("development", "testing")
        assert cfg.CACHE_BACKEND == "memory"

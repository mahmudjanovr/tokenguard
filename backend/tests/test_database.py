"""Tests for async database connectivity and Neon/PostgreSQL URL normalization."""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import build_async_engine, normalize_database_url


async def test_sqlite_async_connectivity(tmp_path: Path) -> None:
    """Verify async SQLAlchemy works with SQLite + aiosqlite via build_async_engine."""
    db_file = tmp_path / "test_tokenguard.db"
    engine = build_async_engine(f"sqlite+aiosqlite:///{db_file}")
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    try:
        assert engine.url.drivername == "sqlite+aiosqlite"
        assert engine.pool._pre_ping is False
        async with session_factory() as session:
            result = await session.execute(text("SELECT 1"))
            assert result.scalar_one() == 1
    finally:
        await engine.dispose()


def test_normalize_database_url_neon_and_postgres_variants() -> None:
    """Verify runtime URL normalization handles Neon, postgres://, SSL, and SQLite."""
    neon_url, neon_args = normalize_database_url(
        "postgresql://user:pass@ep-demo.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert neon_url == "postgresql+asyncpg://user:pass@ep-demo.neon.tech/neondb"
    assert neon_args == {"ssl": "require"}

    pg_url, pg_args = normalize_database_url(
        "postgres://user:pass@ep-demo.neon.tech/neondb?sslmode=verify-full&application_name=tg"
    )
    assert pg_url == "postgresql+asyncpg://user:pass@ep-demo.neon.tech/neondb?application_name=tg"
    assert pg_args == {"ssl": "require"}

    disabled_url, disabled_args = normalize_database_url(
        "postgresql+asyncpg://user:pass@localhost:5432/tokenguard?sslmode=disable"
    )
    assert disabled_url == "postgresql+asyncpg://user:pass@localhost:5432/tokenguard"
    assert disabled_args == {"ssl": False}

    sqlite_url, sqlite_args = normalize_database_url("sqlite+aiosqlite:///./tokenguard_dev.db")
    assert sqlite_url == "sqlite+aiosqlite:///./tokenguard_dev.db"
    assert sqlite_args == {"check_same_thread": False}


def test_normalize_database_url_rejects_invalid_without_leaking_secrets() -> None:
    """Invalid or empty URLs raise ValueError without echoing credentials."""
    with pytest.raises(ValueError, match="empty"):
        normalize_database_url("   ")

    with pytest.raises(ValueError, match="Unsupported database URL scheme") as exc_info:
        normalize_database_url("mysql://secret_user:top_secret_pw@db.example.com/tokenguard")
    assert "secret_user" not in str(exc_info.value)
    assert "top_secret_pw" not in str(exc_info.value)


async def test_build_async_engine_configures_neon_postgres() -> None:
    """Verify build_async_engine configures direct Neon URLs with QueuePool and pool_pre_ping."""
    from sqlalchemy import pool

    engine = build_async_engine(
        "postgresql://user:pass@ep-demo.neon.tech/neondb?sslmode=require&channel_binding=require",
        pool_size=7,
        max_overflow=12,
        pool_recycle=180,
    )
    try:
        assert engine.url.drivername == "postgresql+asyncpg"
        assert "sslmode" not in engine.url.query
        assert "channel_binding" not in engine.url.query
        assert not isinstance(engine.pool, pool.NullPool)
        assert engine.pool._pre_ping is True
        assert engine.pool.size() == 7  # type: ignore[attr-defined]
    finally:
        await engine.dispose()


async def test_neon_pgbouncer_pooler_auto_detection_and_explicit_override() -> None:
    """Verify Neon -pooler endpoints disable prepared-statement cache and use NullPool in auto."""
    from sqlalchemy import pool

    pooler_url = (
        "postgresql://user:pass@ep-demo-pooler.us-east-2.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    )
    normalized, connect_args = normalize_database_url(pooler_url)
    assert normalized == "postgresql+asyncpg://user:pass@ep-demo-pooler.us-east-2.aws.neon.tech/neondb"
    assert connect_args == {"ssl": "require", "statement_cache_size": 0}

    # Auto mode selects NullPool for -pooler endpoints
    pooler_engine = build_async_engine(pooler_url, pool_mode="auto")
    try:
        assert isinstance(pooler_engine.pool, pool.NullPool)
    finally:
        await pooler_engine.dispose()

    # Non-Neon PgBouncer host with explicit use_pgbouncer=True
    custom_url = "postgresql://user:pass@pgbouncer.internal:6432/tokenguard?sslmode=require"
    _, custom_args = normalize_database_url(custom_url, use_pgbouncer=True)
    assert custom_args == {"ssl": "require", "statement_cache_size": 0}

    # Explicit pool_mode="queue" keeps QueuePool even with use_pgbouncer=True
    queue_engine = build_async_engine(custom_url, use_pgbouncer=True, pool_mode="queue")
    try:
        assert not isinstance(queue_engine.pool, pool.NullPool)
        assert queue_engine.pool._pre_ping is True
    finally:
        await queue_engine.dispose()


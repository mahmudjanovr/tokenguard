"""Async SQLAlchemy database engine, session factory, and declarative base."""

from collections.abc import AsyncGenerator
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import pool
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


def is_pgbouncer_url(raw_url: str) -> bool:
    """Detect Neon PgBouncer transaction-pooling hostnames (containing '-pooler.')."""
    if not raw_url:
        return False
    hostname = (urlsplit(raw_url.strip()).hostname or "").lower()
    return "-pooler." in hostname


def normalize_database_url(
    raw_url: str,
    *,
    use_pgbouncer: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Normalize SQLite or Neon/PostgreSQL URLs for async SQLAlchemy drivers.

    - Preserves SQLite URLs and sets ``check_same_thread=False``.
    - Converts ``postgres://`` and ``postgresql://`` to ``postgresql+asyncpg://``.
    - Maps ``sslmode=require|verify-ca|verify-full`` to ``connect_args["ssl"] = "require"``
      and ``sslmode=disable`` to ``connect_args["ssl"] = False``.
    - Strips ``channel_binding`` and ``sslmode`` query parameters unsupported by ``asyncpg``.
    - Disables ``asyncpg`` prepared-statement caching (``statement_cache_size=0``) when
      targeting PgBouncer transaction pooling (explicit flag or Neon ``-pooler.`` hostname).
    - Never echoes raw URLs or credentials in raised exceptions.
    """
    stripped = raw_url.strip() if raw_url else ""
    if not stripped:
        raise ValueError("Database URL is empty")

    parts = urlsplit(stripped)
    if parts.scheme in ("sqlite", "sqlite+aiosqlite"):
        return stripped, {"check_same_thread": False}

    if parts.scheme in ("postgres", "postgresql", "postgresql+asyncpg"):
        scheme = "postgresql+asyncpg"
    else:
        raise ValueError("Unsupported database URL scheme")

    connect_args: dict[str, Any] = {}
    filtered_query: list[tuple[str, str]] = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered == "channel_binding":
            continue
        if lowered == "sslmode":
            ssl_val = value.lower()
            if ssl_val in ("require", "verify-ca", "verify-full"):
                connect_args["ssl"] = "require"
            elif ssl_val == "disable":
                connect_args["ssl"] = False
            continue
        filtered_query.append((key, value))

    if use_pgbouncer or is_pgbouncer_url(stripped):
        connect_args["statement_cache_size"] = 0

    normalized = urlunsplit(
        (scheme, parts.netloc, parts.path, urlencode(filtered_query), parts.fragment)
    )
    return normalized, connect_args


def build_async_engine(
    database_url: str,
    *,
    echo: bool = False,
    use_pgbouncer: bool | None = None,
    pool_mode: Literal["auto", "queue", "null"] | None = None,
    pool_size: int | None = None,
    max_overflow: int | None = None,
    pool_recycle: int | None = None,
    pool_timeout: int | None = None,
) -> AsyncEngine:
    """Create a configured async SQLAlchemy engine for SQLite, direct PG, or PgBouncer."""
    pgbouncer_enabled = (
        settings.DB_USE_PGBOUNCER if use_pgbouncer is None else use_pgbouncer
    ) or is_pgbouncer_url(database_url)
    normalized_url, connect_args = normalize_database_url(
        database_url,
        use_pgbouncer=pgbouncer_enabled,
    )
    is_sqlite = normalized_url.startswith("sqlite")
    if is_sqlite:
        return create_async_engine(
            normalized_url,
            echo=echo,
            pool_pre_ping=False,
            connect_args=connect_args,
        )

    effective_mode = settings.DB_POOL_MODE if pool_mode is None else pool_mode
    use_null_pool = effective_mode == "null" or (
        effective_mode == "auto" and pgbouncer_enabled
    )
    if use_null_pool:
        return create_async_engine(
            normalized_url,
            echo=echo,
            poolclass=pool.NullPool,
            connect_args=connect_args,
        )

    return create_async_engine(
        normalized_url,
        echo=echo,
        pool_pre_ping=True,
        pool_size=settings.DB_POOL_SIZE if pool_size is None else pool_size,
        max_overflow=settings.DB_MAX_OVERFLOW if max_overflow is None else max_overflow,
        pool_recycle=(
            settings.DB_POOL_RECYCLE_SECONDS if pool_recycle is None else pool_recycle
        ),
        pool_timeout=(
            settings.DB_POOL_TIMEOUT_SECONDS if pool_timeout is None else pool_timeout
        ),
        connect_args=connect_args,
    )


engine = build_async_engine(settings.DATABASE_URL, echo=settings.DEBUG)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session for request-scoped dependencies."""
    async with AsyncSessionLocal() as session:
        yield session

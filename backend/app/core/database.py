"""Async SQLAlchemy database engine, session factory, and declarative base."""

from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


def normalize_database_url(raw_url: str) -> tuple[str, dict[str, Any]]:
    """Normalize SQLite or Neon/PostgreSQL URLs for async SQLAlchemy drivers.

    - Preserves SQLite URLs and sets ``check_same_thread=False``.
    - Converts ``postgres://`` and ``postgresql://`` to ``postgresql+asyncpg://``.
    - Maps ``sslmode=require|verify-ca|verify-full`` to ``connect_args["ssl"] = "require"``
      and ``sslmode=disable`` to ``connect_args["ssl"] = False``.
    - Strips ``channel_binding`` and ``sslmode`` query parameters unsupported by ``asyncpg``.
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

    normalized = urlunsplit(
        (scheme, parts.netloc, parts.path, urlencode(filtered_query), parts.fragment)
    )
    return normalized, connect_args


def build_async_engine(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """Create a configured async SQLAlchemy engine from a raw database URL."""
    normalized_url, connect_args = normalize_database_url(database_url)
    is_sqlite = normalized_url.startswith("sqlite")
    return create_async_engine(
        normalized_url,
        echo=echo,
        pool_pre_ping=not is_sqlite,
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

"""Safe in-memory Neon/PostgreSQL URL normalization and isolated test schema helpers."""

import re
import secrets
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

_SCHEMA_NAME_RE = re.compile(r"^tokenguard_test_[0-9a-f]{12}$")


def generate_isolated_schema_name() -> str:
    """Generate a unique, validated ephemeral schema name for PostgreSQL tests."""
    return f"tokenguard_test_{secrets.token_hex(6)}"


def validate_isolated_schema_name(schema_name: str) -> str:
    """Ensure a test schema name is strictly an ephemeral tokenguard_test_* identifier."""
    if not _SCHEMA_NAME_RE.match(schema_name):
        raise ValueError("Invalid isolated test schema name")
    return schema_name


def normalize_asyncpg_url(raw_url: str) -> tuple[str, dict[str, Any]]:
    """Convert a Neon/PostgreSQL URL into an asyncpg-compatible URL and connect_args.

    - Converts postgres:// or postgresql:// to postgresql+asyncpg://.
    - Maps sslmode=require (or verify-ca/verify-full) to connect_args['ssl'] = 'require'.
    - Strips unsupported channel_binding and sslmode query parameters.
    - Never includes credentials or raw URLs in raised exceptions.
    """
    if not raw_url or not raw_url.strip():
        raise ValueError("PostgreSQL test URL is empty")

    parts = urlsplit(raw_url.strip())
    if parts.scheme in ("postgres", "postgresql") or parts.scheme == "postgresql+asyncpg":
        scheme = "postgresql+asyncpg"
    else:
        raise ValueError("Unsupported database URL scheme for PostgreSQL test")

    connect_args: dict[str, Any] = {}
    filtered_query: list[tuple[str, str]] = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered == "channel_binding":
            continue
        if lowered == "sslmode":
            if value.lower() in ("require", "verify-ca", "verify-full"):
                connect_args["ssl"] = "require"
            elif value.lower() == "disable":
                connect_args["ssl"] = False
            continue
        filtered_query.append((key, value))

    normalized = urlunsplit(
        (scheme, parts.netloc, parts.path, urlencode(filtered_query), parts.fragment)
    )
    return normalized, connect_args


def create_isolated_pg_engine(
    pg_url: str,
    connect_args: dict[str, Any],
    schema_name: str,
) -> AsyncEngine:
    """Create an async PostgreSQL engine that enforces SET LOCAL search_path on every begin.

    Using a SQLAlchemy 'begin' event listener rather than startup server_settings ensures
    isolation even behind Neon PgBouncer transaction pooling or role-level defaults.
    """
    validated = validate_isolated_schema_name(schema_name)
    engine = create_async_engine(pg_url, connect_args=connect_args)

    @event.listens_for(engine.sync_engine, "begin")
    def _set_isolated_search_path(conn: Connection) -> None:
        conn.execute(text(f"SET LOCAL search_path TO {validated}"))

    return engine


async def check_test_schema_exists(raw_url: str, schema_name: str) -> bool:
    """Read-only check whether a validated tokenguard_test_* schema exists."""
    validated = validate_isolated_schema_name(schema_name)
    pg_url, connect_args = normalize_asyncpg_url(raw_url)
    engine = create_async_engine(pg_url, connect_args=connect_args)
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(
                text(
                    "SELECT EXISTS("
                    "SELECT 1 FROM information_schema.schemata WHERE schema_name = :name"
                    ")"
                ),
                {"name": validated},
            )
            return bool(exists)
    finally:
        await engine.dispose()

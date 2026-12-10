"""Alembic async migration environment configuration."""

import asyncio
import re
from logging.config import fileConfig

from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.core.config import settings
from app.core.database import Base, normalize_database_url
from app.db import models as _models  # noqa: F401 - register ORM models for Alembic

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", settings.DATABASE_URL.replace("%", "%%"))

target_metadata = Base.metadata


_is_sqlite = (config.get_main_option("sqlalchemy.url") or "").startswith("sqlite")
_TEST_SCHEMA_RE = re.compile(r"^tokenguard_test_[0-9a-f]{12}$")


def _get_isolated_schema() -> str | None:
    schema = config.get_main_option("tokenguard_test_schema")
    if not schema:
        return None
    if not _TEST_SCHEMA_RE.match(schema):
        raise ValueError("Invalid tokenguard_test_schema option")
    return schema


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    raw_url = config.get_main_option("sqlalchemy.url") or ""
    url, _ = normalize_database_url(raw_url)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url.startswith("sqlite"),
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Execute migrations against a live database connection."""
    isolated_schema = _get_isolated_schema()
    if isolated_schema is not None:
        connection.execute(text(f"SET search_path TO {isolated_schema}"))
        current = connection.scalar(text("SELECT current_schema()"))
        if current != isolated_schema:
            raise RuntimeError(
                f"Alembic isolation check failed: {current!r} != {isolated_schema!r}"
            )
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=_is_sqlite,
        version_table_schema=isolated_schema,
    )

    with context.begin_transaction():
        if isolated_schema is not None:
            connection.execute(text(f"SET LOCAL search_path TO {isolated_schema}"))
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create an async engine and run migrations."""
    section = dict(config.get_section(config.config_ini_section, {}))
    raw_url = section.get("sqlalchemy.url") or config.get_main_option("sqlalchemy.url") or ""
    normalized_url, connect_args = normalize_database_url(
        raw_url,
        use_pgbouncer=settings.DB_USE_PGBOUNCER,
    )
    section["sqlalchemy.url"] = normalized_url
    if config.get_main_option("tokenguard_ssl_require") == "1":
        connect_args["ssl"] = "require"
    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )

    async with connectable.begin() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

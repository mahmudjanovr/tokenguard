"""Local unit tests for Neon URL normalization and isolated PostgreSQL schema helpers."""

from unittest.mock import MagicMock

import pytest
from sqlalchemy import event

from tests.pg_test_utils import (
    check_test_schema_exists,
    create_isolated_pg_engine,
    generate_isolated_schema_name,
    normalize_asyncpg_url,
    validate_isolated_schema_name,
)


def test_normalize_asyncpg_url_conversions_and_ssl() -> None:
    """Verify scheme rewriting, sslmode mapping, and channel_binding removal."""
    url1, args1 = normalize_asyncpg_url(
        "postgresql://user:pass@ep-demo.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert url1 == "postgresql+asyncpg://user:pass@ep-demo.neon.tech/neondb"
    assert args1 == {"ssl": "require"}

    url2, args2 = normalize_asyncpg_url(
        "postgres://user:pass@ep-demo.neon.tech/neondb?sslmode=require&application_name=tg"
    )
    assert url2 == "postgresql+asyncpg://user:pass@ep-demo.neon.tech/neondb?application_name=tg"
    assert args2 == {"ssl": "require"}

    url3, args3 = normalize_asyncpg_url("postgresql+asyncpg://u:p@localhost:5432/db")
    assert url3 == "postgresql+asyncpg://u:p@localhost:5432/db"
    assert args3 == {}


def test_normalize_asyncpg_url_rejects_invalid_and_never_leaks_credentials() -> None:
    """Invalid URLs raise ValueError without echoing secrets."""
    with pytest.raises(ValueError, match="empty"):
        normalize_asyncpg_url("")

    with pytest.raises(ValueError, match="Unsupported database URL scheme") as exc_info:
        normalize_asyncpg_url("mysql://secret_user:super_secret_pw@host/db")
    assert "super_secret_pw" not in str(exc_info.value)
    assert "secret_user" not in str(exc_info.value)


def test_isolated_schema_name_generation_and_validation() -> None:
    """Schema names follow tokenguard_test_<12hex> and reject public or injection strings."""
    s1 = generate_isolated_schema_name()
    s2 = generate_isolated_schema_name()
    assert s1 != s2
    assert validate_isolated_schema_name(s1) == s1

    for bad in ("public", "pg_catalog", "tokenguard_test_123", "tokenguard_test_abcd; DROP"):
        with pytest.raises(ValueError, match="Invalid isolated test schema name"):
            validate_isolated_schema_name(bad)


async def test_create_isolated_pg_engine_registers_begin_search_path_listener() -> None:
    """Verify begin listener executes SET LOCAL search_path TO <schema> with no public fallback."""
    schema = generate_isolated_schema_name()
    engine = create_isolated_pg_engine(
        "postgresql+asyncpg://u:p@localhost:5432/db",
        {"ssl": "require"},
        schema,
    )
    try:
        listeners = list(engine.sync_engine.dispatch.begin)
        assert len(listeners) == 1
        fake_conn = MagicMock()
        for fn in listeners:
            fn(fake_conn)
        fake_conn.execute.assert_called_once()
        sql_text = str(fake_conn.execute.call_args[0][0])
        assert sql_text == f"SET LOCAL search_path TO {schema}"
        assert "public" not in sql_text
        assert event.contains(engine.sync_engine, "begin", listeners[0])
    finally:
        await engine.dispose()


async def test_check_test_schema_exists_rejects_non_test_schema() -> None:
    """check_test_schema_exists rejects public or arbitrary schema names before connecting."""
    with pytest.raises(ValueError, match="Invalid isolated test schema name"):
        await check_test_schema_exists("postgresql://u:p@localhost/db", "public")

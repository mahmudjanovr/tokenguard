"""Tests for SQLite async database connectivity in development/testing."""

from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


async def test_sqlite_async_connectivity(tmp_path: Path) -> None:
    """Verify async SQLAlchemy works with SQLite + aiosqlite."""
    db_file = tmp_path / "test_tokenguard.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        pool_pre_ping=False,
        connect_args={"check_same_thread": False},
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    try:
        async with session_factory() as session:
            result = await session.execute(text("SELECT 1"))
            assert result.scalar_one() == 1
    finally:
        await engine.dispose()

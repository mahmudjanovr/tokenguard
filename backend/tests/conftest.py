"""Shared pytest fixtures for backend test isolation."""

from collections.abc import AsyncGenerator

import pytest

from app.modules.auth.rate_limit import reset_fallback_auth_cache


@pytest.fixture(autouse=True)
async def _clear_auth_rate_limit_fallback() -> AsyncGenerator[None, None]:
    """Ensure per-IP auth rate-limit fallback counters do not bleed across tests."""
    await reset_fallback_auth_cache()
    yield
    await reset_fallback_auth_cache()

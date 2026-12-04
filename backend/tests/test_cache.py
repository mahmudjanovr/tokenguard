"""Tests for the InMemoryCacheBackend used in Docker-free development."""

import asyncio

from app.core.redis import InMemoryCacheBackend


async def test_in_memory_cache_crud_and_incr() -> None:
    """Verify basic get/set/delete/incr/ping operations."""
    cache = InMemoryCacheBackend()
    assert await cache.ping() is True
    assert await cache.get("missing") is None
    assert await cache.ttl("missing") == -2

    assert await cache.set("k1", "v1") is True
    assert await cache.get("k1") == "v1"
    assert await cache.ttl("k1") == -1

    assert await cache.incr("counter") == 1
    assert await cache.incr("counter", 4) == 5
    assert await cache.get("counter") == "5"

    assert await cache.delete("k1") == 1
    assert await cache.get("k1") is None
    await cache.aclose()


async def test_in_memory_cache_ttl_expiration() -> None:
    """Verify keys expire after TTL elapses."""
    cache = InMemoryCacheBackend()
    await cache.set("ephemeral", "42", ex=1)
    assert await cache.get("ephemeral") == "42"
    assert 0 <= await cache.ttl("ephemeral") <= 1

    await asyncio.sleep(1.05)
    assert await cache.get("ephemeral") is None
    assert await cache.ttl("ephemeral") == -2

    # expire() on existing key vs missing key
    await cache.set("k2", "val")
    assert await cache.expire("k2", 1) is True
    assert await cache.expire("nonexistent", 10) is False
    await asyncio.sleep(1.05)
    assert await cache.get("k2") is None
    await cache.aclose()

"""Cache and rate-limit backend abstraction (Redis default, in-memory for dev/test)."""

import asyncio
import time
from typing import Protocol

from redis.asyncio import Redis

from app.core.config import settings


class CacheBackend(Protocol):
    """Minimal async key-value/counter interface backed by Redis or in-memory store."""

    async def get(self, key: str) -> str | None: ...
    async def set(self, key: str, value: str, ex: int | None = None) -> bool: ...
    async def delete(self, key: str) -> int: ...
    async def incr(self, key: str, amount: int = 1) -> int: ...
    async def expire(self, key: str, seconds: int) -> bool: ...
    async def ttl(self, key: str) -> int: ...
    async def ping(self) -> bool: ...
    async def aclose(self) -> None: ...


class RedisCacheBackend:
    """Production cache backend wrapping redis.asyncio.Redis."""

    def __init__(self, url: str) -> None:
        self._client: Redis = Redis.from_url(url, encoding="utf-8", decode_responses=True)

    async def get(self, key: str) -> str | None:
        result = await self._client.get(key)
        return str(result) if result is not None else None

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        return bool(await self._client.set(key, value, ex=ex))

    async def delete(self, key: str) -> int:
        return int(await self._client.delete(key))

    async def incr(self, key: str, amount: int = 1) -> int:
        return int(await self._client.incr(key, amount))

    async def expire(self, key: str, seconds: int) -> bool:
        return bool(await self._client.expire(key, seconds))

    async def ttl(self, key: str) -> int:
        return int(await self._client.ttl(key))

    async def ping(self) -> bool:
        return bool(await self._client.ping())

    async def aclose(self) -> None:
        await self._client.aclose()


class InMemoryCacheBackend:
    """Ephemeral, single-process in-memory cache for Docker-free dev/test only."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}
        self._lock = asyncio.Lock()

    def _evict_if_expired(self, key: str) -> bool:
        entry = self._store.get(key)
        if entry is None:
            return False
        _, expires_at = entry
        if expires_at is not None and time.monotonic() >= expires_at:
            del self._store[key]
            return True
        return False

    async def get(self, key: str) -> str | None:
        async with self._lock:
            self._evict_if_expired(key)
            entry = self._store.get(key)
            return entry[0] if entry is not None else None

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        if ex is not None and ex <= 0:
            async with self._lock:
                self._store.pop(key, None)
            return True
        expires_at = (time.monotonic() + ex) if ex is not None else None
        async with self._lock:
            self._store[key] = (value, expires_at)
        return True

    async def delete(self, key: str) -> int:
        async with self._lock:
            self._evict_if_expired(key)
            return 1 if self._store.pop(key, None) is not None else 0

    async def incr(self, key: str, amount: int = 1) -> int:
        async with self._lock:
            self._evict_if_expired(key)
            entry = self._store.get(key)
            if entry is None:
                new_val = amount
                expires_at = None
            else:
                new_val = int(entry[0]) + amount
                expires_at = entry[1]
            self._store[key] = (str(new_val), expires_at)
            return new_val

    async def expire(self, key: str, seconds: int) -> bool:
        async with self._lock:
            self._evict_if_expired(key)
            entry = self._store.get(key)
            if entry is None:
                return False
            if seconds <= 0:
                del self._store[key]
                return True
            self._store[key] = (entry[0], time.monotonic() + seconds)
            return True

    async def ttl(self, key: str) -> int:
        async with self._lock:
            self._evict_if_expired(key)
            entry = self._store.get(key)
            if entry is None:
                return -2
            if entry[1] is None:
                return -1
            remaining = int(entry[1] - time.monotonic())
            return max(remaining, 0)

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        async with self._lock:
            self._store.clear()


_cache_client: CacheBackend | None = None


def get_cache_client() -> CacheBackend:
    """Return the configured cache backend (Redis in production, memory only in dev/test)."""
    global _cache_client
    if _cache_client is None:
        if settings.CACHE_BACKEND == "memory":
            _cache_client = InMemoryCacheBackend()
        else:
            _cache_client = RedisCacheBackend(settings.REDIS_URL)
    return _cache_client


async def close_cache_client() -> None:
    """Close the active cache backend on application shutdown."""
    global _cache_client
    if _cache_client is not None:
        await _cache_client.aclose()
        _cache_client = None

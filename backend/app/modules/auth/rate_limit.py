"""Per-IP brute-force rate limiting for authentication endpoints."""

import time
from typing import Literal

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import CacheBackend, InMemoryCacheBackend, get_cache_client

AuthAction = Literal["login", "register"]

_FALLBACK_AUTH_CACHE = InMemoryCacheBackend()


class AuthRateLimitExceededError(Exception):
    """Raised when an IP exceeds the configured auth request rate limit."""

    def __init__(
        self,
        *,
        action: AuthAction,
        limit: int,
        retry_after_seconds: int,
    ) -> None:
        super().__init__(
            f"Too many {action} attempts. Please try again in {retry_after_seconds} seconds."
        )
        self.action = action
        self.limit = limit
        self.retry_after_seconds = retry_after_seconds


class AuthRateLimitUnavailableError(RuntimeError):
    """Raised in staging/production when the Redis rate-limit backend is unreachable."""


def get_auth_cache() -> CacheBackend:
    """Provide the cache backend used for auth rate limiting (overridable in tests)."""
    return get_cache_client()


async def reset_fallback_auth_cache() -> None:
    """Clear the dev/test fallback auth cache (used by test fixtures)."""
    await _FALLBACK_AUTH_CACHE.aclose()


async def _increment_window(
    cache: CacheBackend,
    *,
    key: str,
    window_seconds: int,
) -> int:
    ttl_seconds = window_seconds + 5
    try:
        count = await cache.incr(key, 1)
        if count == 1:
            await cache.expire(key, ttl_seconds)
        return count
    except (RedisError, OSError) as exc:
        if settings.APP_ENV not in ("development", "testing"):
            raise AuthRateLimitUnavailableError(
                "Authentication rate-limit store is temporarily unavailable"
            ) from exc
        count = await _FALLBACK_AUTH_CACHE.incr(key, 1)
        if count == 1:
            await _FALLBACK_AUTH_CACHE.expire(key, ttl_seconds)
        return count


async def enforce_auth_rate_limit(
    cache: CacheBackend,
    *,
    action: AuthAction,
    ip_address: str | None,
    limit: int | None = None,
    window_seconds: int | None = None,
    now_ts: float | None = None,
) -> dict[str, str]:
    """Enforce per-IP fixed-window rate limits for login and registration."""
    resolved_limit = (
        limit
        if limit is not None
        else (
            settings.AUTH_LOGIN_RATE_LIMIT_PER_MINUTE
            if action == "login"
            else settings.AUTH_REGISTER_RATE_LIMIT_PER_MINUTE
        )
    )
    resolved_window = max(
        1,
        window_seconds if window_seconds is not None else settings.AUTH_RATE_LIMIT_WINDOW_SECONDS,
    )
    client_ip = (ip_address or "unknown").strip()
    ts = int(now_ts if now_ts is not None else time.time())
    bucket = ts // resolved_window
    reset_seconds = max(1, resolved_window - (ts % resolved_window))

    key = f"tokenguard:auth_rl:{action}:{client_ip}:{bucket}"
    count = await _increment_window(cache, key=key, window_seconds=resolved_window)

    if count > resolved_limit:
        raise AuthRateLimitExceededError(
            action=action,
            limit=resolved_limit,
            retry_after_seconds=reset_seconds,
        )

    remaining = max(0, resolved_limit - count)
    return {
        "X-RateLimit-Limit": str(resolved_limit),
        "X-RateLimit-Remaining": str(remaining),
        "X-RateLimit-Reset": str(reset_seconds),
    }

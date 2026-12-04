"""Shared async HTTP request and error-normalization helpers for provider adapters."""

import re
from typing import Any

import httpx

from app.modules.providers.exceptions import (
    ProviderAuthError,
    ProviderBadResponseError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)

DEFAULT_PROVIDER_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{10,}\b"),
    re.compile(r"\btg_live_[A-Za-z0-9_-]{6,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{6,}"),
    re.compile(r"(?i)\b(x-(?:goog-)?api-key)\s*[:=]\s*\S+"),
)


def scrub_sensitive_text(text: str) -> str:
    """Redact API key-like patterns from upstream error messages."""
    scrubbed = text
    for pattern in _SECRET_PATTERNS:
        scrubbed = pattern.sub("[REDACTED]", scrubbed)
    return scrubbed


def _extract_safe_error_detail(response: httpx.Response) -> str:
    """Extract a concise, redacted error message from an upstream HTTP error response."""
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return scrub_sensitive_text(err["message"][:300])
        if isinstance(payload.get("message"), str):
            return scrub_sensitive_text(payload["message"][:300])
    return f"HTTP {response.status_code}"


def raise_for_provider_status(provider: str, response: httpx.Response) -> None:
    """Map upstream HTTP error status codes to normalized ProviderError subclasses."""
    if 200 <= response.status_code < 300:
        return
    detail = _extract_safe_error_detail(response)
    if response.status_code in (401, 403):
        raise ProviderAuthError(provider, f"Authentication failed: {detail}")
    if response.status_code == 429:
        raise ProviderRateLimitError(provider, f"Rate limit exceeded: {detail}")
    if response.status_code in (400, 404, 422):
        raise ProviderInvalidRequestError(provider, f"Invalid request: {detail}")
    raise ProviderError(
        provider=provider,
        message=f"Upstream error ({response.status_code}): {detail}",
        error_code="upstream_error",
        status_code=502,
    )


async def request_provider_json(
    *,
    provider: str,
    method: str,
    url: str,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Execute an async HTTP request to a provider and return a parsed JSON object."""
    owns_client = client is None
    http_client = client or httpx.AsyncClient(timeout=DEFAULT_PROVIDER_TIMEOUT)
    try:
        response = await http_client.request(method, url, headers=headers, json=json_body)
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError(provider, f"{provider} request timed out") from exc
    except httpx.HTTPError as exc:
        raise ProviderError(
            provider=provider,
            message=f"{provider} transport error: {type(exc).__name__}",
            error_code="upstream_error",
            status_code=502,
        ) from exc
    finally:
        if owns_client:
            await http_client.aclose()

    raise_for_provider_status(provider, response)
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderBadResponseError(provider, f"{provider} returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise ProviderBadResponseError(provider, f"{provider} returned non-object JSON payload")
    return data

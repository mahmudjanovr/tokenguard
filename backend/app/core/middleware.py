"""Security headers and request observability middleware for TokenGuard."""

import re
import time
import uuid
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.config import settings
from app.core.logging import log_http_request
from app.core.network import resolve_client_ip
from app.modules.auth.dependencies import SESSION_COOKIE_NAME

_API_CSP = "default-src 'none'; frame-ancestors 'none'"
_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CSRF_EXEMPT_SUFFIXES = ("/auth/login", "/auth/register", "/gateway/chat/completions")
_REQUIRED_CSRF_HEADER = "X-Requested-With"
_REQUIRED_CSRF_VALUE = "XMLHttpRequest"


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


def _resolve_request_id(raw: str | None) -> str:
    if raw:
        candidate = raw.strip()
        if _SAFE_REQUEST_ID_RE.match(candidate):
            return candidate
    return str(uuid.uuid4())


class CSRFProtectionMiddleware(BaseHTTPMiddleware):
    """Enforce Origin allowlist and X-Requested-With header on cookie-authenticated mutations."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if request.method.upper() not in _MUTATING_METHODS:
            return await call_next(request)

        if any(request.url.path.endswith(suffix) for suffix in _CSRF_EXEMPT_SUFFIXES):
            return await call_next(request)

        # Programmatic Bearer / X-API-Key requests are not vulnerable to cookie CSRF
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer ") or request.headers.get("x-api-key"):
            return await call_next(request)

        # Only enforce browser CSRF checks when a session cookie is present
        if SESSION_COOKIE_NAME not in request.cookies:
            return await call_next(request)

        origin = request.headers.get("origin")
        allowed_origins = {_normalize_origin(o) for o in settings.BACKEND_CORS_ORIGINS}
        if not origin or _normalize_origin(origin) not in allowed_origins:
            return JSONResponse(
                status_code=403,
                content={"detail": "CSRF validation failed: missing or untrusted Origin header"},
            )

        requested_with = request.headers.get(_REQUIRED_CSRF_HEADER)
        if requested_with != _REQUIRED_CSRF_VALUE:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "CSRF validation failed: missing or invalid X-Requested-With header"
                    )
                },
            )

        return await call_next(request)


class RequestObservabilityMiddleware(BaseHTTPMiddleware):
    """Propagate X-Request-ID and emit structured JSON logs without leaking secrets."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = _resolve_request_id(request.headers.get("x-request-id"))
        request.state.request_id = request_id
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            duration_ms = (time.perf_counter() - started) * 1000.0
            log_http_request(
                request_id=request_id,
                method=request.method,
                path=request.url.path,
                status_code=status_code,
                duration_ms=duration_ms,
                client_ip=resolve_client_ip(request),
            )


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach production-safe HTTP security headers to every API response."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )

        is_docs_route = any(request.url.path.endswith(suffix) for suffix in _DOCS_PATHS)
        if not is_docs_route:
            response.headers.setdefault("Content-Security-Policy", _API_CSP)

        if settings.APP_ENV == "production":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )

        return response

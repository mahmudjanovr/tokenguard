"""Normalized provider error hierarchy."""


class ProviderError(Exception):
    """Base normalized error raised by any AI provider adapter."""

    def __init__(
        self,
        *,
        provider: str,
        message: str,
        error_code: str = "upstream_error",
        status_code: int = 502,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.error_code = error_code
        self.status_code = status_code


class ProviderAuthError(ProviderError):
    """Raised when an upstream provider rejects credentials (401/403)."""

    def __init__(self, provider: str, message: str = "Provider authentication failed") -> None:
        super().__init__(
            provider=provider,
            message=message,
            error_code="auth_error",
            status_code=401,
        )


class ProviderRateLimitError(ProviderError):
    """Raised when an upstream provider returns 429 Too Many Requests."""

    def __init__(self, provider: str, message: str = "Provider rate limit exceeded") -> None:
        super().__init__(
            provider=provider,
            message=message,
            error_code="rate_limited",
            status_code=429,
        )


class ProviderInvalidRequestError(ProviderError):
    """Raised when an upstream provider rejects the request payload (400/404/422)."""

    def __init__(self, provider: str, message: str = "Invalid request to provider") -> None:
        super().__init__(
            provider=provider,
            message=message,
            error_code="invalid_request",
            status_code=400,
        )


class ProviderTimeoutError(ProviderError):
    """Raised when an upstream provider request times out."""

    def __init__(self, provider: str, message: str = "Provider request timed out") -> None:
        super().__init__(
            provider=provider,
            message=message,
            error_code="timeout",
            status_code=504,
        )


class ProviderBadResponseError(ProviderError):
    """Raised when an upstream provider returns malformed or unexpected JSON."""

    def __init__(
        self,
        provider: str,
        message: str = "Malformed response from provider",
    ) -> None:
        super().__init__(
            provider=provider,
            message=message,
            error_code="malformed_response",
            status_code=502,
        )


def is_definite_provider_rejection(exc: ProviderError) -> bool:
    """Return True only when the upstream provider explicitly rejected the request (4xx/429).

    Timeouts, 5xx responses, transport interruptions, and malformed 200 JSON responses are
    treated conservatively as ambiguous/uncertain because the provider may have billed them.
    """
    return isinstance(
        exc,
        (ProviderAuthError, ProviderInvalidRequestError, ProviderRateLimitError),
    )

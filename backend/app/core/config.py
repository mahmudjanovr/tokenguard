"""Application settings loaded from environment variables."""

import base64
import binascii
import ipaddress
import json
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized application settings for TokenGuard."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "TokenGuard"
    APP_ENV: Literal["development", "testing", "staging", "production"] = "development"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"
    BACKEND_CORS_ORIGINS: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    TRUSTED_PROXIES: Annotated[list[str], NoDecode] = []

    # Security
    SECRET_KEY: str = "change-me-in-production-use-a-long-random-secret"
    CREDENTIALS_ENCRYPTION_KEY: str = ""
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    AUTH_LOGIN_RATE_LIMIT_PER_MINUTE: int = 10
    AUTH_REGISTER_RATE_LIMIT_PER_MINUTE: int = 5
    AUTH_RATE_LIMIT_WINDOW_SECONDS: int = 60

    # PostgreSQL (production default; SQLite allowed only in development/testing)
    DATABASE_URL: str = "postgresql+asyncpg://tokenguard:tokenguard_dev_password@localhost:5432/tokenguard"
    DB_POOL_MODE: Literal["auto", "queue", "null"] = "auto"
    DB_USE_PGBOUNCER: bool = False
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    DB_POOL_RECYCLE_SECONDS: int = 300
    DB_POOL_TIMEOUT_SECONDS: int = 30

    # Cache / Rate-limit backend (Redis default; memory only in dev/test)
    CACHE_BACKEND: Literal["redis", "memory"] = "redis"
    REDIS_URL: str = "redis://:tokenguard_redis_password@localhost:6379/0"

    # Gateway idempotency & budget reservations
    GATEWAY_IDEMPOTENCY_TTL_SECONDS: int = 86400
    GATEWAY_IDEMPOTENCY_LEASE_SECONDS: int = 120
    BUDGET_RESERVATION_LEASE_SECONDS: int = 180
    BUDGET_DEFAULT_ESTIMATED_OUTPUT_TOKENS: int = 64

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        """Parse comma-separated or JSON-array CORS origins from environment variables."""
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("BACKEND_CORS_ORIGINS JSON must be a list of strings")
                origins = [str(origin).strip() for origin in parsed if str(origin).strip()]
            else:
                origins = [origin.strip() for origin in stripped.split(",") if origin.strip()]
        else:
            origins = [str(origin).strip() for origin in value if str(origin).strip()]

        if "*" in origins:
            raise ValueError("Wildcard '*' is not allowed in BACKEND_CORS_ORIGINS with credentials")
        return origins

    @field_validator("TRUSTED_PROXIES", mode="before")
    @classmethod
    def parse_trusted_proxies(cls, value: str | list[str]) -> list[str]:
        """Parse and validate trusted proxy IPs/CIDRs (empty by default)."""
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("TRUSTED_PROXIES JSON must be a list of strings")
                entries = [str(item).strip() for item in parsed if str(item).strip()]
            else:
                entries = [item.strip() for item in stripped.split(",") if item.strip()]
        else:
            entries = [str(item).strip() for item in value if str(item).strip()]

        validated: list[str] = []
        for entry in entries:
            try:
                net = ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError(f"Invalid TRUSTED_PROXIES entry: {entry}") from exc
            validated.append(str(net))
        return validated

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        """Enforce safe security and infrastructure defaults outside dev/test."""
        if self.APP_ENV not in ("development", "testing"):
            if self.DATABASE_URL.startswith("sqlite"):
                raise ValueError("SQLite DATABASE_URL is only allowed in development or testing")
            if self.CACHE_BACKEND != "redis":
                raise ValueError("CACHE_BACKEND='memory' is only allowed in development or testing")

        if self.APP_ENV == "production":
            if self.DEBUG:
                raise ValueError("DEBUG must be False in production")
            if (
                not self.SECRET_KEY
                or self.SECRET_KEY.startswith("change-me")
                or len(self.SECRET_KEY) < 32
            ):
                raise ValueError("A strong SECRET_KEY (>=32 chars) is required in production")
            if (
                not self.CREDENTIALS_ENCRYPTION_KEY
                or self.CREDENTIALS_ENCRYPTION_KEY.startswith("change-me")
            ):
                raise ValueError("A valid CREDENTIALS_ENCRYPTION_KEY is required in production")
            try:
                decoded_key = base64.urlsafe_b64decode(
                    self.CREDENTIALS_ENCRYPTION_KEY.encode("ascii")
                )
            except (ValueError, binascii.Error) as exc:
                raise ValueError(
                    "CREDENTIALS_ENCRYPTION_KEY must be valid base64url in production"
                ) from exc
            if len(decoded_key) != 32:
                raise ValueError(
                    "CREDENTIALS_ENCRYPTION_KEY must decode to 32 bytes (256-bit AES key)"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


settings = get_settings()

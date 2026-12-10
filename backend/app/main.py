"""FastAPI application entrypoint for TokenGuard."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.database import engine
from app.core.middleware import SecurityHeadersMiddleware
from app.core.redis import close_cache_client


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage startup and shutdown resources."""
    yield
    await close_cache_client()
    await engine.dispose()


is_prod = settings.APP_ENV == "production"

app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    openapi_url=None if is_prod else f"{settings.API_V1_PREFIX}/openapi.json",
    docs_url=None if is_prod else f"{settings.API_V1_PREFIX}/docs",
    redoc_url=None if is_prod else f"{settings.API_V1_PREFIX}/redoc",
    lifespan=lifespan,
)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Request-ID",
        "X-API-Key",
        "Idempotency-Key",
    ],
)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)

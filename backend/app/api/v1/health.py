"""Health check endpoint for TokenGuard API."""

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health", summary="Service health check")
async def health_check() -> dict[str, str]:
    """Return basic liveness status for the API service."""
    return {"status": "ok"}

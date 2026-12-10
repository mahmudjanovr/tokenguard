"""Authentication REST API endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.redis import CacheBackend
from app.core.security import create_access_token
from app.db.models import User
from app.modules.auth.dependencies import SESSION_COOKIE_NAME, get_current_user
from app.modules.auth.rate_limit import (
    AuthRateLimitExceededError,
    AuthRateLimitUnavailableError,
    enforce_auth_rate_limit,
    get_auth_cache,
)
from app.modules.auth.schemas import (
    TokenResponse,
    UserLoginRequest,
    UserRegisterRequest,
    UserResponse,
)
from app.modules.auth.service import (
    DuplicateEmailError,
    InvalidCredentialsError,
    authenticate_user,
    register_user,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    return request.client.host if request.client is not None else None


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user account",
)
async def register(
    payload: UserRegisterRequest,
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    cache: Annotated[CacheBackend, Depends(get_auth_cache)],
) -> User:
    """Register a user and return public profile without password hash."""
    client_ip = _client_ip(request)
    try:
        rl_headers = await enforce_auth_rate_limit(
            cache,
            action="register",
            ip_address=client_ip,
        )
    except AuthRateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={
                "Retry-After": str(exc.retry_after_seconds),
                "X-RateLimit-Limit": str(exc.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(exc.retry_after_seconds),
            },
        ) from exc
    except AuthRateLimitUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    for header_name, header_val in rl_headers.items():
        response.headers[header_name] = header_val

    try:
        return await register_user(db, payload, ip_address=client_ip)
    except DuplicateEmailError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        ) from exc


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Authenticate and issue a Bearer access token and HttpOnly session cookie",
)
async def login(
    payload: UserLoginRequest,
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    cache: Annotated[CacheBackend, Depends(get_auth_cache)],
) -> TokenResponse:
    """Verify credentials, set an HttpOnly session cookie, and return a signed JWT."""
    client_ip = _client_ip(request)
    try:
        rl_headers = await enforce_auth_rate_limit(
            cache,
            action="login",
            ip_address=client_ip,
        )
    except AuthRateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={
                "Retry-After": str(exc.retry_after_seconds),
                "X-RateLimit-Limit": str(exc.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(exc.retry_after_seconds),
            },
        ) from exc
    except AuthRateLimitUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    for header_name, header_val in rl_headers.items():
        response.headers[header_name] = header_val

    try:
        user = await authenticate_user(
            db,
            email=payload.email,
            password=payload.password,
            ip_address=client_ip,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    token = create_access_token(subject=str(user.id))
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        secure=settings.APP_ENV == "production",
        samesite="lax",
        path="/",
    )
    return TokenResponse(access_token=token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Clear the HttpOnly session cookie",
)
async def logout() -> Response:
    """Log out the current browser session by clearing the HttpOnly session cookie."""
    resp = Response(status_code=status.HTTP_204_NO_CONTENT)
    resp.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=settings.APP_ENV == "production",
        samesite="lax",
    )
    return resp


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get the currently authenticated user profile",
)
async def read_current_user(current_user: Annotated[User, Depends(get_current_user)]) -> User:
    """Return the authenticated user's public profile."""
    return current_user

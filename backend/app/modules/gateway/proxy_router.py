"""Central AI Gateway inference proxy REST API endpoints."""

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.network import resolve_client_ip
from app.core.redis import CacheBackend
from app.modules.budgets.service import BudgetExceededError, UnsupportedBudgetCurrencyError
from app.modules.gateway.dependencies import (
    GatewayAuthContext,
    get_gateway_cache,
    get_gateway_key_context,
    get_provider_http_client,
)
from app.modules.gateway.idempotency import (
    IdempotencyConflictError,
    IdempotencyReplayError,
    InvalidIdempotencyKeyError,
)
from app.modules.gateway.proxy import (
    GatewaySettlementConflictError,
    NoActiveProviderCredentialError,
    execute_gateway_chat,
)
from app.modules.gateway.schemas import GatewayChatRequest, GatewayChatResponse
from app.modules.providers.exceptions import ProviderError
from app.modules.providers.service import EncryptionConfigError
from app.modules.rate_limits.service import RateLimitExceededError

router = APIRouter(prefix="/gateway", tags=["gateway"])


def _client_ip(request: Request) -> str | None:
    return resolve_client_ip(request)


@router.post(
    "/chat/completions",
    response_model=GatewayChatResponse,
    summary="Invoke an AI provider chat completion through the Central AI Gateway",
)
async def gateway_chat_completions(
    payload: GatewayChatRequest,
    request: Request,
    response: Response,
    auth_ctx: Annotated[GatewayAuthContext, Depends(get_gateway_key_context)],
    db: Annotated[AsyncSession, Depends(get_db)],
    cache: Annotated[CacheBackend, Depends(get_gateway_cache)],
    http_client: Annotated[httpx.AsyncClient | None, Depends(get_provider_http_client)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> GatewayChatResponse:
    """Authenticate with a virtual gateway key, enforce policies, forward, and log usage."""
    try:
        result, extra_headers = await execute_gateway_chat(
            db,
            cache,
            auth_ctx=auth_ctx,
            payload=payload,
            idempotency_key=idempotency_key,
            ip_address=_client_ip(request),
            http_client=http_client,
        )
    except InvalidIdempotencyKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=exc.detail,
            headers={"X-Idempotency-Status": exc.idempotency_status},
        ) from exc
    except GatewaySettlementConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
            headers={"X-Idempotency-Status": "reconciled"},
        ) from exc
    except IdempotencyReplayError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.detail,
            headers={
                "Idempotency-Replayed": "true",
                "X-Idempotency-Status": exc.idempotency_status,
            },
        ) from exc
    except RateLimitExceededError as exc:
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
    except BudgetExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=str(exc),
            headers={"X-TokenGuard-Budget-Exceeded": exc.budget_name},
        ) from exc
    except UnsupportedBudgetCurrencyError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except NoActiveProviderCredentialError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except EncryptionConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server encryption configuration is unavailable",
        ) from exc
    except ProviderError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
        ) from exc

    for header_name, header_val in extra_headers.items():
        response.headers[header_name] = header_val
    return result

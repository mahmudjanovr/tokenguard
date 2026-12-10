"""Rate-limit rule CRUD REST API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.network import resolve_client_ip
from app.db.models import RateLimitRule, User
from app.modules.auth.dependencies import get_current_user
from app.modules.rate_limits.schemas import (
    RateLimitRuleCreateRequest,
    RateLimitRuleResponse,
    RateLimitRuleUpdateRequest,
)
from app.modules.rate_limits.service import (
    RateLimitOwnershipError,
    RateLimitRuleNotFoundError,
    RateLimitValidationError,
    create_rate_limit_rule,
    delete_rate_limit_rule,
    get_rate_limit_rule,
    list_rate_limit_rules,
    update_rate_limit_rule,
)

router = APIRouter(prefix="/rate-limits", tags=["rate-limits"])


def _client_ip(request: Request) -> str | None:
    return resolve_client_ip(request)


@router.post(
    "",
    response_model=RateLimitRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an RPM/TPM rate-limit rule",
)
async def create_rule(
    payload: RateLimitRuleCreateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> RateLimitRule:
    try:
        return await create_rate_limit_rule(
            db,
            user_id=current_user.id,
            payload=payload,
            ip_address=_client_ip(request),
        )
    except RateLimitOwnershipError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "",
    response_model=list[RateLimitRuleResponse],
    summary="List rate-limit rules for the current user",
)
async def list_rules(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[RateLimitRule]:
    return await list_rate_limit_rules(db, user_id=current_user.id)


@router.get(
    "/{rule_id}",
    response_model=RateLimitRuleResponse,
    summary="Get a rate-limit rule by ID",
)
async def get_rule(
    rule_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> RateLimitRule:
    try:
        return await get_rate_limit_rule(db, user_id=current_user.id, rule_id=rule_id)
    except RateLimitRuleNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch(
    "/{rule_id}",
    response_model=RateLimitRuleResponse,
    summary="Update a rate-limit rule",
)
async def update_rule(
    rule_id: uuid.UUID,
    payload: RateLimitRuleUpdateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> RateLimitRule:
    try:
        return await update_rate_limit_rule(
            db,
            user_id=current_user.id,
            rule_id=rule_id,
            payload=payload,
            ip_address=_client_ip(request),
        )
    except RateLimitRuleNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RateLimitValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


@router.delete(
    "/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a rate-limit rule",
)
async def delete_rule(
    rule_id: uuid.UUID,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    try:
        await delete_rate_limit_rule(
            db,
            user_id=current_user.id,
            rule_id=rule_id,
            ip_address=_client_ip(request),
        )
    except RateLimitRuleNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)

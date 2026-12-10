"""Budget CRUD and live spend status REST API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.network import resolve_client_ip
from app.db.models import User
from app.modules.auth.dependencies import get_current_user
from app.modules.budgets.schemas import (
    BudgetCreateRequest,
    BudgetResponse,
    BudgetUpdateRequest,
)
from app.modules.budgets.service import (
    BudgetNotFoundError,
    BudgetOwnershipError,
    create_budget,
    delete_budget,
    get_budget,
    list_budgets,
    update_budget,
)

router = APIRouter(prefix="/budgets", tags=["budgets"])


def _client_ip(request: Request) -> str | None:
    return resolve_client_ip(request)


@router.post(
    "",
    response_model=BudgetResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a spending budget",
)
async def create_budget_endpoint(
    payload: BudgetCreateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> BudgetResponse:
    try:
        return await create_budget(
            db,
            user_id=current_user.id,
            payload=payload,
            ip_address=_client_ip(request),
        )
    except BudgetOwnershipError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "",
    response_model=list[BudgetResponse],
    summary="List spending budgets with live UTC period spend",
)
async def list_budgets_endpoint(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[BudgetResponse]:
    return await list_budgets(db, user_id=current_user.id)


@router.get(
    "/{budget_id}",
    response_model=BudgetResponse,
    summary="Get a spending budget with live UTC period spend",
)
async def get_budget_endpoint(
    budget_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> BudgetResponse:
    try:
        return await get_budget(db, user_id=current_user.id, budget_id=budget_id)
    except BudgetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch(
    "/{budget_id}",
    response_model=BudgetResponse,
    summary="Update a spending budget",
)
async def update_budget_endpoint(
    budget_id: uuid.UUID,
    payload: BudgetUpdateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> BudgetResponse:
    try:
        return await update_budget(
            db,
            user_id=current_user.id,
            budget_id=budget_id,
            payload=payload,
            ip_address=_client_ip(request),
        )
    except BudgetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete(
    "/{budget_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a spending budget",
)
async def delete_budget_endpoint(
    budget_id: uuid.UUID,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    try:
        await delete_budget(
            db,
            user_id=current_user.id,
            budget_id=budget_id,
            ip_address=_client_ip(request),
        )
    except BudgetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)

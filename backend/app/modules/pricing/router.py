"""Model pricing REST API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.db.models import ModelPricing, User
from app.modules.auth.dependencies import get_current_user, require_admin_user
from app.modules.pricing.schemas import (
    ModelPricingCreateRequest,
    ModelPricingResponse,
    ModelPricingUpdateRequest,
)
from app.modules.pricing.service import (
    DuplicatePricingError,
    InvalidPricingIntervalError,
    OverlappingPricingError,
    PricingNotFoundError,
    create_pricing,
    get_applicable_pricing,
    list_pricing,
    update_pricing,
)

router = APIRouter(prefix="/pricing", tags=["pricing"])


@router.get(
    "",
    response_model=list[ModelPricingResponse],
    summary="List model pricing records",
)
async def list_model_pricing(
    _current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[str | None, Query()] = None,
    model_name: Annotated[str | None, Query()] = None,
    active_only: Annotated[bool, Query()] = True,
) -> list[ModelPricing]:
    return await list_pricing(
        db,
        provider=provider,
        model_name=model_name,
        active_only=active_only,
    )


@router.get(
    "/{provider}/{model_id:path}",
    response_model=ModelPricingResponse,
    summary="Get active pricing for a specific provider and model",
)
async def get_model_pricing(
    provider: str,
    model_id: str,
    _current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ModelPricing:
    pricing = await get_applicable_pricing(db, provider=provider, model_name=model_id)
    if pricing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pricing not found for provider and model",
        )
    return pricing


@router.post(
    "",
    response_model=ModelPricingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a global model pricing record (admin only)",
)
async def create_model_pricing(
    payload: ModelPricingCreateRequest,
    admin_user: Annotated[User, Depends(require_admin_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ModelPricing:
    try:
        return await create_pricing(db, payload=payload, actor_user_id=admin_user.id)
    except InvalidPricingIntervalError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except (DuplicatePricingError, OverlappingPricingError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.put(
    "/{pricing_id}",
    response_model=ModelPricingResponse,
    summary="Version rates or update metadata for a global model pricing record (admin only)",
)
async def update_model_pricing(
    pricing_id: uuid.UUID,
    payload: ModelPricingUpdateRequest,
    admin_user: Annotated[User, Depends(require_admin_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ModelPricing:
    try:
        return await update_pricing(
            db,
            pricing_id=pricing_id,
            payload=payload,
            actor_user_id=admin_user.id,
        )
    except PricingNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidPricingIntervalError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except (DuplicatePricingError, OverlappingPricingError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

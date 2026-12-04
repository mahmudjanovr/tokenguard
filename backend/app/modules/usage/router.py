"""User-scoped usage analytics REST API endpoints."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.db.models import User
from app.modules.auth.dependencies import get_current_user
from app.modules.usage.schemas import (
    PaginatedUsageResponse,
    UsageByModelItem,
    UsageByProviderItem,
    UsageLogResponse,
    UsageSummaryResponse,
    UsageTimelinePoint,
)
from app.modules.usage.service import (
    get_usage_by_model,
    get_usage_by_provider,
    get_usage_summary,
    get_usage_timeline,
    list_usage_logs,
)

router = APIRouter(prefix="/usage", tags=["usage"])


@router.get(
    "",
    response_model=PaginatedUsageResponse,
    summary="List paginated usage logs for the current user",
)
async def list_usage(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
    provider: Annotated[str | None, Query()] = None,
    model_name: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedUsageResponse:
    items, total = await list_usage_logs(
        db,
        user_id=current_user.id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
        model_name=model_name,
        limit=limit,
        offset=offset,
    )
    return PaginatedUsageResponse(
        items=[UsageLogResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/summary",
    response_model=UsageSummaryResponse,
    summary="Get aggregated usage and cost summary",
)
async def usage_summary(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
    provider: Annotated[str | None, Query()] = None,
    model_name: Annotated[str | None, Query()] = None,
) -> UsageSummaryResponse:
    return await get_usage_summary(
        db,
        user_id=current_user.id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
        model_name=model_name,
    )


@router.get(
    "/by-provider",
    response_model=list[UsageByProviderItem],
    summary="Get usage and cost aggregated by provider",
)
async def usage_by_provider(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
) -> list[UsageByProviderItem]:
    return await get_usage_by_provider(
        db,
        user_id=current_user.id,
        start_date=start_date,
        end_date=end_date,
    )


@router.get(
    "/by-model",
    response_model=list[UsageByModelItem],
    summary="Get usage and cost aggregated by provider and model",
)
async def usage_by_model(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
    provider: Annotated[str | None, Query()] = None,
) -> list[UsageByModelItem]:
    return await get_usage_by_model(
        db,
        user_id=current_user.id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
    )


@router.get(
    "/timeline",
    response_model=list[UsageTimelinePoint],
    summary="Get daily UTC usage and cost timeline",
)
async def usage_timeline(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
    provider: Annotated[str | None, Query()] = None,
    model_name: Annotated[str | None, Query()] = None,
) -> list[UsageTimelinePoint]:
    return await get_usage_timeline(
        db,
        user_id=current_user.id,
        start_date=start_date,
        end_date=end_date,
        provider=provider,
        model_name=model_name,
    )

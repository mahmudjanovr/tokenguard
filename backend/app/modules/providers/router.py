"""Provider credential CRUD and model catalog REST API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.network import resolve_client_ip
from app.db.models import ProviderCredential, ProviderModel, User
from app.modules.auth.dependencies import get_current_user
from app.modules.providers.exceptions import ProviderError
from app.modules.providers.schemas import (
    ProviderCredentialCreateRequest,
    ProviderCredentialResponse,
    ProviderCredentialUpdateRequest,
    ProviderCredentialValidateResponse,
    ProviderModelResponse,
)
from app.modules.providers.service import (
    DuplicateProviderCredentialError,
    EncryptionConfigError,
    InactiveProviderCredentialError,
    ProviderCredentialNotFoundError,
    create_provider_credential,
    delete_provider_credential,
    get_provider_credential,
    list_catalog_models,
    list_provider_credentials,
    sync_provider_models,
    update_provider_credential,
    validate_stored_credential,
)

router = APIRouter(prefix="/providers", tags=["providers"])


def _client_ip(request: Request) -> str | None:
    return resolve_client_ip(request)


@router.post(
    "/credentials",
    response_model=ProviderCredentialResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Store an encrypted upstream provider credential",
)
async def create_credential(
    payload: ProviderCredentialCreateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProviderCredential:
    try:
        return await create_provider_credential(
            db,
            user_id=current_user.id,
            payload=payload,
            ip_address=_client_ip(request),
        )
    except EncryptionConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server encryption configuration is unavailable",
        ) from exc
    except DuplicateProviderCredentialError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/credentials",
    response_model=list[ProviderCredentialResponse],
    summary="List provider credentials for the current user",
)
async def list_credentials(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[ProviderCredential]:
    return await list_provider_credentials(db, user_id=current_user.id)


@router.get(
    "/credentials/{credential_id}",
    response_model=ProviderCredentialResponse,
    summary="Get a provider credential by ID",
)
async def get_credential(
    credential_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProviderCredential:
    try:
        return await get_provider_credential(
            db,
            user_id=current_user.id,
            credential_id=credential_id,
        )
    except ProviderCredentialNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch(
    "/credentials/{credential_id}",
    response_model=ProviderCredentialResponse,
    summary="Rotate API key or update provider credential metadata",
)
async def update_credential(
    credential_id: uuid.UUID,
    payload: ProviderCredentialUpdateRequest,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProviderCredential:
    try:
        return await update_provider_credential(
            db,
            user_id=current_user.id,
            credential_id=credential_id,
            payload=payload,
            ip_address=_client_ip(request),
        )
    except EncryptionConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server encryption configuration is unavailable",
        ) from exc
    except ProviderCredentialNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DuplicateProviderCredentialError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.delete(
    "/credentials/{credential_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a provider credential",
)
async def delete_credential(
    credential_id: uuid.UUID,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    try:
        await delete_provider_credential(
            db,
            user_id=current_user.id,
            credential_id=credential_id,
            ip_address=_client_ip(request),
        )
    except ProviderCredentialNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/credentials/{credential_id}/validate",
    response_model=ProviderCredentialValidateResponse,
    summary="Validate a stored provider credential against its upstream API",
)
async def validate_credential(
    credential_id: uuid.UUID,
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ProviderCredentialValidateResponse:
    try:
        cred, valid = await validate_stored_credential(
            db,
            user_id=current_user.id,
            credential_id=credential_id,
            ip_address=_client_ip(request),
        )
    except EncryptionConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server encryption configuration is unavailable",
        ) from exc
    except InactiveProviderCredentialError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ProviderCredentialNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return ProviderCredentialValidateResponse(
        credential_id=cred.id,
        provider=cred.provider,
        valid=valid,
    )


@router.post(
    "/credentials/{credential_id}/sync-models",
    response_model=list[ProviderModelResponse],
    summary="Sync provider models into the model catalog using a stored credential",
)
async def sync_models(
    credential_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[ProviderModel]:
    try:
        return await sync_provider_models(
            db,
            user_id=current_user.id,
            credential_id=credential_id,
        )
    except EncryptionConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server encryption configuration is unavailable",
        ) from exc
    except InactiveProviderCredentialError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ProviderCredentialNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get(
    "/models",
    response_model=list[ProviderModelResponse],
    summary="List stored provider models in the catalog",
)
async def list_models(
    _current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: Annotated[str | None, Query()] = None,
) -> list[ProviderModel]:
    return await list_catalog_models(db, provider=provider)

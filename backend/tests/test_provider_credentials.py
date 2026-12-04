"""Tests for provider credential CRUD, encryption, ownership isolation, and model sync."""

import base64
import os
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.security import decrypt_secret
from app.db.models import AuditLog, ProviderCredential, ProviderModel
from app.main import app
from app.modules.providers import service as provider_service
from app.modules.providers.adapters.openai import OpenAIAdapter
from app.modules.providers.base import ProviderModelInfo
from app.modules.providers.exceptions import ProviderError
from app.modules.providers.service import sync_provider_models, validate_stored_credential


async def _setup_api(
    tmp_path: Path,
) -> tuple[TestClient, async_sessionmaker[AsyncSession], AsyncEngine]:
    db_path = tmp_path / "providers_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app), session_factory, engine


def _register_and_login(client: TestClient, email: str) -> dict[str, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "VerySecurePassword123!"},
    )
    assert reg.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "VerySecurePassword123!"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_provider_credential_crud_encryption_and_isolation(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Verify AES-256-GCM encryption, rotation, deletion, ownership isolation, and model sync."""
    test_aes_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", test_aes_key)  # type: ignore[attr-defined]

    client, session_factory, engine = await _setup_api(tmp_path)
    try:
        with client:
            headers_a = _register_and_login(client, "owner@tokenguard.io")
            headers_b = _register_and_login(client, "other@tokenguard.io")

            # 1. Create credential (never returns raw or encrypted key)
            created = client.post(
                "/api/v1/providers/credentials",
                headers=headers_a,
                json={
                    "provider": "openai",
                    "label": "Personal OpenAI",
                    "api_key": "sk-secret-initial-1234",
                },
            )
            assert created.status_code == 201
            body = created.json()
            cred_id = body["id"]
            assert body["key_hint"] == "...1234"
            assert "api_key" not in body
            assert "encrypted_api_key" not in body
            assert "sk-secret-initial-1234" not in str(body)

            # Duplicate (user, provider, label) rejected
            dup = client.post(
                "/api/v1/providers/credentials",
                headers=headers_a,
                json={
                    "provider": "openai",
                    "label": "Personal OpenAI",
                    "api_key": "sk-other-key-9999",
                },
            )
            assert dup.status_code == 409

            # 2. DB stores AES-256-GCM encrypted key, not plaintext
            async with session_factory() as db:
                stored = await db.scalar(
                    select(ProviderCredential).where(
                        ProviderCredential.id == uuid.UUID(cred_id)
                    )
                )
                assert stored is not None
                assert stored.encrypted_api_key != "sk-secret-initial-1234"
                assert decrypt_secret(stored.encrypted_api_key) == "sk-secret-initial-1234"

            # 3. Ownership isolation for User B
            assert client.get("/api/v1/providers/credentials", headers=headers_b).json() == []
            assert (
                client.get(
                    f"/api/v1/providers/credentials/{cred_id}",
                    headers=headers_b,
                ).status_code
                == 404
            )
            assert (
                client.patch(
                    f"/api/v1/providers/credentials/{cred_id}",
                    headers=headers_b,
                    json={"label": "Hijacked"},
                ).status_code
                == 404
            )
            assert (
                client.delete(
                    f"/api/v1/providers/credentials/{cred_id}",
                    headers=headers_b,
                ).status_code
                == 404
            )

            # 4. Rotate API key
            rotated = client.patch(
                f"/api/v1/providers/credentials/{cred_id}",
                headers=headers_a,
                json={"api_key": "sk-secret-rotated-5678"},
            )
            assert rotated.status_code == 200
            assert rotated.json()["key_hint"] == "...5678"
            assert "sk-secret-rotated-5678" not in str(rotated.json())

            async with session_factory() as db:
                stored = await db.scalar(
                    select(ProviderCredential).where(
                        ProviderCredential.id == uuid.UUID(cred_id)
                    )
                )
                assert stored is not None
                assert decrypt_secret(stored.encrypted_api_key) == "sk-secret-rotated-5678"

                # 5. Validate and sync models via mocked HTTP transport
                def mock_handler(request: httpx.Request) -> httpx.Response:
                    assert request.headers["authorization"] == "Bearer sk-secret-rotated-5678"
                    return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}]})

                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(mock_handler)
                ) as mock_http:
                    _, valid = await validate_stored_credential(
                        db,
                        user_id=stored.user_id,
                        credential_id=stored.id,
                        client=mock_http,
                    )
                    assert valid is True
                    synced = await sync_provider_models(
                        db,
                        user_id=stored.user_id,
                        credential_id=stored.id,
                        client=mock_http,
                    )
                    assert [m.model_id for m in synced] == ["gpt-4o-mini"]

            # 6. Catalog endpoint returns synced models without pricing
            catalog = client.get("/api/v1/providers/models?provider=openai", headers=headers_a)
            assert catalog.status_code == 200
            assert catalog.json()[0]["model_id"] == "gpt-4o-mini"

            # 7. Delete credential and verify audit logs contain no raw secrets
            deleted = client.delete(f"/api/v1/providers/credentials/{cred_id}", headers=headers_a)
            assert deleted.status_code == 204
            assert (
                client.get(
                    f"/api/v1/providers/credentials/{cred_id}",
                    headers=headers_a,
                ).status_code
                == 404
            )

            async with session_factory() as db:
                logs = list((await db.scalars(select(AuditLog))).all())
                serialized = str([log.metadata_json for log in logs])
                assert "sk-secret-initial-1234" not in serialized
                assert "sk-secret-rotated-5678" not in serialized
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_missing_encryption_key_returns_503(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Create and update return sanitized 503 when CREDENTIALS_ENCRYPTION_KEY is missing."""
    valid_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    client, _, engine = await _setup_api(tmp_path)
    try:
        with client:
            headers = _register_and_login(client, "enc@tokenguard.io")

            monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", "")  # type: ignore[attr-defined]
            res_create = client.post(
                "/api/v1/providers/credentials",
                headers=headers,
                json={"provider": "openai", "label": "k1", "api_key": "sk-123456"},
            )
            assert res_create.status_code == 503
            assert "CREDENTIALS_ENCRYPTION_KEY" not in res_create.text

            # Create with valid key, then clear key and test update
            monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", valid_key)  # type: ignore[attr-defined]
            created = client.post(
                "/api/v1/providers/credentials",
                headers=headers,
                json={"provider": "openai", "label": "k1", "api_key": "sk-123456"},
            )
            assert created.status_code == 201
            cred_id = created.json()["id"]

            monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", "")  # type: ignore[attr-defined]
            res_update = client.patch(
                f"/api/v1/providers/credentials/{cred_id}",
                headers=headers,
                json={"api_key": "sk-new-999999"},
            )
            assert res_update.status_code == 503
            assert "CREDENTIALS_ENCRYPTION_KEY" not in res_update.text
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_router_validation_inactive_invalid_and_cross_user(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Router /validate and /sync-models enforce active state, ownership, and distinct 200/400."""
    test_aes_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", test_aes_key)  # type: ignore[attr-defined]

    client, _, engine = await _setup_api(tmp_path)
    try:
        with client:
            headers_a = _register_and_login(client, "val-a@tokenguard.io")
            headers_b = _register_and_login(client, "val-b@tokenguard.io")

            created = client.post(
                "/api/v1/providers/credentials",
                headers=headers_a,
                json={"provider": "openai", "label": "main", "api_key": "sk-bad-provider-key"},
            )
            assert created.status_code == 201
            cred_id = created.json()["id"]

            # Cross-user 404 on /validate and /sync-models
            assert (
                client.post(
                    f"/api/v1/providers/credentials/{cred_id}/validate",
                    headers=headers_b,
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/api/v1/providers/credentials/{cred_id}/sync-models",
                    headers=headers_b,
                ).status_code
                == 404
            )

            # Upstream 401 returns 200 {valid: false}, distinct from TokenGuard JWT 401
            def mock_401(_r: httpx.Request) -> httpx.Response:
                return httpx.Response(401, json={"error": {"message": "invalid key"}})

            monkeypatch.setattr(  # type: ignore[attr-defined]
                provider_service,
                "get_provider_adapter",
                lambda _p, client=None: OpenAIAdapter(
                    client=httpx.AsyncClient(transport=httpx.MockTransport(mock_401))
                ),
            )
            val_res = client.post(
                f"/api/v1/providers/credentials/{cred_id}/validate",
                headers=headers_a,
            )
            assert val_res.status_code == 200
            assert val_res.json()["valid"] is False

            # Deactivate credential -> /validate and /sync-models return 400
            patch_res = client.patch(
                f"/api/v1/providers/credentials/{cred_id}",
                headers=headers_a,
                json={"is_active": False},
            )
            assert patch_res.status_code == 200
            assert (
                client.post(
                    f"/api/v1/providers/credentials/{cred_id}/validate",
                    headers=headers_a,
                ).status_code
                == 400
            )
            assert (
                client.post(
                    f"/api/v1/providers/credentials/{cred_id}/sync-models",
                    headers=headers_a,
                ).status_code
                == 400
            )
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_model_sync_dedup_updates_deactivation_and_failed_sync(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Model sync deduplicates IDs, updates metadata, deactivates removed, and skips on error."""
    test_aes_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setattr(settings, "CREDENTIALS_ENCRYPTION_KEY", test_aes_key)  # type: ignore[attr-defined]

    client, session_factory, engine = await _setup_api(tmp_path)
    try:
        with client:
            headers = _register_and_login(client, "sync@tokenguard.io")
            created = client.post(
                "/api/v1/providers/credentials",
                headers=headers,
                json={"provider": "openai", "label": "sync", "api_key": "sk-sync-1234"},
            )
            cred_id = uuid.UUID(created.json()["id"])

            async with session_factory() as db:
                cred = await db.scalar(
                    select(ProviderCredential).where(ProviderCredential.id == cred_id)
                )
                assert cred is not None

                # 1. Duplicate model IDs in a single provider response
                class FakeAdapter:
                    def __init__(self, models: list[ProviderModelInfo]) -> None:
                        self._models = models

                    async def list_models(self, _key: str) -> list[ProviderModelInfo]:
                        return self._models

                monkeypatch.setattr(  # type: ignore[attr-defined]
                    provider_service,
                    "get_provider_adapter",
                    lambda _p, client=None: FakeAdapter(
                        [
                            ProviderModelInfo(
                                provider="openai",
                                model_id="gpt-4o-mini",
                                display_name="Old Name",
                                context_window=16000,
                            ),
                            ProviderModelInfo(
                                provider="openai",
                                model_id="gpt-4o-mini",
                                display_name="New Name",
                                context_window=128000,
                            ),
                            ProviderModelInfo(
                                provider="openai",
                                model_id="gpt-4o",
                                display_name="GPT-4o",
                                context_window=128000,
                            ),
                        ]
                    ),
                )
                synced = await sync_provider_models(
                    db,
                    user_id=cred.user_id,
                    credential_id=cred.id,
                )
                assert {m.model_id for m in synced} == {"gpt-4o-mini", "gpt-4o"}
                mini = next(m for m in synced if m.model_id == "gpt-4o-mini")
                assert mini.display_name == "New Name"
                assert mini.context_window == 128000

                # 2. Failed sync does NOT deactivate existing models
                class FailingAdapter:
                    async def list_models(self, _key: str) -> list[ProviderModelInfo]:
                        raise ProviderError(provider="openai", message="boom")

                monkeypatch.setattr(  # type: ignore[attr-defined]
                    provider_service,
                    "get_provider_adapter",
                    lambda _p, client=None: FailingAdapter(),
                )
                try:
                    await sync_provider_models(db, user_id=cred.user_id, credential_id=cred.id)
                    raise AssertionError("Expected ProviderError")
                except ProviderError:
                    pass

                active_after_fail = list(
                    (
                        await db.scalars(
                            select(ProviderModel).where(ProviderModel.is_active.is_(True))
                        )
                    ).all()
                )
                assert {m.model_id for m in active_after_fail} == {"gpt-4o-mini", "gpt-4o"}

                # 3. Removed model is deactivated after successful authoritative sync
                monkeypatch.setattr(  # type: ignore[attr-defined]
                    provider_service,
                    "get_provider_adapter",
                    lambda _p, client=None: FakeAdapter(
                        [
                            ProviderModelInfo(
                                provider="openai",
                                model_id="gpt-4o",
                                display_name="GPT-4o Updated",
                                context_window=128000,
                            )
                        ]
                    ),
                )
                await sync_provider_models(db, user_id=cred.user_id, credential_id=cred.id)
                all_models = list((await db.scalars(select(ProviderModel))).all())
                by_id = {m.model_id: m for m in all_models}
                assert by_id["gpt-4o"].is_active is True
                assert by_id["gpt-4o"].display_name == "GPT-4o Updated"
                assert by_id["gpt-4o-mini"].is_active is False
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()

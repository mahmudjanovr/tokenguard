# Phase 2.1 — Independent Technical Audit

**Date:** 2026-12-04  
**Scope:** Read-only audit of Phase 2 source code, migrations, tests, and initial verification failure.  
**Verdict:** **PASS WITH CONDITIONS** *(All Medium and Low code conditions remediated in Phase 2.2; see `docs/phase-2.2-remediation-report.md`)*

---

## 1. Findings Summary

| Severity | Finding | Location | Remediation Status |
| --- | --- | --- | --- |
| **Medium** | Upstream error detail forwarding does not scrub key-like substrings if a provider echoes part of an API key in its error `message` | `backend/app/modules/providers/http.py:19-31` | **Resolved (Phase 2.2)** |
| **Medium** | `create_credential` / `update_credential` raise unhandled `ValueError` (HTTP `500`) if `CREDENTIALS_ENCRYPTION_KEY` is unconfigured in dev | `backend/app/modules/providers/router.py:45-64, 100-124` | **Resolved (Phase 2.2)** |
| **Medium** | `sync_provider_models` fails with `IntegrityError` on duplicate `model_id` entries, does not deactivate removed models, and lacks concurrency conflict handling | `backend/app/modules/providers/service.py:199-238` | **Resolved (Phase 2.2)** |
| **Low** | `GeminiAdapter.chat_completion` interpolates `request.model` directly into the URL path without encoding or path-separator validation | `backend/app/modules/providers/adapters/gemini.py:72` | **Resolved (Phase 2.2)** |
| **Low** | `GeminiAdapter` and `AnthropicAdapter` read only index `[0]` of `parts` / `content`, which can miss text in multi-block responses | `backend/app/modules/providers/adapters/gemini.py:86`, `anthropic.py:87` | **Resolved (Phase 2.2)** |
| **Low** | `AnthropicAdapter.chat_completion` sends `messages: []` if given only `system` messages (rejected by Anthropic with `400`) | `backend/app/modules/providers/adapters/anthropic.py:64-73` | **Resolved (Phase 2.2)** |
| **Low** | `POST /api/v1/providers/credentials/{id}/validate` propagates upstream `401` (`ProviderAuthError`) as HTTP `401`; also does not check `cred.is_active` | `backend/app/modules/providers/router.py:143-163`, `service.py:173-196` | **Resolved (Phase 2.2)** |
| **Informational** | PostgreSQL migration compatibility is verified by code inspection only; live PostgreSQL execution remains unverified until Docker/PostgreSQL is available | `backend/alembic/versions/6b4df59fab89_phase_2_provider_models.py` | **Pending Docker/PostgreSQL** |

*(No Critical or High findings were identified.)*

---

## 2. Detailed Audit by Area

### 2.1 Provider Adapter Correctness
- **OpenAI (`backend/app/modules/providers/adapters/openai.py`):** `POST /v1/chat/completions`, `GET /v1/models`, `Authorization: Bearer {api_key}`. Verified against mocked responses.
- **Google Gemini (`backend/app/modules/providers/adapters/gemini.py`):** `POST /v1beta/models/{model}:generateContent`, `GET /v1beta/models`, `x-goog-api-key` header (avoids API key in URL query string). See Low findings on `request.model` path interpolation and `parts[0]`.
- **Anthropic (`backend/app/modules/providers/adapters/anthropic.py`):** `POST /v1/messages`, `GET /v1/models`, `x-api-key` and `anthropic-version: 2023-06-01` headers. See Low findings on `content[0]` and system-only messages.
- **OpenRouter (`backend/app/modules/providers/adapters/openrouter.py`):** `POST /v1/chat/completions`, `GET /v1/models`, `Authorization: Bearer {api_key}`.
- **Timeouts & Error Normalization (`backend/app/modules/providers/http.py`):** Uses `httpx.Timeout(30.0, connect=10.0)` when creating a client; maps `httpx.TimeoutException` -> `ProviderTimeoutError` (`504`), `httpx.HTTPError` -> `ProviderError` (`502`), invalid/non-dict JSON -> `ProviderBadResponseError` (`502`).

### 2.2 Token Usage Correctness
- **Verified:**
  - OpenAI & OpenRouter (`openai.py:21-38`), Gemini (`gemini.py:21-37`), and Anthropic (`anthropic.py:21-41`) all use `_opt_int` (rejecting `bool` and non-`int`).
  - Missing usage returns `TokenUsage(source="missing")` with `None` fields—never fabricated as `0`.
  - Cached tokens (`prompt_tokens_details.cached_tokens`, `cachedContentTokenCount`, `cache_read_input_tokens`) are stored in `cached_tokens` without double-counting.
  - `TokenUsage.source` only emits `"provider_reported"` or `"missing"`.

### 2.3 Credential Security
- **Verified:**
  - `create_provider_credential` and `update_provider_credential` (`providers/service.py:39-145`) encrypt via `encrypt_secret` (AES-256-GCM, 12-byte `os.urandom(12)` nonce, 128-bit GCM tag verified on `decrypt_secret`).
  - `ProviderCredentialResponse` (`providers/schemas.py:27-37`) exposes only `id`, `provider`, `label`, `key_hint`, `is_active`, `created_at`, `updated_at`.
  - All credential queries filter by `ProviderCredential.user_id == user_id` (`providers/service.py:85-100`).
  - Audit logs record only `provider`, `label`, `key_hint`, `rotated`, and `valid`.

### 2.4 Model Catalog (`providers/service.py:199-238`)
- **Verified:** `ProviderModel` and `ProviderModelInfo` store `provider`, `model_id`, `display_name`, `context_window`, and `capabilities` with no invented pricing.
- **Reproduction (Duplicate `model_id` in `sync_provider_models`):**
  1. Mock `list_models` to return two `ProviderModelInfo` items with `model_id="gpt-4o-mini"`.
  2. Call `sync_provider_models` on an empty `provider_models` table.
  3. Both iterations see `existing is None`, add two `ProviderModel` instances, and `await db.commit()` fails with `IntegrityError` on `uq_provider_model_provider_model_id`.

### 2.5 Database Compatibility (PostgreSQL vs. SQLite)
- `backend/alembic/versions/6b4df59fab89_phase_2_provider_models.py` uses portable types (`sa.Uuid()`, `sa.String`, `sa.Integer`, `sa.JSON`, `sa.Boolean`, `sa.DateTime(timezone=True)`), explicit `UniqueConstraint`, and clean `downgrade()` dropping indexes before `op.drop_table('provider_models')`.
- **Condition:** Live PostgreSQL 16 migration execution is not yet verified because Docker/PostgreSQL is unavailable in the current environment.

---

## 3. Initial Verification Failure Investigation

- **Event:** The first Phase 2 verification command exited with code `1` before `pytest` executed.
- **Root Cause:** `ruff check --fix` flagged an un-autofixable `E501` line-length error (`103 > 100` chars) at `backend/app/modules/providers/adapters/registry.py:18` on the `adapters` dict type annotation.
- **Resolution:** Introduced a local type alias `adapter_type` in `registry.py:18-19`. Re-running `ruff`, `pytest` (22 passed), `mypy` (42 source files), Alembic `upgrade`/`downgrade`/`upgrade`, and `/api/v1/health` all exited `0`.

---

## 4. Missing Test Coverage

1. **Malformed usage fields:** Non-int/boolean values in `usage` / `usageMetadata` (verifying `source="missing"` and no `bool`-as-`int` coercion).
2. **Router-level tests for `/validate` and `/sync-models`:** Currently tested at the service layer (`validate_stored_credential`, `sync_provider_models`), not via `TestClient` HTTP endpoints (including cross-user `404` checks on those two routes).
3. **Duplicate model synchronization:** Updating existing `ProviderModel` metadata on re-sync and deduplicating repeated `model_id`s in a single sync response.
4. **Error/timeout coverage on Gemini, Anthropic, and OpenRouter:** Currently error/timeout tests target OpenAI only.

---

## 5. Recommended Fixes (Before Phase 3)

1. Deduplicate `(provider, model_id)` in `sync_provider_models` before DB upsert and handle stale/removed models (`is_active=False`).
2. Scrub key-like patterns (e.g., `sk-...`, `AIza...`) in `_extract_safe_error_detail` (`http.py`).
3. Catch unconfigured `CREDENTIALS_ENCRYPTION_KEY` in `providers/router.py` and return HTTP `503` instead of `500`.
4. Return `ProviderCredentialValidateResponse(valid=False)` (or `422`) when upstream returns `ProviderAuthError` on `/validate`, and reject inactive credentials.
5. Validate/URL-encode `request.model` in `GeminiAdapter`, join all text blocks in Gemini/Anthropic, and add the missing tests listed in Section 4.

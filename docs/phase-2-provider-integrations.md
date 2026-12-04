# Phase 2 — AI Provider Integrations

**Date:** 2026-12-04  
**Scope:** Modular provider abstraction, isolated adapters (OpenAI, Google Gemini, Anthropic, OpenRouter), AES-256-GCM credential CRUD/rotation/validation, and model catalog storage.

---

## 1. Architecture & Isolation

- **Protocol (`backend/app/modules/providers/base.py`):** `AIProvider` defines `chat_completion`, `list_models`, and `validate_credential`.
- **Standardized Schemas:** `ProviderChatRequest`, `ProviderChatResponse`, `ProviderModelInfo`, and `TokenUsage` (`source: "provider_reported" | "missing"`). Missing provider usage is never fabricated.
- **Error Normalization (`backend/app/modules/providers/exceptions.py`, `http.py`):** Maps upstream HTTP errors, transport errors, timeouts (`ProviderTimeoutError`), and malformed JSON (`ProviderBadResponseError`) into normalized `ProviderError` subclasses without leaking API keys.
- **Isolated Adapters (`backend/app/modules/providers/adapters/`):**
  - `OpenAIAdapter` (`openai.py`)
  - `GeminiAdapter` (`gemini.py`, authenticates via `x-goog-api-key` header rather than URL query parameters)
  - `AnthropicAdapter` (`anthropic.py`)
  - `OpenRouterAdapter` (`openrouter.py`)
  - `get_provider_adapter` (`registry.py`)

---

## 2. Credential Management & Model Catalog

- **Endpoints (`backend/app/modules/providers/router.py`):**
  - `POST /api/v1/providers/credentials` — encrypts API key with AES-256-GCM before storage; returns masked `key_hint` only.
  - `GET /api/v1/providers/credentials` & `GET /api/v1/providers/credentials/{id}` — user-scoped listing/detail with masked `key_hint` only.
  - `PATCH /api/v1/providers/credentials/{id}` — rotates API key (re-encrypted) or updates metadata.
  - `DELETE /api/v1/providers/credentials/{id}` — deletes user-owned credential.
  - `POST /api/v1/providers/credentials/{id}/validate` — decrypts server-side and validates against the provider adapter.
  - `POST /api/v1/providers/credentials/{id}/sync-models` & `GET /api/v1/providers/models` — syncs and lists `provider_models` (`model_id`, `display_name`, `context_window`, `capabilities`). Model pricing remains separate for Phase 3.

---

## 3. Known Limitations (Deferred to Later Phases)

- **No Central AI Gateway proxy yet:** Gateway request forwarding, budget enforcement, rate limiting, and cost calculation are deferred to Phase 3+.
- **Streaming (SSE) not implemented:** Adapters currently implement non-streaming `chat_completion` only.
- **Ollama not yet added:** Planned for future local provider integration.
- **No live provider API calls in CI/tests:** All adapter and credential validation tests use `httpx.MockTransport`.

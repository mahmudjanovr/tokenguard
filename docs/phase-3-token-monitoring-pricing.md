# Phase 3 — Token Monitoring & Pricing Engine

**Date:** 2026-12-04  
**Scope:** Idempotent token usage recording, dynamic model pricing with history & snapshots, Decimal-exclusive cost calculation, and user-scoped usage analytics APIs.

---

## 1. Architecture & Calculation Semantics

### 1.1 Usage Recording (`backend/app/modules/usage/service.py`)
- `record_usage(db, payload)` persists `UsageLog` entries with UTC timestamps, `BigInteger` token counts (`input_tokens`, `output_tokens`, `cached_input_tokens`, `total_tokens`), `usage_source` (`provider_reported | estimated | missing`), `request_status`, `pricing_id`, `pricing_snapshot`, `cost_amount` (`Numeric(18, 8)`), `cost_status` (`complete | incomplete`), and `currency`.
- **Idempotency:** Enforced via `(user_id, idempotency_key)` unique constraint (`uq_usage_logs_user_idempotency`) plus pre-insert check and `IntegrityError` recovery.
- **Pricing Snapshot Immutability:** `build_pricing_snapshot(pricing)` stores the exact rates at recording time on `UsageLog.pricing_snapshot`, ensuring future pricing updates never alter historical usage costs.

### 1.2 Cost Calculation (`backend/app/modules/pricing/calculator.py`)
- Uses Python `Decimal` exclusively (quantized to `0.00000001` with `ROUND_HALF_UP`).
- **Billable Input Semantics (No Double-Counting):**
  - When `input_includes_cached=True` (e.g., OpenAI, Gemini, OpenRouter): `billable_input_tokens = max(input_tokens - cached_input_tokens, 0)`.
  - When `input_includes_cached=False` (e.g., Anthropic): `billable_input_tokens = input_tokens`.
- **Formulas (per 1,000,000 tokens):**
  - `input_cost = billable_input_tokens * input_cost_per_million / 1,000,000`
  - `output_cost = output_tokens * output_cost_per_million / 1,000,000`
  - `cached_input_cost = cached_input_tokens * cached_input_cost_per_million / 1,000,000`
- **Incomplete Cost Handling:** Missing token counts, missing pricing, or `cached_input_tokens > 0` without `cached_input_cost_per_million` returns `cost_status="incomplete"` and `cost_amount=None` rather than fabricating zero.

---

## 2. Database Changes (`2843deb9fb11_phase_3_usage_and_pricing.py`)

- `users`: Added `is_admin` (`Boolean`, default `False`) for admin-only global pricing mutations.
- `model_pricing`: Added `pricing_unit`, `effective_to`, `source_url`, `last_verified_at`, and index `ix_model_pricing_lookup` (`provider, model_name, effective_from`).
- `usage_logs`: Added `provider_credential_id`, `request_id`, `idempotency_key` (`uq_usage_logs_user_idempotency`), nullable `BigInteger` token columns (`input_tokens`, `output_tokens`, `cached_input_tokens`, `total_tokens`), `usage_source`, `request_status`, `pricing_id`, `pricing_snapshot`, `cost_status`, `currency`, and nullable `cost_amount` / `status_code`.

---

## 3. API Endpoints

- **Pricing (`backend/app/modules/pricing/router.py`):**
  - `GET /api/v1/pricing` (authenticated)
  - `GET /api/v1/pricing/{provider}/{model_id}` (authenticated; supports slash-delimited model IDs)
  - `POST /api/v1/pricing` (admin-only; `403` for ordinary users)
  - `PUT /api/v1/pricing/{pricing_id}` (admin-only; `403` for ordinary users)
- **Usage Analytics (`backend/app/modules/usage/router.py`):**
  - `GET /api/v1/usage` (paginated, UTC date/provider/model filters)
  - `GET /api/v1/usage/summary`
  - `GET /api/v1/usage/by-provider`
  - `GET /api/v1/usage/by-model`
  - `GET /api/v1/usage/timeline`

---

## 4. Official Provider Pricing Sources

Pricing is **not** hardcoded in application logic; it is stored dynamically in `model_pricing` with `source_url` and `last_verified_at`:
- **OpenAI:** `https://openai.com/api/pricing/`
- **Google Gemini:** `https://ai.google.dev/gemini-api/docs/pricing`
- **Anthropic:** `https://www.anthropic.com/pricing`
- **OpenRouter:** `https://openrouter.ai/models` (per-model dynamic rates)

---

## 5. Verification Results

- `ruff check --fix app alembic tests` — **All checks passed!**
- `pytest -v` — **34 passed**
- `mypy app` — **Success: no issues found in 49 source files**
- `alembic upgrade head` → `downgrade -1` → `upgrade head` — **All succeeded cleanly on SQLite**
- `TestClient(app).get('/api/v1/health')` — **200 `{'status': 'ok'}`**

---

## 6. Known Limitations

- Central AI Gateway forwarding, budget enforcement, rate limiting, alerts, Ollama, and frontend dashboard remain deferred to Phase 4+.
- PostgreSQL 16 live migration execution remains unverified until Docker Desktop / WSL 2 is available.

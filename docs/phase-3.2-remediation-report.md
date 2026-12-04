# Phase 3.2 — Pricing & Usage Integrity Remediation Report

**Date:** 2026-12-04  
**Scope:** Remediation of all Medium and Low findings plus missing test coverage identified in `docs/phase-3.1-independent-audit.md`.

---

## 1. Findings & Resolutions

| # | Finding (Severity) | Resolution | Files Changed |
| --- | --- | --- | --- |
| 1 | Cost calculator validation (**Medium**) | Added `InvalidUsageCostInputError` rejecting negative tokens/prices, `cached_input_tokens > input_tokens` when `input_includes_cached=True`, unsupported `pricing_unit`, invalid currency codes, and currency mismatches without clamping | `backend/app/modules/pricing/calculator.py` |
| 2 | Multi-currency analytics (**Medium**) | Added `CurrencyCostTotal` / `costs_by_currency` in `UsageSummaryResponse` (setting `known_cost_total=None` and `currency=None` when multiple currencies exist) and grouped `by-provider`, `by-model`, and `timeline` by `currency` | `backend/app/modules/usage/schemas.py`, `service.py` |
| 3 | Pricing history integrity (**Medium**) | Enforced `effective_to > effective_from`, half-open `[effective_from, effective_to)` non-overlap checks (`409` on overlap, `422` on invalid dates), and immutable rate versioning on `PUT /api/v1/pricing/{id}` (closes previous version and inserts a new `ModelPricing` row) | `backend/app/modules/pricing/schemas.py`, `service.py`, `router.py` |
| 4 | Usage ownership validation (**Low**) | Added `_validate_usage_references` in `record_usage` verifying `provider_credential_id` and `gateway_key_id` exist, belong to `payload.user_id`, and are active/non-revoked | `backend/app/modules/usage/service.py` |
| 5 | Deterministic pagination (**Low**) | Added `UsageLog.id.desc()` secondary sort tie-breaker in `list_usage_logs` | `backend/app/modules/usage/service.py` |
| 6 | Migration downgrade workaround (**Low**) | Documented SQLite `server_default='0'` workaround in `downgrade()` and verified clean `upgrade head -> downgrade -1 -> upgrade head` | `backend/alembic/versions/2843deb9fb11_phase_3_usage_and_pricing.py` |

---

## 2. Tests Added

- **`backend/tests/test_pricing_and_cost.py`:**
  - `test_cost_calculator_validation_rules_and_rounding` (negative tokens/prices, `cached > input`, unsupported `pricing_unit`, currency mismatch, `ROUND_HALF_UP` boundary)
  - Extended `test_pricing_api_admin_rbac_and_slash_model_lookup` (immutable versioning on `PUT`, overlapping interval `409`, invalid `effective_to <= effective_from` `422`, adjacent intervals `[2026-01-01, 2026-02-01)` + `[2026-02-01, None)`)
- **`backend/tests/test_usage_and_analytics.py`:**
  - `test_multi_currency_analytics_ownership_and_pagination` (USD/EUR separation in summary, cross-user/nonexistent/revoked credential & gateway key rejection, deterministic pagination with identical timestamps)
  - Extended `test_usage_idempotency_snapshots_analytics_and_isolation` (empty date range analytics)

---

## 3. Full Verification Results

- `.\.venv\Scripts\ruff.exe check app alembic tests` — **All checks passed!**
- `.\.venv\Scripts\pytest.exe -v` — **36 passed in 22.70s** (includes all Phase 1, Phase 2, and Phase 3 tests; zero live provider API calls).
- `.\.venv\Scripts\mypy.exe app` — **Success: no issues found in 49 source files**.
- `.\.venv\Scripts\alembic.exe upgrade head` → `downgrade -1` → `upgrade head` — **All succeeded cleanly on SQLite**.
- `TestClient(app).get('/api/v1/health')` — **200 `{'status': 'ok'}`**.

---

## 4. Remaining Limitations

- Live PostgreSQL 16 and Redis 7 execution remains unverified until Docker Desktop / WSL 2 is available.
- Central AI Gateway forwarding, budgets, rate limiting, alerts, Ollama, and frontend dashboard remain deferred to Phase 4+.

# Phase 3.3 — Independent Technical Audit (Read-Only)

**Date:** 2026-12-04  
**Scope:** Independent, read-only audit of the complete Phase 3 implementation (`calculator.py`, `pricing/`, `usage/`, `models.py`, `2843deb9fb11_phase_3_usage_and_pricing.py`, and tests).  
**Verdict:** **PASS** *(Safe to approve Phase 3 and proceed to Phase 4; 3 Low and 1 Informational items noted below)*

---

## 1. Findings Summary

| Severity | Finding | Location |
| --- | --- | --- |
| **Critical** | None found | — |
| **High** | None found | — |
| **Medium** | None found | — |
| **Low** | `_ensure_no_overlap` enforces non-overlapping `[effective_from, effective_to)` intervals in application SQL (`SELECT` before `INSERT`); concurrent transactions inserting *different* overlapping `effective_from` timestamps are not blocked by `uq_model_pricing_provider_model_effective` alone (PostgreSQL would require an `EXCLUDE USING gist` constraint or serializable/advisory locking) | `backend/app/modules/pricing/service.py:57-83` |
| **Low** | `get_usage_timeline` uses `func.date(UsageLog.created_at)`; on PostgreSQL `TIMESTAMPTZ`, `DATE(col)` depends on the DB session `TimeZone` setting unless explicitly cast via `AT TIME ZONE 'UTC'` | `backend/app/modules/usage/service.py:373-381` |
| **Low** | `IntegrityError` concurrency recovery paths in `record_usage` and `create_pricing`/`update_pricing` are implemented in code but not directly exercised by a simulated concurrency test | `backend/app/modules/usage/service.py:118-132`, `pricing/service.py:165-171` |
| **Informational** | Neon PostgreSQL 18 live execution is pending (local `.env` is configured for `sqlite+aiosqlite` + `memory` cache; no PostgreSQL development branch URL is configured locally) | `backend/app/core/config.py`, `alembic/versions/2843deb9fb11_phase_3_usage_and_pricing.py` |

---

## 2. Scope Verification

1. **Cost Calculation (`backend/app/modules/pricing/calculator.py`):**
   - `calculate_usage_cost` validates non-negative `input_tokens`, `output_tokens`, `cached_input_tokens`, non-negative `PricingRates`, `cached_input_tokens <= input_tokens` when `input_includes_cached=True`, `pricing_unit == "per_1m_tokens"`, 3-letter `currency`, and `expected_currency` (`InvalidUsageCostInputError`).
   - Uses `Decimal` exclusively with `ROUND_HALF_UP` to `0.00000001`.
   - Zero usage, missing usage, incomplete cost, and invalid input are distinct.

2. **Pricing History (`backend/app/modules/pricing/service.py`, `schemas.py`, `router.py`):**
   - Half-open `[effective_from, effective_to)` intervals and `effective_to > effective_from` are enforced.
   - `update_pricing` closes `existing.effective_to` and creates a new `ModelPricing` row when rates change, preserving historical `ModelPricing` rows and `UsageLog.pricing_snapshot`.

3. **Usage Recording (`backend/app/modules/usage/service.py`):**
   - `_validate_usage_references` checks ownership and active/non-revoked status for `provider_credential_id` and `gateway_key_id`.
   - `(user_id, idempotency_key)` uniqueness (`uq_usage_logs_user_idempotency`) prevents duplicate usage rows.

4. **Analytics (`backend/app/modules/usage/service.py`, `schemas.py`, `router.py`):**
   - Multi-currency totals are separated via `costs_by_currency` (`CurrencyCostTotal`) and `GROUP BY ..., currency`; `known_cost_total` is `None` when multiple currencies exist.
   - Pagination uses deterministic `order_by(UsageLog.created_at.desc(), UsageLog.id.desc())`.
   - Empty date ranges return `0` counts and `costs_by_currency=[]`.

5. **Security:**
   - `POST /api/v1/pricing` and `PUT /api/v1/pricing/{pricing_id}` enforce `require_admin_user` (`403` for non-admins).
   - All `/api/v1/usage*` endpoints filter by `current_user.id`.

---

## 3. PostgreSQL Verification Status

- **Current Local Configuration:** `sqlite+aiosqlite` (`APP_ENV=development`, `CACHE_BACKEND=memory`). No PostgreSQL development branch connection is configured locally, so no PostgreSQL connection was attempted.
- **Safe Setup Required for Neon PostgreSQL 18 Verification:**
  1. Create a dedicated **development/test branch** in Neon (never connect to the production branch).
  2. Set a temporary `DATABASE_URL=postgresql+asyncpg://...` (with `ssl=require` or `sslmode=require` as required by `asyncpg`) in a local test environment without replacing the SQLite dev default unless intended.
  3. Run `alembic upgrade head`, `alembic downgrade -1`, `alembic upgrade head`, and `pytest` against that dev branch, paying attention to `get_usage_timeline` timezone behavior (`AT TIME ZONE 'UTC'`).

---

## 4. Read-Only Verification Results

| Check | Command | Result |
| --- | --- | --- |
| Ruff | `.\.venv\Scripts\ruff.exe check app alembic tests` | **All checks passed!** |
| Pytest | `.\.venv\Scripts\pytest.exe -v` | **36 passed in 16.23s** |
| Mypy | `.\.venv\Scripts\mypy.exe app` | **Success: no issues found in 49 source files** |
| Alembic state | `.\.venv\Scripts\alembic.exe current` & `heads` | **`2843deb9fb11 (head)`** |
| Alembic schema sync | `.\.venv\Scripts\alembic.exe check` | **`No new upgrade operations detected.`** |

---

## 5. Approval Recommendation

**Safe to approve Phase 3** and proceed to Phase 4. The 3 Low items (PostgreSQL `AT TIME ZONE 'UTC'` for timeline bucketing, DB-level overlap exclusion on PostgreSQL, and concurrency unit tests) can be addressed alongside Phase 4 or when Neon PostgreSQL 18 dev-branch testing is enabled.

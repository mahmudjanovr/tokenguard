# Phase 3.1 — Independent Technical Audit

**Date:** 2026-12-04  
**Scope:** Read-only independent audit of Phase 3 (cost calculation, pricing history, usage recording/idempotency, analytics, migrations, security, and verification history).  
**Verdict:** **PASS WITH CONDITIONS** *(All Medium and Low code conditions remediated in Phase 3.2; see `docs/phase-3.2-remediation-report.md`)*

---

## 1. Findings Summary

| Severity | Finding | Location | Remediation Status |
| --- | --- | --- | --- |
| **Medium** | `calculate_usage_cost` does not reject negative token counts, negative prices, `cached_input_tokens > input_tokens`, or unsupported `pricing_unit` values; analytics aggregations sum across currencies | `backend/app/modules/pricing/calculator.py`, `backend/app/modules/usage/service.py` | **Resolved (Phase 3.2)** |
| **Medium** | `create_pricing` does not prevent overlapping `[effective_from, effective_to)` ranges or validate `effective_to > effective_from`; `update_pricing` mutates `ModelPricing` rates in place | `backend/app/modules/pricing/service.py` | **Resolved (Phase 3.2)** |
| **Low** | `record_usage` does not verify that `provider_credential_id` or `gateway_key_id` belongs to `payload.user_id` | `backend/app/modules/usage/service.py` | **Resolved (Phase 3.2)** |
| **Low** | `list_usage_logs` orders only by `created_at.desc()` without a deterministic `id.desc()` tie-breaker | `backend/app/modules/usage/service.py` | **Resolved (Phase 3.2)** |
| **Low** | Migration `downgrade()` adds `server_default='0'` on `completion_tokens`/`prompt_tokens` for SQLite `NOT NULL` compatibility | `backend/alembic/versions/2843deb9fb11_phase_3_usage_and_pricing.py` | **Documented (Phase 3.2)** |
| **Informational** | PostgreSQL 16 compatibility is verified by code inspection only; live PostgreSQL execution remains unverified until Docker/PostgreSQL is available | `backend/alembic/versions/2843deb9fb11_phase_3_usage_and_pricing.py` | **Pending Docker/PostgreSQL** |

*(No Critical or High findings were identified.)*

---

## 2. Detailed Audit by Area

### 2.1 Cost Calculation Correctness (`backend/app/modules/pricing/calculator.py`)
- **Verified:**
  - Uses Python `Decimal` exclusively (`_ONE_MILLION = Decimal("1000000")`, `_COST_QUANTUM = Decimal("0.00000001")`, `ROUND_HALF_UP`).
  - `input_includes_cached` semantics are explicit (`max(input_tokens - effective_cached, 0)` when `True`, raw `input_tokens` when `False`).
  - Missing `pricing`, missing `input_tokens`/`output_tokens`, or `cached_input_tokens > 0` with `cached_input_cost_per_million is None` all return `cost_status="incomplete"` and `cost_amount=None`.
  - Zero tokens (`0`) return `cost_status="complete"` and `Decimal("0.00000000")`.
- **Gaps (Medium):**
  - `calculate_usage_cost` relies on Pydantic `ge=0` in request schemas rather than enforcing non-negative inputs/rates inside the function itself, does not reject `cached_input_tokens > input_tokens` when `input_includes_cached=True`, and does not validate `pricing.pricing_unit == "per_1m_tokens"`.

### 2.2 Pricing History & Source Integrity (`backend/app/modules/pricing/`)
- **Verified:**
  - Historical `UsageLog` rows persist `pricing_snapshot` JSON at recording time, so updating `ModelPricing` does not alter historical `UsageLog.cost_amount` (`test_usage_idempotency_snapshots_analytics_and_isolation`).
  - `POST /api/v1/pricing` and `PUT /api/v1/pricing/{pricing_id}` require `require_admin_user` (`403 Forbidden` for ordinary users).
  - `source_url` and `last_verified_at` are stored on `ModelPricing`; no guessed pricing is hardcoded in `app/`.
  - Official documentation URLs in `docs/phase-3-token-monitoring-pricing.md` (`openai.com/api/pricing/`, `ai.google.dev/gemini-api/docs/pricing`, `anthropic.com/pricing`, `openrouter.ai/models`) match standard provider docs, and no unverified prices are seeded.
- **Gaps (Medium):**
  - **Reproduction (Overlapping Pricing Periods):** Call `create_pricing` twice for `("openai", "gpt-4o-mini")` with `effective_from=2026-01-01` (`effective_to=None`) and `effective_from=2026-02-01` (`effective_to=None`). Both succeed; `effective_to <= effective_from` is also accepted.

### 2.3 Usage Recording & Idempotency (`backend/app/modules/usage/service.py`)
- **Verified:**
  - `(user_id, idempotency_key)` uniqueness is enforced at both service and DB constraint (`uq_usage_logs_user_idempotency`) levels with `IntegrityError` rollback/recovery.
  - `usage_source` (`provider_reported | estimated | missing`) and nullable `BigInteger` token columns keep missing distinct from `0`.
  - No `PUT`/`PATCH`/`DELETE` endpoints exist for `UsageLog`, preventing cross-user or user modification.

### 2.4 Analytics Correctness (`backend/app/modules/usage/service.py`, `router.py`)
- **Verified:**
  - All 5 endpoints filter by `UsageLog.user_id == current_user.id`.
  - `known_cost_total` aggregates only `cost_status == "complete"` rows; incomplete rows increment `incomplete_cost_requests` and set `has_incomplete_costs=True`.
  - `get_usage_by_model` groups by `(UsageLog.provider, UsageLog.model_name)`, keeping identical model IDs under different providers separate.
- **Gaps:** Single-currency assumption in `known_cost_total` (`func.max(UsageLog.currency)`) and missing `UsageLog.id.desc()` tie-breaker in `list_usage_logs`.

### 2.5 Database & Migration (`2843deb9fb11_phase_3_usage_and_pricing.py`)
- **Verified:** Portable `Uuid`, `BigInteger`, `Numeric(18, 8)`, `JSON`, `DateTime(timezone=True)`, and `sa.false()`. `downgrade()` cleanly reverts Phase 3 changes without touching Phase 1/2 tables.
- **Unverified:** Live PostgreSQL 16 migration execution (Docker/PostgreSQL unavailable).

---

## 3. Phase 3 Verification Failure Investigation

1. **Alembic SQLite batch `ValueError: Constraint must have a name` (`2843deb9fb11`):**
   - *Type:* Migration issue (autogenerate emitted unnamed FKs `None` under `batch_alter_table`).
   - *Resolution:* Named `fk_usage_logs_provider_credential_id` and `fk_usage_logs_pricing_id`, added `server_default='0'` on downgrade columns, used `sa.false()`, and removed partial `tokenguard_dev.db` before re-running `upgrade head -> downgrade -1 -> upgrade head`.
2. **Snapshot string format mismatch (`test_usage_and_analytics.py:118`):**
   - *Type:* Test assertion issue (`Numeric(18, 8)` serialized `"0.15000000"` vs `"0.15"`).
   - *Resolution:* Compared `Decimal(...) == Decimal("0.15")`.
3. **Mypy `Select[Any]` variance errors (`usage/service.py:188, 238, 291`):**
   - *Type:* Typing issue in `_apply_usage_filters`.
   - *Resolution:* Replaced with `_usage_filter_clauses(...) -> list[ColumnElement[bool]]` passed to `.where(*clauses)`. All 34 tests, Ruff, Mypy (49 files), Alembic, and `/api/v1/health` subsequently passed.

---

## 4. Missing Test Coverage

1. Negative token counts, negative prices, and `cached_input_tokens > input_tokens` validation in `calculate_usage_cost`.
2. `ROUND_HALF_UP` boundary precision tests at the 8th/9th decimal place.
3. Multi-currency handling / mismatch tests.
4. Concurrent `record_usage` idempotency (`IntegrityError` recovery path).
5. Overlapping pricing periods and `effective_to <= effective_from` rejection.
6. Empty date range analytics responses (`/usage`, `/summary`, `/by-provider`, `/by-model`, `/timeline`).
7. Live PostgreSQL 16 integration & migration execution.

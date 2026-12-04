# Phase 3.4 — Final Integrity Hardening Report

**Date:** 2026-12-04  
**Scope:** Resolution of the three Low findings from `docs/phase-3.3-independent-audit.md` prior to Phase 4.

---

## 1. Findings & Resolutions

| # | Finding (Severity) | Resolution | Files Changed |
| --- | --- | --- | --- |
| 1 | Pricing concurrency safety (**Low**) | Added `_pricing_write_lock(db, provider, model_name)` in `create_pricing` and `update_pricing`. Uses PostgreSQL transaction-scoped advisory locking (`SELECT pg_advisory_xact_lock(:key)` with deterministic 64-bit signed SHA-256 key) on `"postgresql"` (zero extension requirements, auto-released on commit/rollback) plus an in-process `asyncio.Lock` for SQLite local development. | `backend/app/modules/pricing/service.py` |
| 2 | UTC timeline correctness (**Low**) | Updated `get_usage_timeline` to use `func.date(func.timezone("UTC", UsageLog.created_at))` on `"postgresql"` so `TIMESTAMPTZ` values always bucket by UTC regardless of DB session `TimeZone`, while keeping `func.date(UsageLog.created_at)` on SQLite. | `backend/app/modules/usage/service.py` |
| 3 | Concurrency & UTC boundary tests (**Low**) | Added tests for concurrent idempotent `record_usage` + `IntegrityError` race recovery, concurrent overlapping `create_pricing`, concurrent `update_pricing` serialization, UTC midnight / non-UTC offset timeline bucketing, and an optional live PostgreSQL test gated on `TEST_POSTGRES_URL`. | `backend/tests/test_concurrency_and_utc.py` |

---

## 2. Exact Verification Results

- `.\.venv\Scripts\ruff.exe check app alembic tests` — **All checks passed!**
- `.\.venv\Scripts\pytest.exe -v` — **40 passed, 1 skipped in 18.18s** (`test_postgres_advisory_lock_and_utc_timeline_live` skipped because `TEST_POSTGRES_URL` is not set).
- `.\.venv\Scripts\mypy.exe app` — **Success: no issues found in 49 source files**.
- `.\.venv\Scripts\alembic.exe upgrade head` → `downgrade -1` → `upgrade head` — **All succeeded cleanly on SQLite** (no new migration was required for Phase 3.4).
- `TestClient(app).get('/api/v1/health')` — **200 `{'status': 'ok'}`**.

---

## 3. Concurrency Guarantees & Remaining Limitations

- **PostgreSQL:** `pg_advisory_xact_lock` serializes all `create_pricing` and `update_pricing` transactions for the same `(provider, model_name)` across workers/processes without requiring `btree_gist` extension privileges.
- **SQLite:** Process-local `asyncio.Lock` serializes concurrent async tasks in-process, and SQLite's file-level write lock serializes writes.
- **Unverified PostgreSQL Behavior:** Live execution of `pg_advisory_xact_lock`, `timezone('UTC', created_at)`, and Alembic migrations against **Neon PostgreSQL 18** remains unverified until `TEST_POSTGRES_URL` (pointing to a dedicated Neon development branch) is provided.

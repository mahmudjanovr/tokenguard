# Phase 3.5 — Neon PostgreSQL 18 Integration Verification

**Date:** 2026-12-10  
**Status:** **COMPLETE — Verified Live on Neon PostgreSQL 18.7 (`tokenguard-test` branch)**

---

## 1. Environment & Target Verification

- Checked process environment (`TEST_POSTGRES_URL`): **SET** (value never logged or committed).
- Verified target database before running migrations:
  - Engine: **PostgreSQL 18.7** (`aarch64-unknown-linux-gnu`)
  - Database: `neondb` (dedicated `tokenguard-test` branch; `public` schema had `0` tables and only `['public']` schema existed).
  - Driver normalization: `postgresql://` → `postgresql+asyncpg://` with `ssl="require"` and `channel_binding` stripped via `app.core.database.normalize_database_url`.
- All live integration tests ran strictly inside an isolated ephemeral schema (`tokenguard_test_<12hex>` with `SET LOCAL search_path TO <schema>` and no `public` fallback) and were verified cleaned up afterward (`POST_RUN_USER_SCHEMAS: ['public']`, `POST_RUN_PUBLIC_TABLES: 0`).

---

## 2. Runtime Hardening & Defects Resolved During Phase 3.5

1. **Runtime Neon/PostgreSQL URL Normalization (`5669a7e`):**
   - Added `normalize_database_url` and `build_async_engine` in `backend/app/core/database.py` so runtime `DATABASE_URL` and `backend/alembic/env.py` accept standard Neon connection strings (`postgresql://...?sslmode=require&channel_binding=require`) without failing under `asyncpg`.
   - Refactored `backend/tests/pg_test_utils.py` to delegate to `normalize_database_url` and added unit coverage in `backend/tests/test_database.py` (`db67412`).
2. **Alembic Async Transaction Commit Bug in Isolated Schemas (`09a00a9`):**
   - Live Neon execution surfaced a real bug in `backend/alembic/env.py`: `SET search_path` executed on `connectable.connect()` triggered SQLAlchemy 2.0 autobegin before `context.begin_transaction()`, causing `command.upgrade("head")` to roll back on connection exit and `command.downgrade("-1")` to fail.
   - Fixed by switching `run_async_migrations` to `async with connectable.begin() as connection:`.

---

## 3. Verified Live PostgreSQL 18.7 Capabilities

All items previously blocked in Phase 3.4/3.5 are now verified live on **Neon PostgreSQL 18.7**:
- Alembic migrations (`06ebd51edd9b` → `6b4df59fab89` → `2843deb9fb11`, `downgrade -1`, and re-`upgrade head`) on PostgreSQL 18.7.
- Cross-connection `pg_advisory_xact_lock` serialization under concurrent overlapping `create_pricing` and `update_pricing` transactions.
- `func.date(func.timezone("UTC", UsageLog.created_at))` UTC timeline bucketing under non-UTC PostgreSQL session timezones.
- `uq_usage_logs_user_idempotency` concurrent idempotency race recovery and `User.is_admin` (`sa.false()`) on PostgreSQL 18.7.
- Ephemeral `tokenguard_test_*` schema creation, strict `search_path` isolation, and full teardown.

---

## 4. Exact Verification Results

| Check | Command | Result |
| --- | --- | --- |
| Live Neon PG 18 Test | `.venv/bin/pytest -v -k test_postgres_advisory_lock_and_utc_timeline_live` | **1 passed in 58.74s** |
| Ruff | `.venv/bin/ruff check app alembic tests` | **All checks passed!** |
| Mypy | `.venv/bin/mypy app` | **Success: no issues found in 49 source files** |
| Full Pytest Suite | `.venv/bin/pytest -v` | **49 passed, 0 failed, 0 skipped in 78.88s** |
| Post-Run Cleanup | Schema & `public` table check on `neondb` | **`['public']`, `0` tables** |

---

## 5. Safe Re-Execution Instructions (Dedicated Test Branch Only)

1. Provide `TEST_POSTGRES_URL` in your session environment (never commit to git or `.env`), pointing strictly to a dedicated Neon test branch (`tokenguard-test`):
   ```bash
   export TEST_POSTGRES_URL="postgresql://<user>:<password>@<neon-test-branch-host>/neondb?sslmode=require&channel_binding=require"
   cd backend
   .venv/bin/pytest -v -k test_postgres_advisory_lock_and_utc_timeline_live
   unset TEST_POSTGRES_URL
   ```


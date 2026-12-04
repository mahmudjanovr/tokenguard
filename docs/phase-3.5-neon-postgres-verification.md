# Phase 3.5 — Neon PostgreSQL 18 Integration Verification

**Date:** 2026-12-04  
**Status:** **Blocked / Pending `TEST_POSTGRES_URL` Environment Variable**

---

## 1. Environment Check

- Checked process environment (`os.getenv("TEST_POSTGRES_URL")`): **NOT SET**.
- Checked Windows User & Machine Registry environment variables: **NOT SET**.
- Default local configuration (`sqlite+aiosqlite` + `CACHE_BACKEND=memory`) was left unchanged.
- No connection to any PostgreSQL or Neon production branch was attempted.

---

## 2. Test Execution Results

- Command: `.\.venv\Scripts\pytest.exe -v` (from `backend/`)
- Result: **40 passed, 1 skipped in 18.19s** *(see exact run output)*
  - `tests/test_concurrency_and_utc.py::test_postgres_advisory_lock_and_utc_timeline_live` — **SKIPPED** (`Set TEST_POSTGRES_URL to a dedicated Neon dev branch to run live PostgreSQL tests`)
  - All 40 SQLite / in-memory / unit / API tests — **PASSED**

---

## 3. Remaining Limitations & How to Run Against Neon Dev Branch

Because `TEST_POSTGRES_URL` is not set in the local environment, the following remain unverified against live **Neon PostgreSQL 18**:
- Alembic migrations (`06ebd51edd9b` → `6b4df59fab89` → `2843deb9fb11` and downgrade) on PostgreSQL 18.
- `pg_advisory_xact_lock` under concurrent PostgreSQL transactions.
- `func.date(func.timezone("UTC", UsageLog.created_at))` under non-UTC PostgreSQL session timezones.
- `uq_usage_logs_user_idempotency` and `User.is_admin` (`sa.false()`) on PostgreSQL 18.

### Safe Execution Instructions (Dedicated Neon Dev Branch Only)
1. In PowerShell (session-only, never committed to git or `.env`):
   ```powershell
   $env:TEST_POSTGRES_URL = "postgresql+asyncpg://<dev_user>:<dev_password>@<neon-dev-branch-host>/<dev_db>?ssl=require"
   cd backend
   .\.venv\Scripts\pytest.exe -v -k test_postgres_advisory_lock_and_utc_timeline_live
   ```
2. After verification, clear the variable (`Remove-Item Env:TEST_POSTGRES_URL`).

# Docker-Free Integration Smoke Test Report

**Date:** 2026-12-04  
**Environment:** Windows, Python 3.12.10, `APP_ENV=development`, `DATABASE_URL=sqlite+aiosqlite:///./tokenguard_dev.db`, `CACHE_BACKEND=memory`  
**Services Not Started:** PostgreSQL and Redis were not started.

---

## 1. Issue Caught & Fixed During Smoke Test

- **`BACKEND_CORS_ORIGINS` `.env` Parsing (`backend/app/core/config.py`):**
  - When loading `BACKEND_CORS_ORIGINS=http://localhost:3000` from `.env`, `pydantic-settings` attempted `json.loads()` on `list[str]` inside `DotEnvSettingsSource` before the `mode="before"` field validator ran, raising `SettingsError`.
  - **Fix:** Annotated `BACKEND_CORS_ORIGINS` as `Annotated[list[str], NoDecode]` so `parse_cors_origins` handles both comma-separated and JSON-array strings cleanly.

---

## 2. Actual Commands & Results

### 2.1 FastAPI Lifespan, `/api/v1/health`, and In-Memory Cache
- **TestClient (Lifespan + Cache):**
  ```powershell
  Set-Location backend
  .\.venv\Scripts\python.exe -c "import asyncio; from fastapi.testclient import TestClient; from app.main import app; ..."
  ```
  - `SETTINGS: development sqlite+aiosqlite:///./tokenguard_dev.db memory ['http://localhost:3000']`
  - `HEALTH: 200 {'status': 'ok'}`
  - `CACHE_TYPE: InMemoryCacheBackend` (`ping()` -> `True`, `set`/`get` -> `'ok'`)
  - `CACHE_AFTER_SHUTDOWN: None` (`close_cache_client()` cleared `_cache_client` on lifespan exit)

- **Live Uvicorn HTTP Server:**
  ```powershell
  # Started `.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
  # Queried http://127.0.0.1:8000/api/v1/health via httpx (trust_env=False)
  ```
  - `UVICORN_HEALTH: 200 {'status': 'ok'}`

### 2.2 Alembic SQLite Configuration Inspection
```powershell
Set-Location backend
.\.venv\Scripts\alembic.exe current
.\.venv\Scripts\alembic.exe heads
.\.venv\Scripts\alembic.exe history
```
- **Output:**
  - `INFO  [alembic.runtime.migration] Context impl SQLiteImpl.`
  - `INFO  [alembic.runtime.migration] Will assume non-transactional DDL.`
- Alembic loaded `alembic.ini` and `alembic/env.py` against `sqlite+aiosqlite:///./tokenguard_dev.db` without errors (no revisions exist yet, as expected before Phase 1).

### 2.3 Production Configuration Rejection Check
- `APP_ENV="production"` with `DATABASE_URL="sqlite+aiosqlite:///./tokenguard_dev.db"` -> **Rejected** (`Value error, SQLite DATABASE_URL is only allowed in development or testing`).
- `APP_ENV="production"` with `CACHE_BACKEND="memory"` -> **Rejected** (`Value error, CACHE_BACKEND='memory' is only allowed in development or testing`).

### 2.4 Unit Tests, Lint, and Typecheck (Post-Fix)
- `.\.venv\Scripts\pytest.exe -v` -> **9 passed** (`test_cache.py`, `test_config.py`, `test_database.py`).
- `.\.venv\Scripts\ruff.exe check app alembic tests` -> **All checks passed!**
- `.\.venv\Scripts\mypy.exe app` -> **Success: no issues found in 17 source files**.

---

## 3. Remaining Issues / Notes
- `httpx` on this machine should be invoked with `trust_env=False` for localhost checks if system proxy settings are present, and `uvicorn` subprocess checks should not block on `subprocess.PIPE` without draining output.
- PostgreSQL and Redis remain unverified live until Docker Desktop / WSL 2 is available.

# Docker-Free Local Development Guide

When Docker Desktop / WSL 2 is unavailable on a local machine, TokenGuard can run in a **temporary development profile** using **SQLite (`aiosqlite`)** and an **in-memory cache backend**, while keeping **PostgreSQL 16** and **Redis 7** as the production defaults.

---

## 1. Local Setup (Docker-Free)

1. Copy `.env.example` to `.env` in the project root:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Set the development overrides in `.env`:
   ```env
   APP_ENV=development
   DEBUG=true
   DATABASE_URL=sqlite+aiosqlite:///./tokenguard_dev.db
   CACHE_BACKEND=memory
   ```
3. Install backend dependencies (includes `aiosqlite`) and start FastAPI:
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
   .\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
   ```

---

## 2. Production Configuration (Mandatory PostgreSQL + Redis)

`Settings` in `backend/app/core/config.py` enforces strict startup validation:
- `APP_ENV=production` and `APP_ENV=staging` **fail at startup** if `DATABASE_URL` uses `sqlite` or if `CACHE_BACKEND` is `"memory"`.
- `APP_ENV=production` also **fails at startup** if `DEBUG=true`, `SECRET_KEY` is shorter than 32 characters or starts with `change-me`, or `CREDENTIALS_ENCRYPTION_KEY` is missing/placeholder.

Production `.env` example:
```env
APP_ENV=production
DEBUG=false
SECRET_KEY=<generated-64-char-hex-secret>
CREDENTIALS_ENCRYPTION_KEY=<generated-fernet-key>
DATABASE_URL=postgresql+asyncpg://tokenguard:<strong-password>@<db-host>:5432/tokenguard
CACHE_BACKEND=redis
REDIS_URL=redis://:<strong-redis-password>@<redis-host>:6379/0
BACKEND_CORS_ORIGINS=https://your-dashboard-domain.example
```

---

## 3. Temporary Development Limitations

- **Single-process, ephemeral cache:** `InMemoryCacheBackend` stores keys and TTLs in process memory. Values and rate-limit counters reset on server restart and are not shared across multiple Uvicorn workers.
- **SQLite concurrency & dialect differences:**
  - SQLite uses single-writer locking rather than PostgreSQL MVCC.
  - SQLite lacks PostgreSQL-native types (`JSONB`, native `UUID`, `INET`); Phase 1 SQLAlchemy models should use dialect-portable types (`JSON`, `Uuid` / `String`) so both SQLite and PostgreSQL work seamlessly.
  - Alembic runs with `render_as_batch=True` when using SQLite; all migrations must still be verified against PostgreSQL 16 before production deployment.

---

## 4. Switching Back to PostgreSQL + Redis

When Docker Desktop (or a local PostgreSQL + Redis instance) is available:
1. Start the containers using the existing `docker-compose.yml`:
   ```powershell
   docker compose up -d --wait
   ```
2. Update `.env` back to the PostgreSQL and Redis defaults:
   ```env
   DATABASE_URL=postgresql+asyncpg://tokenguard:tokenguard_dev_password@localhost:5432/tokenguard
   CACHE_BACKEND=redis
   REDIS_URL=redis://:tokenguard_redis_password@localhost:6379/0
   ```
3. Run Alembic migrations against PostgreSQL and restart the backend. No application business logic needs to change because database sessions (`get_db`) and cache access (`get_cache_client` / `CacheBackend`) sit behind clean interfaces.

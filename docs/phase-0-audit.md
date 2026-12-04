# Phase 0.1 — Environment & Architecture Audit

**Date:** 2026-12-04  
**Scope:** Configuration, dependencies, security defaults, Docker Compose, Tailwind CSS v4, and runtime availability.

---

## 1. Environment & Tooling Availability

| Tool | Status | Details |
| --- | --- | --- |
| `node` / `npm` | **Not Installed** | Not found on `PATH` |
| `python` / `py` | **Not Installed** | `python.exe` points to Windows Store stub; `py --list` reports no installed Pythons |
| `git` | **Not Installed** | Not found on `PATH` |
| `docker` | **Not Installed** | Not found on `PATH` |

Because none of these runtimes are installed in the current environment, dependency installation (`npm install`, `pip install`), `next build`, backend import checks, `git init`, and `docker compose` validation **could not be executed**.

---

## 2. Configuration & Dependency Audit

### 2.1 Backend Dependencies & Python Compatibility
- **Target:** `requires-python = ">=3.11"` in `backend/pyproject.toml`.
- **Dependencies:** `fastapi`, `uvicorn[standard]`, `pydantic`, `pydantic-settings`, `sqlalchemy[asyncio]`, `asyncpg`, `alembic`, `redis`, `httpx`, `cryptography` — versions are compatible with Python 3.11+ and Pydantic v2.
- **Issue Found:** `backend/pyproject.toml` was missing a `[build-system]` table, which is required for standard PEP 517/518 editable installs (`pip install -e .[dev]`).
- **Fix Applied:** Added `[build-system]` (`setuptools>=68.0`) to `backend/pyproject.toml`.

### 2.2 Frontend Dependencies & Next.js Compatibility
- **Stack:** `next: ^15.1.0`, `react: ^19.0.0`, `react-dom: ^19.0.0`, `tailwindcss: ^4.0.0`, `@tailwindcss/postcss: ^4.0.0`, `recharts: ^2.15.0`.
- **Issues Found:**
  1. `frontend/eslint.config.mjs` was missing, which causes `next lint` (with ESLint 9) to prompt interactively or fail in CI.
  2. `@eslint/eslintrc` was needed to use `FlatCompat` with `eslint-config-next`.
  3. **Compatibility Watch-Item:** `recharts@^2.15.0` declares React 16/17/18 peer dependencies; with `react@^19.0.0`, `npm install` may require `overrides` or `--legacy-peer-deps` (to be verified when Node/npm is installed).
- **Fixes Applied:** Added `frontend/eslint.config.mjs` and `"@eslint/eslintrc": "^3.2.0"` to `frontend/package.json`.

### 2.3 FastAPI & Security Configuration (`config.py`, `main.py`, `.env.example`)
- **Issues Found:**
  1. `Settings.parse_cors_origins` only handled comma-separated strings and would misparse JSON-formatted array strings (e.g., `["http://localhost:3000"]`).
  2. `Settings` allowed wildcard `"*"` in `BACKEND_CORS_ORIGINS` even though `CORSMiddleware` sets `allow_credentials=True` (violating CORS rules).
  3. `Settings` did not block startup in `APP_ENV=production` if `SECRET_KEY` or `CREDENTIALS_ENCRYPTION_KEY` remained at placeholder/empty values or if `DEBUG=True`.
  4. `main.py` set `allow_methods=["*"]` and `allow_headers=["*"]` and exposed `/docs` and `/openapi.json` unconditionally in production.
- **Fixes Applied:**
  - Updated `parse_cors_origins` in `backend/app/core/config.py` to accept both comma-separated and JSON-array strings and reject `"*"`.
  - Added `validate_production_security` `@model_validator` in `backend/app/core/config.py` to enforce `DEBUG=False`, a strong `SECRET_KEY` (>= 32 chars, non-placeholder), and a non-placeholder `CREDENTIALS_ENCRYPTION_KEY` when `APP_ENV == "production"`.
  - Tightened `allow_methods` and `allow_headers` in `backend/app/main.py` and disabled Swagger/ReDoc/OpenAPI endpoints when `APP_ENV == "production"`.

### 2.4 SQLAlchemy Async & Alembic Configuration
- `backend/app/core/database.py`: Properly configures `create_async_engine`, `pool_pre_ping=True`, `async_sessionmaker(..., expire_on_commit=False)`, and `Base(DeclarativeBase)`.
- **Issue Found:** `backend/alembic/env.py` passed `settings.DATABASE_URL` directly into `config.set_main_option("sqlalchemy.url", ...)`, which fails with `configparser.InterpolationSyntaxError` if a database password contains `%` characters.
- **Fix Applied:** Escaped `%` as `%%` in `backend/alembic/env.py`.

### 2.5 Docker Compose (`docker-compose.yml`)
- **Issue Found:** The Redis healthcheck used `redis-cli -a "${REDIS_PASSWORD:-...}" ping`, which exposes the password in process arguments and emits a CLI warning on stderr.
- **Fix Applied:** Switched the Redis healthcheck to use `REDISCLI_AUTH` inside the container environment (`CMD-SHELL` with `REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping | grep -q PONG`).

### 2.6 Frontend Tailwind CSS v4 Configuration
- **Issue Found:** `frontend/src/app/globals.css` defined `:root` CSS variables (`--background`, `--foreground`, `--card`, `--border`, etc.) without a Tailwind v4 `@theme inline` block, so utility classes like `bg-background` and `border-border` required by `shadcn/ui` would not be generated.
- **Fix Applied:** Added `@theme inline` in `frontend/src/app/globals.css` mapping all semantic color tokens and `--font-sans` / `--font-mono`.

---

## 3. Executed Checks & Remaining Blockers

- **Executed:** Validated `frontend/package.json` JSON syntax via PowerShell `ConvertFrom-Json`.
- **Not Executed (Blocked by missing local runtimes):**
  - `npm install` / `npm run build` / `npm run lint`
  - `python -m venv .venv` / `pip install -r requirements.txt` / Python import checks
  - `docker compose config` / `docker compose up -d`
  - `git init`
- **Action Required:** Install **Node.js 20+**, **Python 3.11+**, **Git**, and **Docker Desktop** before proceeding to Phase 1.

# Phase 0.2 — Runtime Verification Report

**Date:** 2026-12-04  
**Scope:** Runtime verification, dependency installation, React 19 / Recharts compatibility, Docker Compose validation, frontend lint/typecheck/build, and backend import/health checks.

---

## 1. Verified Runtime Versions

| Tool | Version | Notes |
| --- | --- | --- |
| Node.js | `v26.14.0` | Verified via `node -v` (after refreshing `PATH` from Windows Registry) |
| npm | `11.21.3` | Executed via `npm.cmd` (PowerShell blocks `npm.ps1`) |
| Python | `3.12.10` | Verified via `python --version` |
| Git | `2.56.1.windows.1` | Initialized repository at `.git/` |
| Docker | `29.10.1` (build `c48360f`) | CLI available; Docker Engine daemon **not running** |
| Docker Compose | `v5.8.1` | `docker compose config --quiet` passed with exit code `0` |

---

## 2. Fixes Applied During Runtime Verification

1. **Backend Editable Build (`backend/pyproject.toml`):**
   - `pip install -e ".[dev]"` initially failed with `Multiple top-level packages discovered in a flat-layout: ['app', 'alembic']`.
   - **Fix:** Added `[tool.setuptools.packages.find]` with `include = ["app*"]`. Re-running `pip install -e ".[dev]"` succeeded cleanly.
2. **React 19 + Recharts Compatibility (`frontend/package.json`):**
   - `recharts@^2.15.0` triggered an npm deprecation warning (`1.x and 2.x branches are no longer active. Bump to Recharts v3`).
   - **Fix:** Upgraded to `recharts@^3.0.0` via `npm.cmd install recharts@^3.0.0`, which supports React 19 natively with zero peer-dependency conflicts.
3. **Docker Compose Redis Healthcheck (`docker-compose.yml`):**
   - `docker compose config` warned `The "REDIS_PASSWORD" variable is not set. Defaulting to a blank string.` due to unescaped `$REDIS_PASSWORD` inside `healthcheck.test`.
   - **Fix:** Escaped as `$$REDIS_PASSWORD` so Compose passes it into the container shell; `docker compose config --quiet` then exited `0` with no warnings.
4. **Alembic Import Sorting (`backend/alembic/env.py`):**
   - `ruff check app alembic` flagged `I001` (unsorted imports).
   - **Fix:** Ran `ruff check --fix app alembic`; subsequent `ruff check app alembic` passed cleanly.

---

## 3. Actual Test & Verification Results

| Check | Command | Result |
| --- | --- | --- |
| Git initialization | `git init` | **Passed** (initialized `.git/`) |
| Backend venv & install | `python -m venv .venv` & `pip install -e ".[dev]"` | **Passed** |
| Backend import & health | `TestClient(app).get('/api/v1/health')` | **Passed** (`200 {'status': 'ok'}`) |
| Backend typecheck | `mypy app` | **Passed** (`Success: no issues found in 17 source files`) |
| Backend lint | `ruff check app alembic` | **Passed** (`All checks passed!`) |
| Frontend install & Recharts v3 | `npm.cmd install` & `npm.cmd install recharts@^3.0.0` | **Passed** (373 packages audited) |
| Frontend typecheck | `npm.cmd run typecheck` (`tsc --noEmit`) | **Passed** |
| Frontend lint | `npm.cmd run lint` (`next lint`) | **Passed** (`No ESLint warnings or errors`) |
| Frontend production build | `npm.cmd run build` (`next build`) | **Passed** (Next.js 15.5.29, `/` static prerendered) |
| Docker Compose config | `docker compose config --quiet` | **Passed** (exit code `0`, no warnings) |
| Docker Compose start & health | `docker compose up -d --wait` | **Blocked / Failed** (Docker Engine daemon not running: `open //./pipe/docker_engine: The system cannot find the file specified`) |

---

## 4. Remaining Issues / Blockers

1. **Docker Desktop Daemon Not Running:** Start Docker Desktop (so the `docker_engine` named pipe is available), then run `docker compose up -d --wait` and `docker compose ps` to verify `postgres` and `redis` reach `(healthy)` status before Phase 1 migrations.
2. **IDE Session `PATH`:** Tools installed mid-session required refreshing `PATH` from the Windows Registry inside PowerShell. Restarting the IDE/terminal will pick up the updated `PATH` permanently.

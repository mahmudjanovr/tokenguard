# TokenGuard — Pre-Release Security Review & Production Readiness Guide

**Date:** 2026-12-10  
**Scope:** Phases 0–5 complete (Backend API, Central AI Gateway, Rate Limits, Budgets, Next.js Developer Dashboard, GitHub Actions CI).

---

## 1. Pre-Release Security Review

### Verified Security Controls

| Control | Status | Implementation Reference |
| --- | --- | --- |
| **Password Hashing (Argon2id)** | VERIFIED | `backend/app/core/security.py` (`hash_password`, `verify_password`) with 12-char minimum in `auth/schemas.py` |
| **Login Timing Equalization** | VERIFIED | `backend/app/modules/auth/service.py` (`_DUMMY_PASSWORD_HASH`) prevents user enumeration via Argon2 timing |
| **Session Cookies (`HttpOnly`)** | VERIFIED | `backend/app/modules/auth/router.py` sets `tg_access_token` with `httponly=True`, `samesite="lax"`, `secure=(APP_ENV == "production")` |
| **Zero Browser Secret Storage** | VERIFIED | `frontend/src/lib/api.ts` uses `credentials: "include"` exclusively; `rg "localStorage\|sessionStorage" frontend/src/` confirms 0 usages |
| **Credential Encryption at Rest** | VERIFIED | AES-256-GCM with 96-bit random nonce & tamper detection (`backend/app/core/security.py`); responses expose only masked `key_hint` |
| **Virtual Gateway Keys** | VERIFIED | `tg_live_` + 32-byte `secrets.token_urlsafe`, SHA-256 stored hash, `hmac.compare_digest`, scope enforcement (`gateway:invoke`), one-time display |
| **Upstream Secret Scrubbing** | VERIFIED | `backend/app/modules/providers/http.py` (`scrub_sensitive_text`) redacts `sk-*`, `AIza*`, `tg_live_*`, Bearer/header secrets from upstream errors |
| **Gemini Header Auth & Path Safety** | VERIFIED | `backend/app/modules/providers/adapters/gemini.py` uses `x-goog-api-key` header (never query string) and regex-validates model IDs |
| **Audit Trail Secret Redaction** | VERIFIED | `backend/app/modules/audit/service.py` recursively redacts sensitive keys across nested dicts/lists |
| **RBAC on Global Pricing** | VERIFIED | `POST /api/v1/pricing` and `PUT /api/v1/pricing/{id}` require `User.is_admin == True` (`require_admin_user`) |
| **Production Config Guards** | VERIFIED | `Settings.validate_production_security` rejects SQLite, in-memory cache, `DEBUG=True`, weak `SECRET_KEY`, invalid `CREDENTIALS_ENCRYPTION_KEY`, and wildcard CORS `*` |
| **Production OpenAPI Disabled** | VERIFIED | `backend/app/main.py` disables `/openapi.json`, `/docs`, and `/redoc` when `APP_ENV == "production"` |

---

## 2. Production Deployment Requirements

### Infrastructure
1. **PostgreSQL 16 or 18 (e.g., Neon PostgreSQL 18):**
   - `DATABASE_URL` must point to PostgreSQL (`sqlite` is rejected in `staging`/`production`).
   - Standard Neon URLs (`postgresql://...?sslmode=require&channel_binding=require`) are normalized automatically by `app.core.database.normalize_database_url` and `alembic/env.py`.
2. **Redis 7:**
   - `CACHE_BACKEND=redis` and authenticated `REDIS_URL` (`memory` is rejected in `staging`/`production`).
   - Required for multi-worker RPM/TPM rate-limit consistency.
3. **HTTPS / TLS Termination:**
   - Required in production so `Secure` `HttpOnly` session cookies (`tg_access_token`) are transmitted over TLS.
   - Configure `BACKEND_CORS_ORIGINS` with the exact HTTPS frontend origin(s).

### Required Production Environment Variables
- `APP_ENV=production`
- `DEBUG=false`
- `SECRET_KEY` (cryptographically random, >= 32 characters)
- `CREDENTIALS_ENCRYPTION_KEY` (32-byte base64url AES-256-GCM key)
- `DATABASE_URL` (PostgreSQL / Neon)
- `CACHE_BACKEND=redis` and `REDIS_URL`
- `BACKEND_CORS_ORIGINS` (explicit origin list, no `*`)
- `NEXT_PUBLIC_API_BASE_URL` (public HTTPS backend API URL, built into frontend)

### Release Steps
1. Run database migrations before starting new backend workers:
   ```bash
   cd backend && alembic upgrade head
   ```
2. Start FastAPI (`uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2` or Gunicorn + Uvicorn workers).
3. Build and start Next.js (`cd frontend && npm ci && npm run build && npm run start`).
4. Verify `GET /api/v1/health` returns `200 {"status": "ok"}`.

---

## 3. Remaining Blockers & Pre-Production Recommendations

| Priority | Item | Impact & Recommendation |
| --- | --- | --- |
| **High (Pre-Public Launch)** | **Auth Endpoint Rate Limiting** | `/api/v1/auth/login` and `/api/v1/auth/register` do not yet enforce per-IP throttling. Add Redis-backed IP rate limiting before exposing publicly. |
| **Medium** | **Admin Bootstrap & Pricing Seed CLI** | `User.is_admin` defaults to `False`. Add a CLI script (`python -m app.cli promote-admin` / `seed-pricing`) to avoid manual SQL updates during initial deployment. |
| **Medium** | **Containerization (`Dockerfile`s)** | `docker-compose.yml` covers PostgreSQL + Redis only; add multi-stage `Dockerfile`s for `backend/` and `frontend/` for reproducible container deploys. |
| **Medium** | **Security Headers & Structured Logging** | Add HTTP security headers middleware (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, HSTS) and JSON structured request logging with `X-Request-ID`. |
| **Low / Future** | **JWT Revocation & Refresh Tokens** | Access tokens include `jti` but have no server-side denylist or refresh rotation; short `ACCESS_TOKEN_EXPIRE_MINUTES` mitigates exposure today. |
| **Low / Future** | **Streaming (SSE) & Ollama Adapter** | Gateway currently handles non-streaming chat completions across OpenAI, Gemini, Anthropic, and OpenRouter. |

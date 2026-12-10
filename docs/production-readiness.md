# TokenGuard — Production Readiness & Security Guide

**Date:** 2026-12-10  
**Scope:** Phases 0–6 complete (Backend API, Central AI Gateway, Rate Limits, Budgets, Next.js Developer Dashboard, GitHub Actions CI, Production Hardening).

---

## 1. Security Review Summary

| Control | Status | Implementation Reference |
| --- | --- | --- |
| **Password Hashing (Argon2id)** | VERIFIED | `backend/app/core/security.py` (`hash_password`, `verify_password`), 12-char minimum in `auth/schemas.py` |
| **Login Timing Equalization** | VERIFIED | `backend/app/modules/auth/service.py` (`_DUMMY_PASSWORD_HASH`) |
| **Auth Brute-Force Rate Limiting** | VERIFIED | `backend/app/modules/auth/rate_limit.py` (per-IP fixed window on `/auth/login` & `/auth/register`; HTTP `429` + `Retry-After`; fails closed with `503` in production if Redis is down) |
| **Session Cookies (`HttpOnly`)** | VERIFIED | `backend/app/modules/auth/router.py` (`tg_access_token`, `httponly=True`, `samesite="lax"`, `secure=(APP_ENV == "production")`) |
| **CSRF Protection (Origin + Header)** | VERIFIED | `backend/app/core/middleware.py` (`CSRFProtectionMiddleware`) validates `Origin` against `BACKEND_CORS_ORIGINS` (rejects missing/untrusted origins) and requires `X-Requested-With: XMLHttpRequest` on cookie-authenticated `POST`/`PUT`/`PATCH`/`DELETE`; Bearer/API-key requests remain unaffected |
| **Zero Browser Secret Storage** | VERIFIED | `frontend/src/lib/api.ts` uses `credentials: "include"` exclusively; zero `localStorage`/`sessionStorage` usage |
| **HTTP Security Headers** | VERIFIED | `backend/app/core/middleware.py` (`SecurityHeadersMiddleware`) & `frontend/next.config.ts` (`X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, CSP, production HSTS) |
| **Credential Encryption at Rest** | VERIFIED | AES-256-GCM with 96-bit random nonce & tamper detection (`backend/app/core/security.py`); responses expose only masked `key_hint` |
| **Virtual Gateway Keys** | VERIFIED | `tg_live_` + 32-byte `secrets.token_urlsafe`, SHA-256 stored hash, `hmac.compare_digest`, scope enforcement (`gateway:invoke`) |
| **Upstream Secret Scrubbing** | VERIFIED | `backend/app/modules/providers/http.py` (`scrub_sensitive_text`) & Gemini `x-goog-api-key` header + regex model validation |
| **Audit Trail & Request Logging** | VERIFIED | `audit/service.py` recursive secret redaction; `core/logging.py` + `RequestObservabilityMiddleware` emit JSON logs with `X-Request-ID` without headers, query strings, or bodies |
| **Admin Bootstrap & Pricing Seed** | VERIFIED | `backend/app/cli.py` (no hardcoded credentials, password via env/getpass only, idempotent promotion & JSON pricing seeding) |
| **Production Config Guards** | VERIFIED | `Settings.validate_production_security` rejects SQLite, memory cache, `DEBUG=True`, weak `SECRET_KEY`, invalid `CREDENTIALS_ENCRYPTION_KEY`, and wildcard CORS `*` |

---

## 2. Same-Site Cookie & CSRF Deployment Architecture

TokenGuard intentionally issues `HttpOnly`, `SameSite=Lax`, `Secure` (in production) session cookies (`tg_access_token`) paired with server-side `Origin` + `X-Requested-With: XMLHttpRequest` CSRF validation. **Do not weaken `SameSite` to `None`** to accommodate unrelated domains.

### Supported Deployment Topologies
1. **Same-Origin Reverse Proxy (Recommended):** Serve both the Next.js frontend (`/*`) and FastAPI backend (`/api/v1/*`) behind one HTTPS domain (e.g., `https://tokenguard.example.com`). Cookies are first-party, CORS preflights are eliminated, and `NEXT_PUBLIC_API_BASE_URL=https://tokenguard.example.com/api/v1`.
2. **Shared Registrable Domain (Same-Site):** Host frontend at `https://app.example.com` and backend at `https://api.example.com` with `BACKEND_CORS_ORIGINS=https://app.example.com`. Both share the registrable site `example.com`, so browsers transmit `SameSite=Lax` cookies on `credentials: "include"` requests.

### Why Unrelated Domains Break Cookie Auth
Hosting the frontend on `https://myapp.vercel.app` and the backend on `https://myapi.onrender.com` is **cross-site** (different registrable domains). Modern browsers will **not** send `SameSite=Lax` cookies on cross-site XHR/fetch requests, causing `/api/v1/auth/me` to return `401`. Always use a custom domain with either topology above.

### HTTPS & Reverse-Proxy Example (Nginx, No Secrets)
```nginx
server {
    listen 443 ssl http2;
    server_name tokenguard.example.com;

    ssl_certificate     /etc/ssl/certs/tokenguard.pem;
    ssl_certificate_key /etc/ssl/private/tokenguard.key;

    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
    }

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```
Pair this with `APP_ENV=production`, `BACKEND_CORS_ORIGINS=https://tokenguard.example.com`, and `TRUSTED_PROXIES=127.0.0.1/32` (or your proxy's private CIDR).

---

## 3. Container & Deployment Specifications

| Service | Dockerfile | Port | Runtime User | Health Check |
| --- | --- | --- | --- | --- |
| **Backend API** | `backend/Dockerfile` | `8000` | `tokenguard` (UID `1001`) | `GET http://127.0.0.1:8000/api/v1/health` |
| **Frontend UI** | `frontend/Dockerfile` | `3000` | `nextjs` (UID `1001`) | `GET http://127.0.0.1:3000/login` |

### Required Production Environment Variables
- `APP_ENV=production`
- `DEBUG=false`
- `SECRET_KEY` (>= 32 random chars)
- `CREDENTIALS_ENCRYPTION_KEY` (32-byte base64url AES-256-GCM key)
- `DATABASE_URL` (PostgreSQL 16/18 or Neon; Neon `sslmode=require&channel_binding=require` normalized automatically)
- `CACHE_BACKEND=redis` and `REDIS_URL`
- `BACKEND_CORS_ORIGINS` (explicit HTTPS frontend origin(s), no `*`)
- `TRUSTED_PROXIES` (explicit comma-separated or JSON list of reverse-proxy IPs/CIDRs, e.g., `10.0.0.0/8,172.16.0.0/12`; empty by default so `X-Forwarded-For` is never trusted unless the immediate peer IP is in `TRUSTED_PROXIES`)
- `NEXT_PUBLIC_API_BASE_URL` (build-time public HTTPS backend API URL for frontend)

### Release Sequence
1. Run `alembic upgrade head` against PostgreSQL before starting new backend containers.
2. Bootstrap the initial admin (`python -m app.cli bootstrap-admin --email ...`) and optionally seed official pricing (`python -m app.cli seed-pricing --file ... --actor-email ...`).
3. Deploy behind a TLS-terminating reverse proxy and set `TRUSTED_PROXIES` to the proxy's exact IP/CIDR range so `X-Forwarded-For` is walked right-to-left safely.

---

## 4. Database Pooling, Backup, PITR & Migration Recovery Runbook

> **Verification Transparency:**
> - **Verified:** Alembic `upgrade head` → `downgrade -1` → `upgrade head` on SQLite and live **Neon PostgreSQL 18.7** (`tokenguard-test` branch); unit tests for direct `QueuePool` and PgBouncer `-pooler.` `NullPool` + `statement_cache_size=0` (`backend/tests/test_database.py`).
> - **Documented Only (Not Executed on Production):** Live Neon `-pooler` PgBouncer traffic testing, production PITR branch restores, and off-platform `pg_dump` restore drills. Execute a restore drill on a staging branch before public launch.

### 4.1 Neon Direct vs. PgBouncer (`-pooler`) Connection Pooling
- **Direct PostgreSQL / Neon Direct Endpoint:** `DB_POOL_MODE=auto` uses SQLAlchemy's `QueuePool` with `pool_pre_ping=True`, `DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=10`, `DB_POOL_RECYCLE_SECONDS=300`, `DB_POOL_TIMEOUT_SECONDS=30`.
- **Neon Transaction Pooler (`-pooler.` hostname) or Custom PgBouncer (`DB_USE_PGBOUNCER=true`):** Automatically sets `connect_args["statement_cache_size"] = 0` (preventing `asyncpg` prepared-statement collisions) and selects `NullPool` in `DB_POOL_MODE=auto` so PgBouncer manages connection pooling externally.
- **Alembic Migrations:** Always run `alembic upgrade head` against a **direct** PostgreSQL connection (not a transaction pooler) whenever possible, as DDL + advisory locks expect session affinity.

### 4.2 Strict Environment Separation
Maintain separate databases/branches and separate encryption keys (`SECRET_KEY`, `CREDENTIALS_ENCRYPTION_KEY`) for:
1. **Development:** Local SQLite (`sqlite+aiosqlite`) or local Docker PostgreSQL.
2. **Test (`tokenguard-test`):** Ephemeral `tokenguard_test_*` schemas only; never contains real user data.
3. **Staging:** Dedicated Neon branch / PostgreSQL instance for pre-release migration & restore drills.
4. **Production:** Isolated Neon production branch / PostgreSQL cluster; never referenced by `TEST_POSTGRES_URL`.

### 4.3 Neon Backup, PITR & Retention Planning
- **Point-in-Time Recovery (PITR):** Neon retains WAL history for a plan-dependent window (e.g., 24 hours on Free, up to 7–30 days on paid plans). Within that window, you can restore production to any exact timestamp or LSN by creating a restore branch in Neon without overwriting the current branch first.
- **PITR Limitations:** History expires after the configured retention window, and Neon-native branches live inside the same cloud provider account.
- **Off-Platform Logical Backups:** Schedule daily encrypted `pg_dump --format=custom` exports to independent object storage (e.g., S3/GCS with SSE-KMS) with a retention schedule (e.g., 7 daily, 4 weekly, 3 monthly). Remember that `provider_credentials.encrypted_api_key` is only decryptable with the matching `CREDENTIALS_ENCRYPTION_KEY` — back up key material separately in a secrets manager.

### 4.4 Pre-Migration Checklist
1. Confirm `alembic heads` shows a single linear head and matches the release artifact.
2. Record the current production revision (`alembic current`) and UTC timestamp (for PITR targeting).
3. Take a pre-migration snapshot / Neon restore branch (or `pg_dump`) of production.
4. Dry-run `alembic upgrade head` against a staging branch cloned from production and verify `alembic check` reports no drift.
5. Deploy backend release and run `alembic upgrade head` against a direct PostgreSQL URL.

### 4.5 Safe Rollback & Recovery Validation
- **Prefer Forward-Fix Migrations:** Downgrade scripts (`alembic downgrade -1`) can drop columns or tables (for example, downgrading `2843deb9fb11` removes Phase 3 usage/pricing columns and downgrading `a4b8c9d2e1f0` drops `rate_limit_rules`). For destructive schema regressions, restore from the pre-migration Neon PITR branch or logical dump instead of running a destructive downgrade on live data.
- **Post-Recovery Validation Steps:**
  1. Verify `alembic current` matches the expected revision.
  2. Run read-only row-count sanity checks across `users`, `provider_credentials`, `gateway_keys`, `model_pricing`, `budgets`, `rate_limit_rules`, and `usage_logs`.
  3. Confirm `GET /api/v1/health` returns `200 {"status": "ok"}`.
  4. Verify an authenticated read-only call (`GET /api/v1/usage/summary` and `GET /api/v1/pricing`) succeeds without decryption or schema errors.

---

## 5. Gateway Idempotency, Atomic Budget Reservations & Recovery

### 5.1 Idempotency Contract (`POST /api/v1/gateway/chat/completions`)
- **Header & Format:** Optional `Idempotency-Key` header (1–128 chars matching `^[A-Za-z0-9._:/-]+$`; invalid values return **HTTP `400`**). Requests without the header preserve standard non-idempotent execution.
- **Namespace Scoping:** Persisted in `gateway_idempotency_records` with `UNIQUE (gateway_key_id, idempotency_key)` so keys never collide across different gateway keys or users.
- **Payload Hashing:** Deterministic SHA-256 over normalized `{provider, model, messages, max_tokens, temperature, credential_id}` only (never includes credentials, authorization headers, or transport metadata). Reusing a key with a different payload returns **HTTP `409 Conflict`**.
- **Lifecycle & Replay:**
  - `processing`: Active in-flight claim. Concurrent retries return **HTTP `409 Conflict`** (`X-Idempotency-Status: processing`).
  - `completed`: Durably stores `GatewayChatResponse` (no secrets or prompts) and `usage_log_id`. Retries with the same payload return the stored `200` response with `Idempotency-Replayed: true` and `X-Idempotency-Status: completed`.
  - `failed`: Definite non-timeout provider rejection (e.g., `400`, `401`, `429`, `502`). Retries replay the stored error status/message with `Idempotency-Replayed: true` without re-dispatching.
  - `uncertain`: Recorded on `ProviderTimeoutError`, client cancellation/disconnect after dispatch, DB finalization failure after provider success, or lease expiration after `dispatched_at` was set. Retries return **HTTP `409 Conflict`** (`X-Idempotency-Status: uncertain`) and **never automatically redispatch** a potentially billable upstream call.
- **Honest Execution Guarantee:** External AI providers do not support distributed two-phase commit; therefore TokenGuard guarantees **at-most-one upstream dispatch while an idempotency record is active** and **safe replay once a response is durably stored**, rather than claiming impossible end-to-end exactly-once provider execution across network partitions.
- **Retention & Cleanup:** Records expire after `GATEWAY_IDEMPOTENCY_TTL_SECONDS` (default `86400`s) and processing leases expire after `GATEWAY_IDEMPOTENCY_LEASE_SECONDS` (default `120`s). Pre-dispatch crashes (`dispatched_at IS NULL`) can be safely reclaimed; post-dispatch crashes transition to `uncertain`.

### 5.2 Atomic Budget Reservations (`budget_reservations`)
- **Pre-Dispatch Locking:** Before provider dispatch, `reserve_budgets_preflight` locks applicable active `Budget` rows in deterministic `ORDER BY id ASC` using PostgreSQL `SELECT ... FOR UPDATE`, expires stale reservations for the current UTC period (`daily`, `weekly`, `monthly`), verifies `recorded_spend + active_reserved_spend + estimated_cost <= limit_amount` using exact `Decimal` (`Numeric(18, 8)`) arithmetic, inserts `active` `BudgetReservation` rows, and **commits immediately before calling the upstream provider** (no DB transaction or row lock is held open during network I/O).
- **Atomic Settlement:** On provider success, `UsageLog` insertion, `BudgetReservation` transition (`active -> finalized`, guarded by `WHERE status = 'active'`), and `GatewayIdempotencyRecord` completion commit in a **single short DB transaction** — preventing double-counting, duplicate finalization, or late-response overwrites.
- **Release & Crash Recovery:** Definite provider errors, timeouts, and cancellations release active reservations (`active -> released`, guarded by `WHERE status = 'active'`). If a worker crashes with `SIGKILL`, `expires_at` (`BUDGET_RESERVATION_LEASE_SECONDS`, default `180`s) guarantees abandoned reservations expire automatically on the next budget check or via `python -m app.cli reconcile-gateway`.
- **Actual Cost > Estimate:** Because LLM output length is variable when `max_tokens` is omitted (default heuristic: `BUDGET_DEFAULT_ESTIMATED_OUTPUT_TOKENS=64`), actual settled cost can exceed the pre-flight estimate. Actual cost is recorded verbatim in `UsageLog.cost_amount` and `BudgetReservation.actual_amount`, immediately blocking subsequent requests if the hard-stop limit is now reached. Callers requiring tighter pre-flight bounds should pass explicit `max_tokens`.

### 5.3 Redis Dependency & Fallback
- **PostgreSQL Authority:** Both gateway idempotency and budget reservations are **100% PostgreSQL-backed** and do not depend on Redis for correctness.
- **Redis Unavailability:** Rate-limit RPM/TPM counters use Redis (`CACHE_BACKEND=redis`). If Redis is temporarily unreachable, rate-limit checks log a structured `rate_limit_cache_unavailable` warning and fail open so PostgreSQL-enforced budgets and idempotency continue operating without crashing gateway traffic with `500` errors.

---

## 6. Known Limitations & Post-1.0 Roadmap

| Priority | Item | Notes |
| --- | --- | --- |
| **Low / Post-1.0** | **JWT Revocation & Refresh Rotation** | Access tokens carry `jti` but have no server-side denylist or refresh flow; keep `ACCESS_TOKEN_EXPIRE_MINUTES` short (default `60`). |
| **Low / Post-1.0** | **Streaming (SSE) & Ollama Adapter** | Gateway currently supports non-streaming completions across OpenAI, Gemini, Anthropic, and OpenRouter. |
| **Low / Post-1.0** | **Strict Fail-Closed Rate-Limit Mode** | Rate limits currently fail open with warning logs if Redis is unreachable; an optional fail-closed toggle can be added if strict throttling is preferred over availability. |

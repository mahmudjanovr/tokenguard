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
- **Header & Format:** Optional `Idempotency-Key` header (1–128 chars matching `^[A-Za-z0-9._:/-]+$`; invalid values return **HTTP `400`**). Requests without the header preserve standard non-idempotent execution while still tracking `BudgetReservation.dispatched_at`.
- **Namespace Scoping:** Persisted in `gateway_idempotency_records` with `UNIQUE (gateway_key_id, idempotency_key)` so keys never collide across different gateway keys or users.
- **Payload Hashing:** Deterministic SHA-256 over normalized `{provider, model, messages, max_tokens, temperature, credential_id}` only (never includes credentials, authorization headers, or transport metadata). Reusing a key with a different payload returns **HTTP `409 Conflict`**.
- **Lifecycle & Replay:**
  - `processing`: Active in-flight claim. Concurrent retries return **HTTP `409 Conflict`** (`X-Idempotency-Status: processing`). Pre-dispatch rejections (429/402/missing credential) delete the un-dispatched row so clients can retry cleanly.
  - `completed`: Durably stores `GatewayChatResponse` (no secrets, auth headers, or prompts; contains assistant completion text until TTL cleanup) and `usage_log_id`. Retries with the same payload return the stored `200` response with `Idempotency-Replayed: true` and `X-Idempotency-Status: completed`.
  - `failed`: **Definite upstream rejections only** (`400`, `401`, `403`, `404`, `422`, `429`). Retries replay the scrubbed error status/message with `Idempotency-Replayed: true` without re-dispatching.
  - `uncertain`: Recorded on ambiguous post-dispatch outcomes (timeouts, `5xx`, malformed `200` JSON, transport errors, cancellations, finalization DB failures, or lease expiry after `dispatched_at IS NOT NULL`). Retries return **HTTP `409 Conflict`** (`X-Idempotency-Status: uncertain`) and **never automatically redispatch**.
  - `reconciled`: Set when an operator explicitly resolves an `uncertain` request via `reconcile-uncertain`. Retries return **HTTP `409 Conflict`** (`X-Idempotency-Status: reconciled`).
- **Retention & Cleanup:** Resolved terminal records (`completed`, `failed`, `reconciled`) expire after `GATEWAY_IDEMPOTENCY_TTL_SECONDS` (default `86400`s). **Unresolved `uncertain` records are never deleted by ordinary TTL cleanup.**

### 5.2 Atomic Budget Reservations & `uncertain` Lifecycle (`budget_reservations`)
- **Pre-Dispatch Locking & Dispatch Tracking:** Before provider dispatch, `reserve_budgets_preflight` locks applicable active `Budget` rows in deterministic `ORDER BY id ASC` using PostgreSQL `SELECT ... FOR UPDATE`, expires only provably un-dispatched stale reservations (`dispatched_at IS NULL`), marks dispatched stale leases `uncertain`, verifies `recorded_spend + reserved_spend + estimated_cost <= limit_amount` in exact `Decimal` (`Numeric(18, 8)`), and commits. Immediately prior to network I/O, `dispatched_at` is committed on both `GatewayIdempotencyRecord` (when present) and all `BudgetReservation` rows — closing the DB transaction before upstream HTTP calls.
- **Why Dispatched Reservations Never Expire Automatically:** Once `dispatched_at IS NOT NULL`, an upstream provider may have already processed and billed the request. Therefore:
  - `get_budget_reserved_spend` counts **both** unexpired `active` reservations **and every unresolved `uncertain` reservation** (regardless of its former `expires_at`), preventing retries with a new `Idempotency-Key` from bypassing a hard-stop limit.
  - Only provably un-dispatched leases (`dispatched_at IS NULL`) transition to `expired` when `expires_at <= now`.
- **Provider Error Classification:**
  - **Definite rejections (`400`, `401`, `403`, `404`, `422`, `429`):** Release reservation (`active -> released`) and mark idempotency `failed`.
  - **Ambiguous outcomes (`ProviderTimeoutError`, HTTP `5xx`, `ProviderBadResponseError` on `200` malformed JSON, transport errors, `CancelledError`, DB finalization failures):** Transition reservation to `uncertain` (keeping budget held) and mark idempotency `uncertain`.
- **Late Successful Response Settlement:** If a slow provider returns `200 OK` after recovery transitioned the request to `uncertain`, TokenGuard atomically settles `status IN ('active', 'uncertain') -> finalized`, inserts exactly one `UsageLog`, and completes the idempotency record in a single DB transaction. If an operator has already reconciled the reservation (`finalized` or `released`), settlement updates 0 rows, rolls back without inserting a duplicate `UsageLog`, and returns **HTTP `409 Conflict`** (`X-Idempotency-Status: reconciled`).
- **Actual Cost > Estimate:** Because LLM output length is variable when `max_tokens` is omitted (default heuristic: `BUDGET_DEFAULT_ESTIMATED_OUTPUT_TOKENS=64`), actual settled cost can exceed the pre-flight estimate. Actual cost is recorded verbatim in `UsageLog.cost_amount` and `BudgetReservation.actual_amount`, immediately blocking subsequent requests if the hard-stop limit is now reached.

### 5.3 Operator Reconciliation Procedure & Audit Trail
1. **Sweep stale leases (safe for cron / concurrent workers):**
   ```bash
   python -m app.cli reconcile-gateway
   ```
   Expires un-dispatched stale leases (`dispatched_at IS NULL`) and transitions dispatched stale leases (`dispatched_at IS NOT NULL`) to `uncertain` without ever auto-releasing potentially billed capacity.
2. **Discover unresolved `uncertain` requests (strictly read-only, never prints secrets or prompts):**
   ```bash
   python -m app.cli list-uncertain --limit 50 --offset 0
   ```
   Returns deterministic oldest-first JSON with `request_token`, `user_id`, `gateway_key_id`, `reservation_count`, `budget_ids`, `reserved_amount`, `dispatched_at`, and `age_seconds`.
3. **Preview reconciliation impact (`--dry-run`, strictly read-only, zero DB writes):**
   ```bash
   python -m app.cli reconcile-uncertain \
     --request-token <request_token> \
     --outcome finalized \
     --operator ops@example.com \
     --actual-cost 0.55 \
     --currency USD \
     --reason provider_invoice_verified \
     --dry-run
   ```
4. **Apply explicit operator reconciliation:**
   - **Confirmed provider charge (`--outcome finalized`):** Omit `--dry-run`. Validates `actual_cost` strictly as a finite `Decimal` in `[0, 10000000000)` with at most 8 decimal places (rejecting `NaN`, `±Infinity`, negative, overflow, and excessive precision). Inserts or updates **exactly one** `UsageLog` attributed to the original UTC `dispatched_at` timestamp (so daily, weekly, and monthly budgets all include the charge), transitions reservations `uncertain -> finalized` (`reconciled_at=now`), marks any linked idempotency record `reconciled`, and writes an immutable `budget.reservation_reconciled` `AuditLog` entry — all in one atomic transaction.
   - **Confirmed no provider charge (`--outcome released`):** Transitions reservations `uncertain -> released` (`reconciled_at=now`), restores budget capacity, marks any linked idempotency record `reconciled`, and emits an atomic `budget.reservation_reconciled` `AuditLog` entry.
   - **Operator attribution limitation:** `--operator` is required and recorded in `AuditLog` for operational attribution, not cryptographic authentication; restrict CLI access via host/container RBAC.
   - **Concurrency & Lock Ordering:** Both late provider settlement (`proxy.py`) and operator reconciliation (`recovery.py`) lock `budget_reservations` in deterministic `ORDER BY id ASC` (`SELECT ... FOR UPDATE`) before touching `usage_logs`, eliminating AB-BA deadlocks and guaranteeing strictly one winner with at most one `UsageLog` and one `AuditLog`.

### 5.4 USD-Only Pilot Accounting Contract
- **Budgets & Reconciliation Are USD-Only:** In this release, no currency-conversion subsystem is implemented. To prevent silent multi-currency summation errors:
  - `get_budget_spend` filters strictly on `UsageLog.currency == "USD"`.
  - `estimate_request_cost` rejects non-USD `ModelPricing` with `UnsupportedBudgetCurrencyError` (HTTP `400`).
  - `reconcile_uncertain_request` rejects non-USD currencies with `InvalidReconciliationInputError`.
- Multi-currency usage analytics (`/api/v1/usage/summary` `costs_by_currency`) remain separated by currency, but hard-stop budgets and operator reconciliation require USD pricing and USD costs.

### 5.5 Redis Dependency & Fallback
- **PostgreSQL Authority:** Both gateway idempotency and budget reservations are **100% PostgreSQL-backed** and do not depend on Redis for correctness.
- **Redis Unavailability:** Rate-limit RPM/TPM counters use Redis (`CACHE_BACKEND=redis`). If Redis is temporarily unreachable, rate-limit checks log a structured `rate_limit_cache_unavailable` warning and fail open so PostgreSQL-enforced budgets and idempotency continue operating without crashing gateway traffic with `500` errors.

---

## 6. Known Limitations & Post-1.0 Roadmap

| Priority | Item | Notes |
| --- | --- | --- |
| **Low / Post-1.0** | **JWT Revocation & Refresh Rotation** | Access tokens carry `jti` but have no server-side denylist or refresh flow; keep `ACCESS_TOKEN_EXPIRE_MINUTES` short (default `60`). |
| **Low / Post-1.0** | **Streaming (SSE) & Ollama Adapter** | Gateway currently supports non-streaming completions across OpenAI, Gemini, Anthropic, and OpenRouter. |
| **Low / Post-1.0** | **Strict Fail-Closed Rate-Limit Mode** | Rate limits currently fail open with warning logs if Redis is unreachable; an optional fail-closed toggle can be added if strict throttling is preferred over availability. |

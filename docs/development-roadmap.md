# TokenGuard Development Roadmap

## Phase 0 — Project Initialization (Completed)
- [x] Directory structure (`backend/`, `frontend/`, `docs/`)
- [x] Docker Compose for PostgreSQL 16 and Redis 7
- [x] Backend FastAPI + SQLAlchemy + Alembic + Redis skeleton
- [x] Frontend Next.js 15 + React 19 + TypeScript + Tailwind CSS 4 skeleton
- [x] Environment template (`.env.example`), `.gitignore`, `README.md`, architecture & roadmap docs

## Phase 1 — Core Data Model & Security Foundation (Completed)
- [x] Portable SQLAlchemy 2.0 async models & initial Alembic migration (`users`, `gateway_keys`, `provider_credentials`, `model_pricing`, `budgets`, `usage_logs`, `audit_logs`)
- [x] Argon2id password hashing, timing-equalized login, HS256 JWT authentication (`/auth/register`, `/auth/login`, `/auth/me`)
- [x] AES-256-GCM credential encryption/decryption service with strict 32-byte key validation
- [x] Gateway virtual API key generation (`tg_live_*`), SHA-256 hashing, constant-time verification, and revocation (`/gateway-keys`)
- [x] Audit log model & service with recursive secret redaction
- [x] Production configuration guards & security documentation (`docs/security.md`)

## Phase 2 — AI Provider Integrations (Completed)
- [x] `AIProvider` protocol and standardized request/response/usage schemas (`backend/app/modules/providers/base.py`)
- [x] Isolated adapters: OpenAI, Google Gemini (`x-goog-api-key` header auth), Anthropic, OpenRouter
- [x] Normalized provider error handling and upstream secret scrubbing (`http.py`, `exceptions.py`)
- [x] Encrypted provider credential CRUD, rotation, upstream validation, and model catalog sync (`provider_models` migration `6b4df59fab89`)

## Phase 3 — Token Monitoring & Dynamic Pricing Engine (Completed)
- [x] Decimal-exclusive cost calculation with cached-token semantics (`calculator.py`)
- [x] Versioned dynamic model pricing CRUD with admin RBAC (`User.is_admin`), overlap prevention, and PostgreSQL `pg_advisory_xact_lock` concurrency protection (`2843deb9fb11`)
- [x] Idempotent usage recording with immutable `pricing_snapshot` and ownership checks
- [x] User-scoped multi-currency analytics APIs (`/usage`, `/summary`, `/by-provider`, `/by-model`, `/timeline` with explicit UTC bucketing)

## Phase 3.5 — Neon PostgreSQL 18 Runtime Hardening & Live Verification (Completed)
- [x] Runtime Neon/PostgreSQL URL normalization (`normalize_database_url`, `build_async_engine`) in `database.py` and `alembic/env.py`
- [x] Fixed Alembic async transaction commit in isolated PostgreSQL schemas (`connectable.begin()`)
- [x] Verified all migrations, `pg_advisory_xact_lock`, UTC timeline bucketing, and idempotency live on Neon PostgreSQL 18.7 (`docs/phase-3.5-neon-postgres-verification.md`)

## Phase 4 — Rate Limits, Budgets & Central AI Gateway (Completed)
- [x] `RateLimitRule` model + migration (`a4b8c9d2e1f0`), Redis/in-memory UTC minute-window RPM & TPM enforcement, and `/api/v1/rate-limits` CRUD
- [x] UTC `daily`/`weekly`/`monthly` spending budgets, live spend status, soft alerts, hard-stop (`402`) enforcement, and `/api/v1/budgets` CRUD
- [x] Central AI Gateway inference proxy (`POST /api/v1/gateway/chat/completions`) authenticating via `tg_live_*` (`Bearer` or `X-API-Key`), enforcing scopes, rate limits, budgets, server-side decryption, provider dispatch, and automatic usage/error logging

## Phase 5 — Next.js Developer Dashboard UI (Completed)
- [x] `HttpOnly` cookie session auth (`tg_access_token`), `POST /api/v1/auth/logout`, and `UserResponse.is_admin` (zero `localStorage` secret storage)
- [x] Shared typed API client (`src/lib/api.ts`), dark UI design system, `AuthProvider`, responsive `DashboardShell`, `/login` & `/register`, and unit tests
- [x] Overview analytics dashboard (Recharts daily UTC timeline, provider breakdown, model table, live budget health) & Usage Logs explorer (filters, pagination, pricing snapshot inspection)
- [x] Management views: Providers & Models, Gateway Keys (ephemeral one-time raw key display), Rate Limits, Budgets, and Model Pricing (admin-gated)

## Pre-Release Engineering (Completed)
- [x] GitHub Actions CI (Ruff, Mypy, Pytest, TypeScript, ESLint, frontend tests, Next.js production build)
- [x] Complete `.env.example`, expanded `README.md`, and `docs/production-readiness.md`

## Phase 6 — Production Hardening (Completed)
- [x] Auth endpoint per-IP brute-force rate limiting (`/auth/login`, `/auth/register`) with fail-closed production Redis guard
- [x] HTTP security headers middleware (HSTS in production, CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Permissions-Policy`) on both FastAPI and Next.js
- [x] Secure admin bootstrap & idempotent pricing seed CLI (`python -m app.cli`)
- [x] Production multi-stage non-root `Dockerfile`s for `backend/` and `frontend/` with health checks
- [x] Structured JSON request logging & `X-Request-ID` propagation (strictly excluding secrets)

## Post-1.0 Future Extensions (Planned)
- [ ] JWT revocation denylist & refresh-token rotation
- [ ] Streaming (SSE) gateway completions with token accounting
- [ ] Ollama local provider adapter

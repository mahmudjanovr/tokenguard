# TokenGuard Development Roadmap

## Phase 0 — Project Initialization (Current)
- [x] Directory structure (`backend/`, `frontend/`, `docs/`)
- [x] Docker Compose for PostgreSQL 16 and Redis 7
- [x] Backend FastAPI + SQLAlchemy + Alembic + Redis skeleton
- [x] Frontend Next.js + TypeScript + Tailwind CSS + shadcn/ui skeleton
- [x] Environment template (`.env.example`), `.gitignore`, `README.md`, architecture & roadmap docs

## Phase 1 — Core Data Model & Security Foundation (Completed)
- [x] Portable SQLAlchemy 2.0 async models & initial Alembic migration (`users`, `gateway_keys`, `provider_credentials`, `model_pricing`, `budgets`, `usage_logs`, `audit_logs`)
- [x] Argon2id password hashing, JWT authentication (`/auth/register`, `/auth/login`, `/auth/me`)
- [x] AES-256-GCM credential encryption/decryption service with strict 32-byte key validation
- [x] Gateway virtual API key generation, SHA-256 hashing, verification, and revocation (`/gateway-keys`)
- [x] Audit log model & service with automatic secret redaction
- [x] Production configuration guards & security documentation (`docs/security.md`)
- [ ] Dynamic pricing CRUD API & seed/sync mechanism (deferred to Phase 2/3)

## Phase 2 — Central AI Gateway & Provider Adapters
- [ ] Base `ProviderAdapter` contract (chat/completions, streaming, token usage extraction)
- [ ] Concrete adapters: OpenAI, Google Gemini, Anthropic, OpenRouter
- [ ] Gateway proxy endpoint with normalized request/response & usage logging
- [ ] Accurate cost calculation from `model_pricing` table

## Phase 3 — Budget & Rate-Limit Engine
- [ ] Redis-backed RPM & TPM rate limiter
- [ ] Pre-flight budget verification (soft warning headers + hard-stop `402`/`429` enforcement)
- [ ] Spending anomaly & threshold alert events

## Phase 4 — Developer Dashboard UI (Next.js)
- [ ] Dark-first layout, navigation shell, and shared API client
- [ ] Overview dashboard (spend, token volume, request latency, provider breakdown via Recharts)
- [ ] Usage logs explorer with filters (provider, model, key, status, date range)
- [ ] Gateway keys & provider configuration management (masked keys only)
- [ ] Budgets, rate limits, and dynamic model pricing management views

## Phase 5 — Hardening & Future Extensions
- [ ] Ollama local provider adapter
- [ ] Streaming SSE token accounting improvements
- [ ] End-to-end integration tests & production deployment hardening

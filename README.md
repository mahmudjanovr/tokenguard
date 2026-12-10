# TokenGuard

**AI Token Monitoring & Control System** — a modular monolith platform for routing AI API traffic through a Central AI Gateway, tracking exact token consumption, calculating Decimal-accurate costs from dynamic versioned pricing, and enforcing RPM/TPM rate limits and spending budgets.

---

## Key Capabilities

- **Central AI Gateway (`POST /api/v1/gateway/chat/completions`):** Virtual `tg_live_*` API key authentication (`Bearer` or `X-API-Key`), scope verification (`gateway:invoke`), pre-flight rate limits & budgets, server-side credential decryption, latency & error tracking, and idempotent usage logging.
- **Multi-Provider Adapters:** Isolated async adapters for **OpenAI**, **Google Gemini**, **Anthropic**, and **OpenRouter** with normalized usage extraction and secret-scrubbed error handling.
- **Dynamic Versioned Model Pricing:** Stored in PostgreSQL (never hardcoded), Decimal-exclusive cost calculation with cached-token semantics, admin RBAC (`is_admin`), and PostgreSQL `pg_advisory_xact_lock` concurrency safety.
- **Rate Limits & Budgets:** Redis-backed UTC minute-window RPM/TPM throttling (`429` + `Retry-After`) and UTC daily/weekly/monthly spending caps (soft-alert headers + hard-stop `402`).
- **Dark Developer Dashboard (`frontend/`):** Next.js 15 App Router, React 19, TypeScript, Tailwind CSS 4, Recharts, and `HttpOnly` cookie session authentication (zero `localStorage` secret storage).

---

## Architecture Overview

```text
TokenGuard/
├── .github/workflows/ci.yml  # GitHub Actions CI (Ruff, Mypy, Pytest, TSC, ESLint, Next build)
├── backend/                  # FastAPI modular monolith & Central AI Gateway
│   ├── alembic/              # Async migrations (PostgreSQL 16/18, Neon, SQLite dev)
│   ├── app/
│   │   ├── api/v1/           # REST API v1 router aggregation & health check
│   │   ├── core/             # Config guards, Neon-aware async DB, Redis/memory cache, security
│   │   ├── db/               # SQLAlchemy 2.0 ORM models (8 tables)
│   │   └── modules/          # auth, audit, gateway, providers, pricing, usage, rate_limits, budgets
│   └── tests/                # Full pytest suite (incl. live Neon PostgreSQL 18 integration test)
├── frontend/                 # Next.js 15 dark-first developer dashboard
│   ├── src/
│   │   ├── app/              # /, /usage, /providers, /gateway-keys, /rate-limits, /budgets, /pricing, /login, /register
│   │   ├── components/       # UI primitives, AuthProvider, DashboardShell
│   │   ├── lib/              # Cookie-based typed API client & formatters
│   │   └── types/            # Shared TypeScript API contracts
│   └── tests/                # Node 22 native TypeScript unit tests
├── docs/                     # Architecture, roadmap, security, phase & production-readiness reports
├── docker-compose.yml        # Local PostgreSQL 16 + Redis 7
└── .env.example              # Environment variable template (no secrets)
```

---

## Quick Start

### Prerequisites
- Python 3.11+ (3.12 recommended)
- Node.js 22+ & npm
- Docker & Docker Compose *(optional — SQLite + in-memory cache supported in `development`/`testing`)*

### 1. Configure Environment
```bash
cp .env.example .env
```
Generate a 32-byte base64url AES-256-GCM key for `CREDENTIALS_ENCRYPTION_KEY`:
```bash
python3 -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```
And a strong `SECRET_KEY` (>= 32 chars):
```bash
openssl rand -hex 32
```

### 2. Start Infrastructure (PostgreSQL + Redis)
- **With Docker:**
  ```bash
  docker compose up -d
  ```
- **With Neon PostgreSQL:** Set `DATABASE_URL` in `.env` to your Neon connection string (`postgresql://...?sslmode=require&channel_binding=require`). TokenGuard automatically normalizes it for `asyncpg` and SSL.
- **Docker-free local dev (`development` only):** Uncomment `DATABASE_URL=sqlite+aiosqlite:///./tokenguard_dev.db` and `CACHE_BACKEND=memory` in `.env`.

### 3. Run Database Migrations & Backend
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```
Health check: `http://localhost:8000/api/v1/health`

### 4. Start Frontend Dashboard
```bash
cd frontend
npm ci
npm run dev
```
Dashboard URL: `http://localhost:3000`

### 5. Bootstrap First Admin & Seed Model Pricing (CLI)
```bash
cd backend
TOKENGUARD_ADMIN_PASSWORD='your-strong-12-char-password' \
  python -m app.cli bootstrap-admin --email admin@example.com --full-name "Platform Admin"

python -m app.cli seed-pricing \
  --file seeds/pricing.example.json \
  --actor-email admin@example.com
```
*(Or omit `TOKENGUARD_ADMIN_PASSWORD` to enter the password interactively via `getpass`.)*

### 6. Production Docker Images
```bash
# Backend (non-root uid 1001, port 8000, healthcheck /api/v1/health)
docker build -t tokenguard-backend:latest backend/

# Frontend (Next.js standalone, non-root uid 1001, port 3000, healthcheck /login)
docker build --build-arg NEXT_PUBLIC_API_BASE_URL=https://api.example.com/api/v1 \
  -t tokenguard-frontend:latest frontend/
```

> **Production Cookie & CSRF Requirement:** Browser sessions use `HttpOnly`, `SameSite=Lax`, `Secure` cookies paired with `Origin` + `X-Requested-With: XMLHttpRequest` CSRF validation. Deploy the frontend and backend under the **same origin** (recommended reverse proxy) or the **same registrable domain** (e.g., `app.example.com` + `api.example.com`) over HTTPS. See [`docs/production-readiness.md`](docs/production-readiness.md) for a reverse-proxy example.

---

## Using the Central AI Gateway

1. Register and sign in at `http://localhost:3000`.
2. Add an encrypted upstream provider API key on **Providers & Models** (`/providers`).
3. Issue a virtual gateway key (`tg_live_...`) on **Gateway Keys** (`/gateway-keys`).
4. Call the gateway proxy from any client or script:

```bash
curl -X POST http://localhost:8000/api/v1/gateway/chat/completions \
  -H "Authorization: Bearer tg_live_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: req-001" \
  -d '{
    "provider": "openai",
    "model": "gpt-4o-mini",
    "messages": [{"role": "user", "content": "Hello from TokenGuard!"}]
  }'
```

#### Idempotency & Atomic Budget Reservations
- **`Idempotency-Key` header (optional):** 1–128 characters (`[A-Za-z0-9._:/-]+`), strictly scoped per virtual gateway key (`gateway_key_id`).
  - Replaying the same key + payload after completion returns the stored response with `Idempotency-Replayed: true` and `X-Idempotency-Status: completed` without re-invoking the upstream provider.
  - Reusing a key with a different payload, while a prior request is `processing`, or after an `uncertain` / `reconciled` outcome returns **HTTP `409 Conflict`** with `X-Idempotency-Status`.
- **Atomic Budget Reservations & Post-Dispatch Integrity:** Before upstream dispatch, TokenGuard reserves estimated `Decimal` spend in PostgreSQL (`SELECT ... FOR UPDATE`), commits `dispatched_at` before network I/O, and atomically finalizes actual usage on success. Ambiguous post-dispatch outcomes (timeouts, `5xx`, malformed `200` JSON, transport errors, cancellations, or worker crashes after dispatch) transition reservations to `uncertain` so reserved capacity **stays counted against hard-stop budgets** until settled by a late `200 OK` or explicit operator reconciliation.
- **Operational Reconciliation CLI (USD-only pilot accounting contract):**
  - Sweep expired leases: `python -m app.cli reconcile-gateway`
  - Discover unresolved uncertain requests (read-only): `python -m app.cli list-uncertain --limit 50`
  - Preview reconciliation (strictly read-only): `python -m app.cli reconcile-uncertain --request-token <token> --outcome finalized --operator ops@example.com --actual-cost 0.55 --currency USD --dry-run`
  - Apply reconciliation (emits atomic `AuditLog`): omit `--dry-run` (or use `--outcome released` when confirmed not charged).

---

## API Surface (`/api/v1`)

| Group | Endpoints |
| --- | --- |
| **Auth** | `POST /auth/register`, `POST /auth/login` (sets `HttpOnly` cookie + returns JWT), `POST /auth/logout`, `GET /auth/me` |
| **Gateway Proxy** | `POST /gateway/chat/completions` (`Bearer` or `X-API-Key` virtual key) |
| **Gateway Keys** | `GET /gateway-keys`, `POST /gateway-keys`, `POST /gateway-keys/{id}/revoke` |
| **Providers** | `GET/POST /providers/credentials`, `GET/PATCH/DELETE /providers/credentials/{id}`, `POST .../validate`, `POST .../sync-models`, `GET /providers/models` |
| **Rate Limits** | `GET/POST /rate-limits`, `GET/PATCH/DELETE /rate-limits/{id}` |
| **Budgets** | `GET/POST /budgets`, `GET/PATCH/DELETE /budgets/{id}` |
| **Pricing** | `GET /pricing`, `GET /pricing/{provider}/{model_id}`, `POST /pricing` (admin), `PUT /pricing/{id}` (admin) |
| **Usage Analytics** | `GET /usage`, `GET /usage/summary`, `GET /usage/by-provider`, `GET /usage/by-model`, `GET /usage/timeline` |

---

## Verification & Quality Checks

### Backend
```bash
cd backend
ruff check app alembic tests
mypy app
pytest -v
```
*(Set `TEST_POSTGRES_URL` to a dedicated Neon test branch to include the live PostgreSQL 18 integration test.)*

### Frontend
```bash
cd frontend
npm run typecheck
npm run lint
npm test
npm run build
```

---

## Security & Production Documentation
- Security Architecture: [`docs/security.md`](docs/security.md)
- Production Readiness & Deployment Guide: [`docs/production-readiness.md`](docs/production-readiness.md)
- Development Roadmap: [`docs/development-roadmap.md`](docs/development-roadmap.md)

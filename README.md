# TokenGuard

**AI Token Monitoring & Control System** — a personal web platform for monitoring AI API usage, tracking token consumption, calculating costs, and controlling API spending through a central AI gateway.

---

## Architecture Overview

TokenGuard is structured as a **modular monolith** with cleanly separated frontend and backend services:

- **Frontend (`frontend/`)**: Next.js (App Router), TypeScript, Tailwind CSS, shadcn/ui, Recharts.
- **Backend (`backend/`)**: Python, FastAPI, SQLAlchemy (async), Alembic.
- **Infrastructure (`docker-compose.yml`)**: PostgreSQL 16 (persistent relational storage) and Redis 7 (rate limiting, counters, caching).

### Supported & Planned Providers

- OpenAI
- Google Gemini
- Anthropic
- OpenRouter
- Ollama (future local integration)

---

## Project Structure

```text
TokenGuard/
├── backend/                  # FastAPI modular monolith & Central AI Gateway
│   ├── alembic/              # Database migrations
│   ├── app/
│   │   ├── api/v1/           # REST API endpoints
│   │   ├── core/             # Config, database, Redis lifecycle
│   │   └── modules/          # gateway, providers, usage, budgets, rate_limits, pricing
│   ├── tests/
│   ├── alembic.ini
│   ├── pyproject.toml
│   └── requirements.txt
├── frontend/                 # Next.js dark-first dashboard UI
│   ├── src/
│   │   ├── app/              # App Router pages & layouts
│   │   ├── components/ui/    # shadcn/ui components
│   │   ├── lib/              # Utilities & API client helpers
│   │   └── types/            # Shared TypeScript interfaces
│   ├── components.json
│   ├── next.config.ts
│   ├── package.json
│   └── tsconfig.json
├── docs/
│   ├── architecture.md
│   └── development-roadmap.md
├── .env.example
├── .gitignore
├── .gitattributes
├── docker-compose.yml
└── README.md
```

---

## Quick Start (Local Development)

### Prerequisites

- Docker & Docker Compose
- Python 3.11+
- Node.js 20+ & npm
- Git

### 1. Environment Setup

```bash
cp .env.example .env
# Edit .env with your database/redis passwords, encryption key, and server-side provider API keys
```

### 2. Start PostgreSQL & Redis

```bash
docker compose up -d
```

### 3. Start Backend

```bash
cd backend
python -m venv .venv
# On Windows PowerShell: .venv\Scripts\Activate.ps1
# On Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

API health check: `http://localhost:8000/api/v1/health`

### 4. Start Frontend

```bash
cd frontend
npm install
npm run dev
```

Dashboard URL: `http://localhost:3000`

---

## Security Principles

- Upstream provider API keys are **never** exposed to the frontend or returned in API responses.
- Provider credentials stored in the database are encrypted at rest.
- Model pricing is stored and managed dynamically in PostgreSQL (never hardcoded).
- All client AI traffic routes through the Central AI Gateway for pre-flight budget and rate-limit enforcement.

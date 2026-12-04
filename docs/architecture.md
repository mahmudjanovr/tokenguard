# TokenGuard Architecture

## 1. Architectural Style

TokenGuard is designed as a **Modular Monolith** with a clean separation between the **Next.js Frontend** and the **FastAPI Backend**, backed by **PostgreSQL** and **Redis**.

```text
+--------------------+         REST / Gateway API         +----------------------------------+
|  Next.js Frontend  | <--------------------------------> |         FastAPI Backend          |
|  (Dashboard UI)    |                                    |        (Modular Monolith)        |
+--------------------+                                    |                                  |
                                                          |  +----------------------------+  |
+--------------------+       OpenAI-compatible /          |  |     Central AI Gateway     |  |
|  Client Apps /     |       Gateway API Calls            |  +----------------------------+  |
|  Local Scripts     | ---------------------------------> |  | Rate Limit | Budget Engine |  |
+--------------------+                                    |  +----------------------------+  |
                                                          |  |      Provider Adapters     |  |
                                                          |  | OpenAI | Gemini | Anthropic  |  |
                                                          |  | OpenRouter | Ollama (future) |  |
                                                          |  +----------------------------+  |
                                                          +--------+----------------+--------+
                                                                   |                |
                                                          +--------v---+    +-------v--------+
                                                          | PostgreSQL |    |     Redis      |
                                                          | (Storage)  |    | (Rate Limits)  |
                                                          +------------+    +----------------+
```

## 2. Backend Modules (`backend/app/modules/`)

| Module | Responsibility |
| --- | --- |
| `gateway` | Central proxy entrypoint, request normalization, pre-flight policy checks, response telemetry capture |
| `providers` | Uniform adapter interface and concrete implementations for OpenAI, Gemini, Anthropic, OpenRouter, and future Ollama |
| `usage` | Immutable request/token/cost usage ledger, aggregation queries, latency & error tracking |
| `budgets` | Spending caps (daily/monthly/per-provider/per-key), soft alert thresholds, hard-stop enforcement |
| `rate_limits` | Redis-backed sliding-window / token-bucket RPM and TPM enforcement |
| `pricing` | Dynamic model pricing catalog stored in PostgreSQL (never hardcoded in application logic) |

## 3. Security Boundaries

1. **Zero Frontend Key Exposure**: Upstream provider API keys (`OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`) live strictly server-side or encrypted in PostgreSQL using `CREDENTIALS_ENCRYPTION_KEY`.
2. **Gateway Virtual Keys**: Client applications authenticate to TokenGuard using scoped gateway API keys (hashed in storage), never with raw upstream provider keys.
3. **Pre-Flight Enforcement**: Every gateway request passes through rate-limit and budget checks *before* an upstream provider call is dispatched.

## 4. Data & Infrastructure

- **PostgreSQL 16**: Source of truth for gateway keys, encrypted provider configs, dynamic model pricing, budgets, and usage logs. Managed via async SQLAlchemy and Alembic migrations.
- **Redis 7**: Low-latency atomic counters for RPM/TPM rate limiting and short-lived budget/pricing caches.

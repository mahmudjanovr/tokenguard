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

## 3. Known Limitations & Post-1.0 Roadmap

| Priority | Item | Notes |
| --- | --- | --- |
| **Low / Post-1.0** | **JWT Revocation & Refresh Rotation** | Access tokens carry `jti` but have no server-side denylist or refresh flow; keep `ACCESS_TOKEN_EXPIRE_MINUTES` short (default `60`). |
| **Low / Post-1.0** | **Streaming (SSE) & Ollama Adapter** | Gateway currently supports non-streaming completions across OpenAI, Gemini, Anthropic, and OpenRouter. |

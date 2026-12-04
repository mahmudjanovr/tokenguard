# Phase 1.1 — Security Review & Code Audit

**Date:** 2026-12-04  
**Scope:** Line-by-line review of Phase 1 authentication, encryption, gateway API keys, database models, audit logging, and API security.

---

## 1. Findings Summary

| Severity | Finding | Location | Status |
| --- | --- | --- | --- |
| **Critical** | None found | — | — |
| **High** | None found | — | — |
| **Medium** | Audit metadata redaction did not recurse into `list`/`tuple` values (dicts inside lists were unredacted) | `backend/app/modules/audit/service.py` (`_sanitize_metadata`) | **Fixed & Tested** |
| **Low** | Login password verification short-circuited when `user is None`, creating an Argon2id timing side-channel for email enumeration | `backend/app/modules/auth/service.py` (`authenticate_user`) | **Fixed** |
| **Low** | `GatewayKeyCreateRequest.scopes` has no `max_length` or item-level pattern constraint | `backend/app/modules/gateway/schemas.py` (`GatewayKeyCreateRequest`) | **Documented (Accepted for Phase 1)** |

---

## 2. Detailed Verification by Domain

### 2.1 Authentication
- **JWT Algorithm Pinning (`backend/app/core/security.py`):** `_JWT_ALGORITHM = "HS256"` is passed to both `jwt.encode(...)` and `jwt.decode(..., algorithms=[_JWT_ALGORITHM])`, preventing `none` or asymmetric/symmetric algorithm confusion.
- **Expiration & Signature (`backend/app/core/security.py`, `backend/tests/test_security.py`):** `create_access_token` sets `sub`, `iat`, `exp`, and `jti`; `test_jwt_create_verify_and_expiry` verifies valid tokens and rejects tampered and expired tokens with `InvalidTokenError`.
- **Login Timing & Generic Errors (`backend/app/modules/auth/service.py`, `router.py`):** `authenticate_user` now verifies against `_DUMMY_PASSWORD_HASH` when `user is None` to equalize Argon2id timing, and returns `401 Unauthorized` with `"Invalid email or password"`.
- **Duplicate Email Race Handling (`backend/app/modules/auth/service.py`):** `register_user` checks email uniqueness, flushes inside `try ... except IntegrityError: await db.rollback()`, and returns `409 Conflict` (`test_auth_gateway_keys_and_audit_flow`).
- **Protected Endpoints (`backend/app/modules/auth/dependencies.py`):** `get_current_user` rejects missing, non-Bearer, invalid, or expired tokens with `401 Unauthorized` (`test_auth_gateway_keys_and_audit_flow`).

### 2.2 Encryption
- **Nonce & Tag (`backend/app/core/security.py`):** `encrypt_secret` generates a fresh `os.urandom(12)` nonce per call and encrypts with `AESGCM(resolved_key)`; `decrypt_secret` verifies the GCM tag and raises `DecryptionError` on `InvalidTag` (`test_aes256_gcm_encrypt_decrypt_and_tamper_detection`).
- **Key Management (`backend/app/core/config.py`, `security.py`):** `CREDENTIALS_ENCRYPTION_KEY` is loaded only from server-side `Settings`, decoded as base64url, and validated to be exactly 32 bytes. No fallback encryption exists. `test_config.py` verifies `production` rejects missing, placeholder, and wrong-length keys.

### 2.3 Gateway API Keys
- **CSPRNG & Hashing (`backend/app/core/security.py`, `backend/app/modules/gateway/service.py`):** Keys use `secrets.token_urlsafe(32)`, persist only `key_prefix` (16 chars) and `key_hash` (SHA-256 hex), and verify via `hmac.compare_digest` plus `is_active`, `revoked_at is None`, and UTC `expires_at > now`.
- **Exposure & Revocation (`backend/app/modules/gateway/schemas.py`, `router.py`):** `raw_key` is returned once in `GatewayKeyCreateResponse`; `GatewayKeyResponse` on `GET /api/v1/gateway-keys` omits `raw_key` and `key_hash`. Revoked keys fail `verify_gateway_key` (`test_auth_gateway_keys_and_audit_flow`).

### 2.4 Database & Portability
- **Ownership (`backend/app/modules/gateway/service.py`):** `list_gateway_keys` and `revoke_gateway_key` filter by `user_id == current_user.id`. Cross-user isolation (`User B` cannot list or revoke `User A`'s key) is verified in `test_auth_gateway_keys_and_audit_flow`.
- **Types & Constraints (`backend/app/db/models.py`):** Monetary columns (`ModelPricing`, `Budget`, `UsageLog`) use `Numeric(18, 8)` / `Decimal` (verified in `test_models_and_relationships_with_decimal_precision`); timestamps use `DateTime(timezone=True)` with UTC defaults; identifiers use portable `Uuid`.

### 2.5 Audit Logging
- **Redaction (`backend/app/modules/audit/service.py`):** `_sanitize_metadata` + `_sanitize_value` now recursively redact sensitive keys across both nested `dict` and `list`/`tuple` structures (verified in `test_auth_gateway_keys_and_audit_flow`).

### 2.6 API Security
- **Mass Assignment & Error Responses:** `register_user` explicitly constructs `User(email=..., password_hash=..., full_name=...)`; `UserResponse` omits `password_hash`; CORS rejects wildcard `*` with credentials; production disables Swagger/ReDoc/OpenAPI (`backend/app/main.py`).

---

## 3. Verification Results (Post-Fix)
- `pytest -v`: **16 passed**
- `ruff check app alembic tests`: **All checks passed!**
- `mypy app`: **Success: no issues found in 30 source files**

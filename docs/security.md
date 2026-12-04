# TokenGuard Security Architecture & Decisions (Phase 1)

## 1. Password Hashing
- **Algorithm:** Argon2id via `argon2-cffi` (`argon2.PasswordHasher`).
- **Storage:** Only PHC-formatted Argon2id hashes (`users.password_hash`) are stored; `UserResponse` and all API schemas explicitly exclude `password_hash`.

## 2. Credential Encryption at Rest
- **Algorithm:** AES-256-GCM (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`) with a random 96-bit (12-byte) nonce per encryption and a 128-bit authentication tag.
- **Key Management:** `CREDENTIALS_ENCRYPTION_KEY` is loaded strictly from server-side environment configuration (`Settings`), never exposed to the frontend or API responses, and validated to decode to exactly 32 bytes (256 bits).
- **Tamper Detection:** Any modification to the nonce, ciphertext, or authentication tag raises `DecryptionError` (`InvalidTag`).

## 3. Authentication & Access Tokens
- **Tokens:** Signed JWT access tokens (`HS256` via `PyJWT`) with `sub`, `iat`, `exp`, and `jti` claims, verified on protected endpoints via `HTTPBearer` (`get_current_user`).
- **Duplicate Prevention:** Email addresses are normalized (`strip().lower()`) and enforced unique at both the service layer and database level (`ix_users_email`), returning HTTP `409 Conflict` on duplicates.
- **Error Handling:** Login failures return generic `401 Unauthorized` responses without leaking whether an email exists.

## 4. Gateway API Keys
- **Generation:** Cryptographically random keys (`tg_live_<urlsafe_32_bytes>`) generated via `secrets.token_urlsafe(32)`.
- **Storage & Verification:** Raw keys are returned **once** at creation time and are **never** stored in the database. Only the 16-char display `key_prefix` and SHA-256 hex digest (`key_hash`) are persisted; verification uses `hmac.compare_digest` and checks `is_active`, `revoked_at`, and UTC `expires_at`.

## 5. Audit Logging
- `audit_logs` records authentication (`auth.register`, `auth.login.success`, `auth.login.failed`) and key lifecycle (`gateway_key.created`, `gateway_key.revoked`) events.
- `record_audit_event` recursively redacts any metadata keys containing sensitive markers (`password`, `secret`, `token`, `api_key`, `raw_key`, `key_hash`, `encryption_key`, `credential`, `authorization`).

## 6. Production Configuration Guards
- `Settings.validate_production_security` rejects:
  - `sqlite` `DATABASE_URL` or `CACHE_BACKEND="memory"` outside `development`/`testing`.
  - `DEBUG=True`, weak/placeholder `SECRET_KEY` (< 32 chars), or missing/invalid-length `CREDENTIALS_ENCRYPTION_KEY` in `production`.
- OpenAPI/Swagger/ReDoc endpoints are disabled when `APP_ENV == "production"`.

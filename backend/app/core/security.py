"""Core security primitives: Argon2id password hashing, AES-256-GCM encryption, JWT, API keys."""

import base64
import binascii
import hashlib
import hmac
import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

_password_hasher = PasswordHasher()
_AES256_KEY_BYTES = 32
_GCM_NONCE_BYTES = 12
_JWT_ALGORITHM = "HS256"
_GATEWAY_KEY_PREFIX = "tg_live_"


class InvalidTokenError(ValueError):
    """Raised when a JWT access token is invalid, expired, or malformed."""


class DecryptionError(ValueError):
    """Raised when AES-256-GCM decryption fails due to tampering or invalid key/payload."""


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def decode_aes256_key(encoded_key: str) -> bytes:
    """Decode and validate a base64url-encoded 256-bit (32-byte) AES-GCM key."""
    if not encoded_key or encoded_key.startswith("change-me"):
        raise ValueError("CREDENTIALS_ENCRYPTION_KEY is not configured")
    try:
        raw = base64.urlsafe_b64decode(encoded_key.encode("ascii"))
    except (ValueError, binascii.Error) as exc:
        raise ValueError("CREDENTIALS_ENCRYPTION_KEY must be valid base64url") from exc
    if len(raw) != _AES256_KEY_BYTES:
        raise ValueError(
            f"CREDENTIALS_ENCRYPTION_KEY must decode to exactly {_AES256_KEY_BYTES} bytes"
        )
    return raw


def get_encryption_key() -> bytes:
    """Load and validate the server-side AES-256-GCM encryption key from settings."""
    return decode_aes256_key(settings.CREDENTIALS_ENCRYPTION_KEY)


def encrypt_secret(plaintext: str, key: bytes | None = None) -> str:
    """Encrypt a sensitive string using AES-256-GCM with a random 96-bit nonce."""
    resolved_key = key if key is not None else get_encryption_key()
    if len(resolved_key) != _AES256_KEY_BYTES:
        raise ValueError(f"Encryption key must be {_AES256_KEY_BYTES} bytes")
    nonce = os.urandom(_GCM_NONCE_BYTES)
    ciphertext = AESGCM(resolved_key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_secret(token: str, key: bytes | None = None) -> str:
    """Decrypt an AES-256-GCM payload and detect any tampering."""
    resolved_key = key if key is not None else get_encryption_key()
    if len(resolved_key) != _AES256_KEY_BYTES:
        raise ValueError(f"Encryption key must be {_AES256_KEY_BYTES} bytes")
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
    except (ValueError, binascii.Error) as exc:
        raise DecryptionError("Malformed encrypted payload") from exc
    if len(raw) <= _GCM_NONCE_BYTES:
        raise DecryptionError("Encrypted payload is too short")
    nonce = raw[:_GCM_NONCE_BYTES]
    ciphertext = raw[_GCM_NONCE_BYTES:]
    try:
        plaintext_bytes = AESGCM(resolved_key).decrypt(nonce, ciphertext, None)
    except InvalidTag as exc:
        raise DecryptionError("Encrypted payload authentication failed") from exc
    return plaintext_bytes.decode("utf-8")


def create_access_token(
    subject: str,
    expires_delta: timedelta | None = None,
) -> str:
    """Create a signed JWT access token for an authenticated user."""
    now = datetime.now(UTC)
    expire = now + (expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES))
    payload: dict[str, Any] = {
        "sub": subject,
        "iat": now,
        "exp": expire,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=_JWT_ALGORITHM)


def verify_access_token(token: str) -> dict[str, Any]:
    """Verify a JWT access token and return its decoded claims."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[_JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise InvalidTokenError("Invalid or expired access token") from exc
    if not isinstance(payload, dict) or not payload.get("sub"):
        raise InvalidTokenError("Access token missing subject")
    return payload


def generate_gateway_key() -> tuple[str, str, str]:
    """Generate a cryptographically random gateway API key, display prefix, and SHA-256 hash."""
    raw_key = f"{_GATEWAY_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key_prefix = raw_key[:16]
    key_hash = hash_gateway_key(raw_key)
    return raw_key, key_prefix, key_hash


def hash_gateway_key(raw_key: str) -> str:
    """Compute SHA-256 hex digest for a gateway API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def verify_gateway_key_hash(raw_key: str, expected_hash: str) -> bool:
    """Constant-time comparison between a raw gateway key and its stored SHA-256 hash."""
    return hmac.compare_digest(hash_gateway_key(raw_key), expected_hash)

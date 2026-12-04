"""Tests for Argon2id password hashing, AES-256-GCM encryption, JWT, and gateway keys."""

import base64
import os
from datetime import timedelta

import pytest

from app.core.security import (
    DecryptionError,
    InvalidTokenError,
    create_access_token,
    decode_aes256_key,
    decrypt_secret,
    encrypt_secret,
    generate_gateway_key,
    hash_password,
    verify_access_token,
    verify_gateway_key_hash,
    verify_password,
)


def test_argon2_password_hashing_and_verification() -> None:
    """Passwords hash with Argon2id and verify safely."""
    hashed = hash_password("correct-horse-battery-staple")
    assert hashed.startswith("$argon2id$")
    assert verify_password("correct-horse-battery-staple", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("any", "not-a-valid-hash") is False


def test_aes256_gcm_encrypt_decrypt_and_tamper_detection() -> None:
    """AES-256-GCM round-trips secrets and rejects tampered ciphertexts or wrong keys."""
    key = os.urandom(32)
    encoded_key = base64.urlsafe_b64encode(key).decode("ascii")
    assert decode_aes256_key(encoded_key) == key

    ciphertext = encrypt_secret("sk-test-provider-secret-value", key=key)
    assert "sk-test-provider-secret-value" not in ciphertext
    assert decrypt_secret(ciphertext, key=key) == "sk-test-provider-secret-value"

    # Tamper with ciphertext bytes
    raw = bytearray(base64.urlsafe_b64decode(ciphertext.encode("ascii")))
    raw[-1] ^= 0xFF
    tampered = base64.urlsafe_b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(DecryptionError):
        decrypt_secret(tampered, key=key)

    # Wrong key fails authentication tag check
    with pytest.raises(DecryptionError):
        decrypt_secret(ciphertext, key=os.urandom(32))

    # Wrong key length rejected
    with pytest.raises(ValueError, match="32 bytes"):
        decode_aes256_key(base64.urlsafe_b64encode(b"short").decode("ascii"))


def test_jwt_create_verify_and_expiry() -> None:
    """JWT access tokens verify valid subjects and reject expired or tampered tokens."""
    token = create_access_token("user-uuid-123")
    claims = verify_access_token(token)
    assert claims["sub"] == "user-uuid-123"

    tampered = token[:-4] + "aaaa"
    with pytest.raises(InvalidTokenError):
        verify_access_token(tampered)

    expired = create_access_token("user-uuid-123", expires_delta=timedelta(seconds=-5))
    with pytest.raises(InvalidTokenError):
        verify_access_token(expired)


def test_gateway_key_generation_and_hash_verification() -> None:
    """Gateway keys are random, prefixed, and verified via SHA-256 constant-time check."""
    raw1, prefix1, hash1 = generate_gateway_key()
    raw2, _, hash2 = generate_gateway_key()
    assert raw1 != raw2
    assert hash1 != hash2
    assert raw1.startswith("tg_live_")
    assert raw1.startswith(prefix1)
    assert verify_gateway_key_hash(raw1, hash1) is True
    assert verify_gateway_key_hash(raw2, hash1) is False

"""Tests for structured JSON request logging and X-Request-ID propagation."""

import json
import logging
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app


def test_request_id_generation_echo_sanitization_and_secret_free_json_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify X-Request-ID propagation, sanitization, JSON structure, and zero secret leakage."""
    caplog.set_level(logging.INFO, logger="tokenguard.request")

    with TestClient(app) as client:
        # 1. Auto-generated UUID when header omitted
        r1 = client.get("/api/v1/health")
        assert r1.status_code == 200
        generated_id = r1.headers["X-Request-ID"]
        uuid.UUID(generated_id)

        # 2. Valid caller-supplied X-Request-ID is echoed back
        r2 = client.get(
            "/api/v1/health?token=super-secret-query",
            headers={
                "X-Request-ID": "trace-abc-123",
                "Authorization": "Bearer super-secret-jwt-value",
                "X-API-Key": "tg_live_super_secret_key",
            },
        )
        assert r2.status_code == 200
        assert r2.headers["X-Request-ID"] == "trace-abc-123"

        # 3. Malformed X-Request-ID is replaced with a safe UUID
        r3 = client.get("/api/v1/health", headers={"X-Request-ID": "bad id with spaces!"})
        assert r3.status_code == 200
        assert r3.headers["X-Request-ID"] != "bad id with spaces!"
        uuid.UUID(r3.headers["X-Request-ID"])

    records = [rec for rec in caplog.records if rec.name == "tokenguard.request"]
    assert len(records) >= 3

    parsed = [json.loads(rec.getMessage()) for rec in records]
    trace_entry = next(entry for entry in parsed if entry["request_id"] == "trace-abc-123")
    assert trace_entry["event"] == "http.request"
    assert trace_entry["method"] == "GET"
    assert trace_entry["path"] == "/api/v1/health"
    assert trace_entry["status_code"] == 200
    assert isinstance(trace_entry["duration_ms"], (int, float))

    combined_logs = "\n".join(rec.getMessage() for rec in records)
    assert "super-secret-jwt-value" not in combined_logs
    assert "tg_live_super_secret_key" not in combined_logs
    assert "super-secret-query" not in combined_logs

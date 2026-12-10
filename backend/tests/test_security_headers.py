"""Tests for HTTP security headers middleware on backend API responses."""

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


def test_security_headers_present_in_development() -> None:
    """API responses include baseline security headers without HSTS in development."""
    with TestClient(app) as client:
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert resp.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
        assert (
            resp.headers["Content-Security-Policy"]
            == "default-src 'none'; frame-ancestors 'none'"
        )
        assert "Strict-Transport-Security" not in resp.headers

        # Dev Swagger docs are not broken by default-src 'none'
        docs_resp = client.get("/api/v1/docs")
        assert docs_resp.status_code == 200
        assert "Content-Security-Policy" not in docs_resp.headers


def test_hsts_enabled_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strict-Transport-Security is attached when APP_ENV == 'production'."""
    monkeypatch.setattr(settings, "APP_ENV", "production")
    with TestClient(app) as client:
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        assert (
            resp.headers["Strict-Transport-Security"]
            == "max-age=31536000; includeSubDomains"
        )

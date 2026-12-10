"""Structured JSON request logging for TokenGuard (strictly excludes secrets)."""

import json
import logging
from datetime import UTC, datetime

_REQUEST_LOGGER_NAME = "tokenguard.request"


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure the structured JSON request logger without duplicating handlers."""
    logger = logging.getLogger(_REQUEST_LOGGER_NAME)
    logger.setLevel(level)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger


def log_http_request(
    *,
    request_id: str,
    method: str,
    path: str,
    status_code: int,
    duration_ms: float,
    client_ip: str | None,
) -> None:
    """Emit a single JSON log line for an HTTP request without headers, query, or body."""
    logger = logging.getLogger(_REQUEST_LOGGER_NAME)
    payload = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event": "http.request",
        "request_id": request_id,
        "method": method,
        "path": path,
        "status_code": status_code,
        "duration_ms": round(duration_ms, 2),
        "client_ip": client_ip,
    }
    logger.info(json.dumps(payload, separators=(",", ":")))

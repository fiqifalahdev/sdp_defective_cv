"""Structured logging with secret redaction.

Usage::

    from core.config import get_settings
    from core.logging import setup_logging, get_logger, request_id_ctx

    setup_logging(get_settings())
    log = get_logger(__name__)
    request_id_ctx.set("abc-123")
    log.info("camera connected", extra={"event": "camera.connected", "cameraId": "cam-1"})

Every log line is scrubbed for RTSP credentials and common secret patterns, so
a password can never leak through ``logger.info`` or an exception traceback.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from core.config import Settings, get_settings

# Correlation context propagated into every record without passing `extra`.
request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)
camera_id_ctx: ContextVar[str | None] = ContextVar("camera_id", default=None)
capture_id_ctx: ContextVar[str | None] = ContextVar("capture_id", default=None)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # rtsp://user:password@host -> rtsp://user:***@host
    (re.compile(r"(?P<scheme>rtsps?://[^:/@\s]+:)[^@\s]+(?P<rest>@)"), r"\g<scheme>***\g<rest>"),
    # password=..., "token": ..., api-key: ...
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|token|api[_-]?key|secret|authorization)"
            r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;}]+"
        ),
        r"\1\2***",
    ),
)

_STANDARD_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__
) | {"message", "asctime", "taskName", "color_message"}


def redact(text: str) -> str:
    """Mask RTSP credentials and secret-like key/value pairs."""
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class SecretRedactionFilter(logging.Filter):
    """Scrub secrets from the fully formatted record message."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.error":
            record.name = "uvicorn"
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive, never block logging
            return True
        redacted = redact(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def _context_fields() -> dict[str, str]:
    fields: dict[str, str] = {}
    for key, var in (
        ("requestId", request_id_ctx),
        ("cameraId", camera_id_ctx),
        ("captureId", capture_id_ctx),
    ):
        value = var.get()
        if value:
            fields[key] = value
    return fields


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    extras: dict[str, Any] = {}
    for key, value in record.__dict__.items():
        if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
            extras[key] = value
    return extras


class JsonFormatter(logging.Formatter):
    """Render one JSON object per log line with the PRD's required fields."""

    def __init__(self, service: str = "cv-service", version: str = "", env: str = "") -> None:
        super().__init__()
        self.service = service
        self.version = version
        self.env = env

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service": self.service,
            "version": self.version,
            "env": self.env,
        }
        payload.update(_context_fields())
        payload.update(_extra_fields(record))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return redact(json.dumps(payload, default=str, ensure_ascii=False))


class TextFormatter(logging.Formatter):
    """Human-readable line for local development."""

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        fields = {**_context_fields(), **_extra_fields(record)}
        if fields:
            suffix = " ".join(f"{key}={value!r}" for key, value in fields.items())
            base = f"{base} {suffix}"
        return redact(base)


def setup_logging(
    settings: Settings | None = None,
    *,
    stream=None,
    json_output: bool | None = None,
) -> None:
    """Configure the root logger. JSON in staging/production, text otherwise."""
    settings = settings or get_settings()
    if json_output is None:
        json_output = settings.app_env in {"staging", "production"}

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.addFilter(SecretRedactionFilter())
    if json_output:
        handler.setFormatter(
            JsonFormatter(version=settings.service_version, env=settings.app_env)
        )
    else:
        handler.setFormatter(
            TextFormatter(
                fmt="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S%z",
            )
        )

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(settings.log_level)
    root.addHandler(handler)

    # Let uvicorn/httpx logs flow through the same redacting handler.
    for name in ("uvicorn", "uvicorn.access", "httpx"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def new_request_id() -> str:
    """Generate and bind a new request ID for the current context."""
    request_id = uuid.uuid4().hex
    request_id_ctx.set(request_id)
    return request_id

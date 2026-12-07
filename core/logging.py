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
import traceback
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
    # Authorization: Bearer <jwt> -> Authorization: Bearer ***
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{8,}=*"), "Bearer ***"),
    # Raw JWT in a URL / exception string -> ***
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{0,}"), "***"),
    # Service-token headers may contain spaces; mask the whole value (bounded),
    # not just the first whitespace-delimited word as the generic pattern does.
    (
        re.compile(
            r"(?i)\b(x-service-token|x-auth-token|jwt-token)"
            r"([\"']?\s*[:=]\s*[\"']?)([^\r\n\"',;}]{1,512})"
        ),
        r"\1\2***",
    ),
    # password=..., "token": ..., api-key: ...
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|token|api[_-]?key|secret|authorization|"
            r"x-service-token|x-auth-token|jwt-token)"
            r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;}]+"
        ),
        r"\1\2***",
    ),
)

_STANDARD_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__
) | {"message", "asctime", "taskName", "color_message"}


def redact(text: str) -> str:
    """Mask RTSP credentials and secret-like key/value pairs (idempotent)."""
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _redact_record_args(args):
    """Redact string log arguments before any formatter can consume them."""
    if isinstance(args, dict):
        return {
            key: redact(value) if isinstance(value, str) else value
            for key, value in args.items()
        }
    if isinstance(args, tuple):
        return tuple(redact(value) if isinstance(value, str) else value for value in args)
    return redact(args) if isinstance(args, str) else args


class RedactingLogRecord(logging.LogRecord):
    """Redact at the record level so every formatter sees safe material.

    Uvicorn's default ``Config.configure_logging()`` re-applies ``dictConfig``,
    replacing the root-filtered handlers with unfiltered ones and setting
    ``uvicorn.access.propagate = False``. Redacting the record protects both
    ``record.getMessage()`` (used by Uvicorn's ``AccessFormatter.format``) and
    ``record.args`` (used directly by its ``formatMessage`` for the request
    line), regardless of which handlers Uvicorn installs.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.args = _redact_record_args(self.args)
        if self.exc_info:
            # Pre-render a redacted traceback. Formatters reuse record.exc_text
            # instead of calling their own formatException, including Uvicorn's.
            self.exc_text = redact("".join(traceback.format_exception(*self.exc_info)))

    def getMessage(self) -> str:
        return redact(super().getMessage())


class RedactingFormatter(logging.Formatter):
    """Defence in depth: also redact exception text produced by formatException."""

    def formatException(self, ei) -> str:
        return redact(super().formatException(ei))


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


class JsonFormatter(RedactingFormatter):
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


class TextFormatter(RedactingFormatter):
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

    # Redact at creation time as well as at the handler: Uvicorn's default
    # logging config replaces handlers and disables propagation at startup.
    logging.setLogRecordFactory(RedactingLogRecord)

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

    # httpx/httpcore emit request/response headers at DEBUG, including both
    # tokens. Keep them at WARNING regardless of the configured LOG_LEVEL.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def new_request_id() -> str:
    """Generate and bind a new request ID for the current context."""
    request_id = uuid.uuid4().hex
    request_id_ctx.set(request_id)
    return request_id

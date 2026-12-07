"""Backend token introspection client for the CV Service.

The backend is the single authority for token validity. Every token-bearing
route asks ``POST {introspection_url}`` whether the presented token is active
and uses only the confirmed nested response envelope to derive the subject.

No token, service token, or backend body is ever logged or stored. A token is
opaque input: the identity comes solely from the response for that exact token.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx

from core.config import Settings
from core.logging import get_logger, redact

log = get_logger("cv_service.introspection")

_TOKEN_SHAPE_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*$")
_TOKEN_MAX_LENGTH = 4096
_CACHE_MAX_ENTRIES = 1024

# Step 5 matrix: these INVALID_RESPONSE reasons are backend/protocol failures,
# not token rejections, so the route contract is 503 / WS 1013 for them.
_UNAVAILABLE_INVALID_REASONS = frozenset({"oversize_response", "redirect_not_followed"})

_EXC_REASON_MAP: dict[str, str] = {
    "ConnectTimeout": "connect_timeout",
    "ReadTimeout": "read_timeout",
    "WriteTimeout": "write_timeout",
    "PoolTimeout": "pool_timeout",
    "TimeoutError": "timeout",
    "ConnectError": "connect_error",
    "ReadError": "read_error",
    "WriteError": "write_error",
    "RemoteProtocolError": "remote_protocol_error",
    "HTTPError": "http_error",
    "OSError": "network_error",
}


class IntrospectionOutcome(StrEnum):
    ALLOWED = "allowed"
    REJECTED = "rejected"              # backend says the token is invalid/revoked/expired
    UNAVAILABLE = "unavailable"        # timeout, connection error, 5xx, 429, concurrency saturated
    INVALID_RESPONSE = "invalid_response"  # 200 with wrong shape/oversize/non-JSON
    CONFIG_ERROR = "config_error"      # e.g. 404/400 from a wrong path


@dataclass(frozen=True)
class IntrospectionDecision:
    outcome: IntrospectionOutcome
    subject: str | None
    reason: str          # short code, log-only
    backend_status: int | None

    @property
    def is_unavailable(self) -> bool:
        """True when the failure is a backend/protocol problem, not a bad token.

        Keeps the outcome and reason codes unchanged (the U13/U18 decision
        assertions still see INVALID_RESPONSE) while letting HTTP and WS agree
        on which failures surface as 503 / 1013.
        """
        if self.outcome in (IntrospectionOutcome.UNAVAILABLE, IntrospectionOutcome.CONFIG_ERROR):
            return True
        return (
            self.outcome is IntrospectionOutcome.INVALID_RESPONSE
            and self.reason in _UNAVAILABLE_INVALID_REASONS
        )


# Explicit response matrix. Statuses absent from this table are handled by
# range checks in ``_status_outcome`` (never by implicit truthiness).
_STATUS_OUTCOMES: dict[int, IntrospectionOutcome] = {
    401: IntrospectionOutcome.REJECTED,
    403: IntrospectionOutcome.REJECTED,
    400: IntrospectionOutcome.CONFIG_ERROR,
    404: IntrospectionOutcome.CONFIG_ERROR,
    405: IntrospectionOutcome.CONFIG_ERROR,
    409: IntrospectionOutcome.CONFIG_ERROR,
    422: IntrospectionOutcome.CONFIG_ERROR,
}


def _token_is_well_formed(token: str) -> bool:
    """Cheap local shape check: zero outbound calls for obvious garbage."""
    if not token or len(token) > _TOKEN_MAX_LENGTH:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
        return False
    return _TOKEN_SHAPE_RE.fullmatch(token) is not None


def _status_outcome(status: int) -> tuple[IntrospectionOutcome, str]:
    """Map a non-200 HTTP status to an outcome and a short reason code."""
    if status in _STATUS_OUTCOMES:
        outcome = _STATUS_OUTCOMES[status]
        return outcome, "backend_rejected" if outcome is IntrospectionOutcome.REJECTED else "config_error"
    if status == 429 or 500 <= status <= 599:
        return IntrospectionOutcome.UNAVAILABLE, "backend_unavailable"
    if 300 <= status <= 399:
        return IntrospectionOutcome.INVALID_RESPONSE, "redirect_not_followed"
    return IntrospectionOutcome.INVALID_RESPONSE, "unexpected_status"


class TokenIntrospector:
    """One reusable HTTP client plus one authorisation decision function."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._url = settings.introspection_url
        self._service_token = settings.introspection_service_token.get_secret_value()
        self._timeout = settings.introspection_timeout_seconds
        self._max_bytes = settings.introspection_max_response_bytes
        self._cache_ttl = settings.introspection_cache_ttl_seconds
        self._semaphore = asyncio.Semaphore(settings.introspection_max_concurrency)
        self._cache: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._owns_client = client is None
        if client is not None:
            self._client: httpx.AsyncClient | None = client
        else:
            try:
                self._client = httpx.AsyncClient(
                    timeout=httpx.Timeout(settings.introspection_timeout_seconds),
                    limits=httpx.Limits(
                        max_connections=settings.introspection_max_concurrency,
                        max_keepalive_connections=8,
                    ),
                    follow_redirects=False,
                    trust_env=False,
                    headers={"Accept": "application/json"},
                )
            except Exception as exc:
                # Health endpoints must still start; requests then fail closed.
                log.error(
                    "introspection client construction failed",
                    extra={
                        "event": "auth.introspect.config_error",
                        "reason": "client_construction_error",
                        "backendStatus": None,
                        "detail": redact(str(exc)),
                    },
                )
                self._client = None

    async def introspect(self, token: str) -> IntrospectionDecision:
        """Return a decision for ``token``; never raise on backend failure."""
        if not _token_is_well_formed(token):
            return self._finish(None, IntrospectionOutcome.REJECTED, "malformed_token", None)

        key = hashlib.sha256(token.encode("utf-8")).hexdigest()
        if self._cache_ttl > 0:
            hit = self._cache.get(key)
            if hit is not None:
                subject, expires_at = hit
                if expires_at > time.monotonic():
                    self._cache.move_to_end(key)
                    return self._finish(
                        key, IntrospectionOutcome.ALLOWED, "cache_hit", 200, subject
                    )
                self._cache.pop(key, None)

        if self._client is None:
            return self._finish(None, IntrospectionOutcome.UNAVAILABLE, "client_unavailable", None)

        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self._timeout)
        except (TimeoutError, asyncio.CancelledError) as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            return self._finish(
                key, IntrospectionOutcome.UNAVAILABLE, "semaphore_timeout", None
            )

        try:
            return await self._call_backend(token, key)
        finally:
            self._semaphore.release()

    async def _call_backend(self, token: str, key: str) -> IntrospectionDecision:
        headers = {
            "X-Service-Token": self._service_token,
            "JWT-Token": f"Bearer {token}",
            "Accept": "application/json",
        }
        try:
            assert self._client is not None  # guarded by introspect()
            async with self._client.stream("POST", self._url, headers=headers) as response:
                status = response.status_code
                if status != 200:
                    outcome, reason = _status_outcome(status)
                    return self._finish(key, outcome, reason, status)

                content_length = response.headers.get("content-length")
                if content_length is not None:
                    try:
                        if int(content_length) > self._max_bytes:
                            return self._finish(
                                key, IntrospectionOutcome.INVALID_RESPONSE, "oversize_response", status
                            )
                    except ValueError:
                        pass

                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type and content_type != "application/json":
                    return self._finish(
                        key, IntrospectionOutcome.INVALID_RESPONSE, "content_type_not_json", status
                    )

                # Bounded read: stop at the cap instead of buffering the body.
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > self._max_bytes:
                        return self._finish(
                            key, IntrospectionOutcome.INVALID_RESPONSE, "oversize_response", status
                        )
                    chunks.append(chunk)
                body = b"".join(chunks)
        except Exception as exc:
            reason = _EXC_REASON_MAP.get(type(exc).__name__, "exception")
            # Detail at DEBUG only, through the redacting logger. Never exc.args.
            log.debug(
                "introspection transport error",
                extra={
                    "event": "auth.introspect.client_error",
                    "reason": reason,
                    "backendStatus": None,
                    "detail": redact(str(exc)),
                },
            )
            return self._finish(key, IntrospectionOutcome.UNAVAILABLE, reason, None)

        return self._parse_success(body, key)

    def _parse_success(self, body: bytes, key: str) -> IntrospectionDecision:
        """Accept only the confirmed nested envelope for an active token."""
        try:
            payload: Any = json.loads(body)
        except (UnicodeDecodeError, ValueError):
            return self._finish(
                key, IntrospectionOutcome.INVALID_RESPONSE, "invalid_json", 200
            )
        if not isinstance(payload, dict):
            return self._finish(
                key, IntrospectionOutcome.INVALID_RESPONSE, "body_not_object", 200
            )
        if payload.get("success") is not True:
            return self._finish(
                key, IntrospectionOutcome.INVALID_RESPONSE, "success_not_true", 200
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            return self._finish(
                key, IntrospectionOutcome.INVALID_RESPONSE, "data_not_object", 200
            )
        if data.get("active") is not True:
            return self._finish(
                key, IntrospectionOutcome.INVALID_RESPONSE, "data_active_not_true", 200
            )
        subject = data.get("sub")
        if not isinstance(subject, str) or not subject:
            return self._finish(
                key, IntrospectionOutcome.INVALID_RESPONSE, "data_sub_invalid", 200
            )
        return self._finish(key, IntrospectionOutcome.ALLOWED, "allowed", 200, subject)

    def _finish(
        self,
        key: str | None,
        outcome: IntrospectionOutcome,
        reason: str,
        backend_status: int | None,
        subject: str | None = None,
    ) -> IntrospectionDecision:
        """Log one outcome line, maintain the cache, and return the decision."""
        if outcome is IntrospectionOutcome.REJECTED and key is not None:
            self._cache.pop(key, None)
        if outcome is IntrospectionOutcome.ALLOWED and key is not None and self._cache_ttl > 0:
            self._cache[key] = (subject or "", time.monotonic() + self._cache_ttl)  # type: ignore[arg-type]
            self._cache.move_to_end(key)
            while len(self._cache) > _CACHE_MAX_ENTRIES:
                self._cache.popitem(last=False)

        level = {
            IntrospectionOutcome.ALLOWED: logging.INFO,
            IntrospectionOutcome.REJECTED: logging.WARNING,
            IntrospectionOutcome.INVALID_RESPONSE: logging.WARNING,
            IntrospectionOutcome.UNAVAILABLE: logging.WARNING,
            IntrospectionOutcome.CONFIG_ERROR: logging.ERROR,
        }[outcome]
        log.log(
            level,
            "token introspection",
            extra={
                "event": f"auth.introspect.{outcome.value}",
                "reason": reason,
                "backendStatus": backend_status,
            },
        )
        return IntrospectionDecision(outcome, subject, reason, backend_status)

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None


_introspector: TokenIntrospector | None = None


def get_introspector() -> TokenIntrospector:
    if _introspector is None:
        raise RuntimeError("token introspector is not configured")
    return _introspector


def set_introspector(value: TokenIntrospector | None) -> None:
    global _introspector
    _introspector = value

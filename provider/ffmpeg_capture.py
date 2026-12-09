"""Trigger-driven frame capture writer (R03).

This module writes capture JPEGs and sidecars using atomic file replacement.
Every capture starts with a submitted trigger. The camera session handles the
stream, detection, and markings.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path

import cv2
import numpy as np

from core.frame import FramePacket
from core.logging import get_logger, redact
from provider.capture_email import CaptureEmailNotifier

_CAMERA_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_MIB = 1024 * 1024
_SIDECAR_KEYS = frozenset({
    "cameraId", "view", "capturedAt", "frameSeq", "streamEpoch", "monotonicNs",
    "frameToken", "trigger", "defects", "calibration", "pairing", "service",
    "writeDurationMs",
})


class CaptureStatus(StrEnum):
    SUBMITTED = "submitted"
    COOLDOWN = "cooldown"
    DUPLICATE = "duplicate"
    RATE_LIMITED = "rate_limited"
    QUEUE_FULL = "queue_full"
    SAVED = "saved"
    FAILED = "failed"
    TIMEOUT = "timeout"
    NO_FRAME = "no_frame"
    DISABLED = "disabled"


@dataclass
class CaptureOutcome:
    status: CaptureStatus
    capture_id: str | None = None
    relative_key: str | None = None
    reason: str | None = None


@dataclass
class _CaptureItem:
    jpeg: bytes
    metadata: dict
    automatic: bool
    done: threading.Event = field(default_factory=threading.Event)
    outcome: CaptureOutcome | None = None


def encode_jpeg(bgr, quality: int) -> bytes | None:
    """Encode a BGR image as JPEG."""
    ok, buffer = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok or buffer is None or buffer.size == 0:
        return None
    return buffer.tobytes()


class FrameCaptureWriter:
    """Per-camera bounded, cooldown-gated, atomic capture worker."""

    def __init__(
        self,
        camera_id: str,
        view: str,
        storage_root: str | Path,
        *,
        jpeg_quality: int = 90,
        cooldown_seconds: float = 5.0,
        queue_max: int = 4,
        min_free_mb: int = 256,
        rate_limit_per_minute: int = 30,
        service_version: str = "0.1.0",
        enabled: bool = True,
        email_notifier: CaptureEmailNotifier | None = None,
    ) -> None:
        if not _CAMERA_ID_RE.fullmatch(camera_id):
            raise ValueError("camera id contains disallowed characters")
        if view not in ("top", "bottom"):
            raise ValueError("view must be top or bottom")
        self.camera_id = camera_id
        self.view = view
        self.storage_root = Path(storage_root)
        self.jpeg_quality = jpeg_quality
        self.cooldown_seconds = cooldown_seconds
        self.queue_max = queue_max
        self.min_free_mb = min_free_mb
        self.rate_limit_per_minute = rate_limit_per_minute
        self.service_version = service_version
        self.enabled = enabled
        self._email_notifier = email_notifier

        self._log = get_logger("capture_writer")
        self._queue: queue.Queue[_CaptureItem] = queue.Queue(maxsize=queue_max)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._seen: deque[tuple[int, int]] = deque(maxlen=queue_max * 4)
        self._seen_set: set[tuple[int, int]] = set()
        self._pending: dict[str, _CaptureItem] = {}
        self._manual_results: deque[tuple[str, CaptureOutcome]] = deque(maxlen=64)
        self._manual_times: deque[float] = deque()
        self._last_enqueued_mono: float | None = None
        self._last_disk_log = 0.0
        self._counters = {
            "triggersTotal": 0,
            "written": 0,
            "suppressedCooldown": 0,
            "suppressedDuplicate": 0,
            "droppedQueueFull": 0,
            "droppedShutdown": 0,
            "failed": 0,
            "rateLimited": 0,
            "sidecarsFailed": 0,
        }
        self._last_capture_at: str | None = None
        self._last_capture_error: str | None = None

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name=f"capture-{self.camera_id}", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=10.0)
            self._thread = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- trigger gates (single place for auto and manual) ---------------------
    def _dedup_key(self, metadata: dict) -> tuple[int, int] | None:
        epoch, seq = metadata.get("streamEpoch"), metadata.get("frameSeq")
        if not isinstance(epoch, int) or not isinstance(seq, int):
            return None
        return epoch, seq

    def submit(self, jpeg_bytes: bytes, metadata: dict, *, automatic: bool = True) -> CaptureOutcome:
        """Non-blocking submit. Gate decisions are counted, never silent."""
        if not self.enabled:
            return CaptureOutcome(CaptureStatus.DISABLED, reason="capture_disabled")
        if not jpeg_bytes:
            return CaptureOutcome(CaptureStatus.FAILED, reason="empty_jpeg")

        with self._lock:
            key = self._dedup_key(metadata)
            if key is not None and key in self._seen_set:
                self._counters["suppressedDuplicate"] += 1
                return CaptureOutcome(CaptureStatus.DUPLICATE, reason="duplicate_frame")

            now = time.monotonic()
            if automatic and self._last_enqueued_mono is not None:
                if now - self._last_enqueued_mono < self.cooldown_seconds:
                    self._counters["suppressedCooldown"] += 1
                    self._counters["triggersTotal"] += 1
                    self._log.info(
                        "capture suppressed",
                        extra={
                            "event": "capture.suppressed",
                            "reason": "cooldown",
                            "frameSeq": metadata.get("frameSeq"),
                            "defectCount": len(metadata.get("defects") or ()),
                        },
                    )
                    return CaptureOutcome(CaptureStatus.COOLDOWN, reason="cooldown")

            if not automatic:
                while self._manual_times and now - self._manual_times[0] >= 60.0:
                    self._manual_times.popleft()
                if len(self._manual_times) >= self.rate_limit_per_minute:
                    self._counters["rateLimited"] += 1
                    self._counters["triggersTotal"] += 1
                    return CaptureOutcome(CaptureStatus.RATE_LIMITED, reason="rate_limited")

            item = _CaptureItem(jpeg_bytes, dict(metadata), automatic)
            token = metadata.get("frameToken")
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                self._counters["droppedQueueFull"] += 1
                self._counters["triggersTotal"] += 1
                self._log.warning(
                    "capture queue full",
                    extra={
                        "event": "capture.dropped",
                        "reason": "queue_full",
                        "frameSeq": metadata.get("frameSeq"),
                        "queueDepth": self._queue.qsize(),
                    },
                )
                return CaptureOutcome(CaptureStatus.QUEUE_FULL, reason="queue_full")

            if isinstance(token, str):
                self._pending[token] = item
            self._counters["triggersTotal"] += 1
            self._last_enqueued_mono = now
            if key is not None:
                self._seen_set.add(key)
                self._seen.append(key)
                if len(self._seen_set) > self._seen.maxlen:
                    self._seen_set.discard(self._seen.popleft())
            if not automatic:
                self._manual_times.append(now)
        return CaptureOutcome(CaptureStatus.SUBMITTED)

    def capture_now(
        self,
        packet: FramePacket | None,
        metadata: dict,
        timeout: float = 2.0,
        *,
        bgr: np.ndarray | None = None,
    ) -> CaptureOutcome:
        """Save a manual capture with the packet's identity, bypassing cooldown."""
        if packet is None:
            return CaptureOutcome(CaptureStatus.NO_FRAME, reason="no_frame")
        jpeg = encode_jpeg(packet.bgr if bgr is None else bgr, self.jpeg_quality)
        if jpeg is None:
            return CaptureOutcome(CaptureStatus.FAILED, reason="encode_failed")
        outcome = self.submit(jpeg, {**packet.to_metadata(), **metadata}, automatic=False)
        if outcome.status is not CaptureStatus.SUBMITTED:
            return outcome
        with self._lock:
            item = self._pending.get(packet.token)
        if item is None:
            with self._lock:
                for token, result in self._manual_results:
                    if token == packet.token:
                        return result
            return CaptureOutcome(CaptureStatus.FAILED, reason="pending_lost")
        if not item.done.wait(timeout=timeout):
            return CaptureOutcome(CaptureStatus.TIMEOUT, reason="manual_timeout")
        return item.outcome or CaptureOutcome(CaptureStatus.FAILED, reason="no_outcome")

    # -- worker ---------------------------------------------------------------
    def _run(self) -> None:
        from core.logging import camera_id_ctx

        camera_id_ctx.set(self.camera_id)
        try:
            while True:
                try:
                    item = self._queue.get(timeout=0.2)
                except queue.Empty:
                    if self._stop_event.is_set():
                        break
                    continue
                try:
                    self._write(item)
                finally:
                    self._queue.task_done()

                if self._stop_event.is_set():
                    while True:
                        try:
                            leftover = self._queue.get_nowait()
                        except queue.Empty:
                            break
                        with self._lock:
                            self._counters["droppedShutdown"] += 1
                        self._log.info(
                            "capture dropped at shutdown",
                            extra={
                                "event": "capture.dropped",
                                "reason": "shutdown",
                                "frameSeq": leftover.metadata.get("frameSeq"),
                            },
                        )
                        self._queue.task_done()
                    break
        finally:
            camera_id_ctx.set(None)

    def _timestamp(self, metadata: dict) -> datetime:
        raw = metadata.get("capturedAt")
        try:
            parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except (TypeError, ValueError):
            return datetime.now(timezone.utc)

    def _paths(self, timestamp: datetime, metadata: dict) -> tuple[Path, Path]:
        stamp = timestamp.strftime("%Y%m%dT%H%M%S") + f"{timestamp.microsecond // 1000:03d}Z"
        stem = (
            f"{self.camera_id}_{self.view}_{stamp}"
            f"_f{int(metadata.get('frameSeq', 0)):08d}"
            f"_e{int(metadata.get('streamEpoch', 0))}"
        )
        directory = self.storage_root / self.camera_id / timestamp.strftime("%Y/%m/%d")
        return directory / f"{stem}.jpg", directory / f"{stem}.json"

    def _atomic_write(self, target: Path, payload: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            prefix=".capture-", suffix=target.suffix, dir=str(target.parent)
        )
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
        except OSError:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    def _disk_available(self) -> bool:
        try:
            free = shutil.disk_usage(str(self.storage_root)).free
        except OSError:
            return True  # unknown filesystem: let the write surface the error
        return free >= self.min_free_mb * _MIB

    def _finish(self, item: _CaptureItem, outcome: CaptureOutcome) -> None:
        """Publish the terminal outcome to both automatic and manual callers."""
        item.outcome = outcome
        token = item.metadata.get("frameToken")
        with self._lock:
            if isinstance(token, str):
                self._pending.pop(token, None)
                if not item.automatic:
                    self._manual_results.append((token, outcome))
        item.done.set()

    def _fail(self, item: _CaptureItem, reason: str, exc: Exception | None = None) -> None:
        with self._lock:
            self._counters["failed"] += 1
            self._last_capture_error = redact(reason)
        self._log.error(
            "capture failed",
            extra={
                "event": "capture.failed",
                "reason": reason,
                "frameSeq": item.metadata.get("frameSeq"),
                "detail": redact(str(exc))[:200] if exc else None,
            },
        )
        self._finish(item, CaptureOutcome(CaptureStatus.FAILED, reason=reason))

    def _write(self, item: _CaptureItem) -> None:
        started = time.monotonic()
        if not self._disk_available():
            now = time.monotonic()
            if now - self._last_disk_log >= 60.0:  # bounded ERROR frequency
                self._last_disk_log = now
                self._log.error(
                    "insufficient disk space for capture",
                    extra={"event": "capture.disk_guard", "reason": "insufficient_disk_space"},
                )
            self._fail(item, "insufficient_disk_space")
            return

        timestamp = self._timestamp(item.metadata)
        jpeg_path, sidecar_path = self._paths(timestamp, item.metadata)
        try:
            self._atomic_write(jpeg_path, item.jpeg)
        except OSError as exc:
            try:
                self._atomic_write(jpeg_path, item.jpeg)  # exactly one retry
            except OSError as second:
                self._fail(item, "write_failed", second)
                return

        relative_key = str(jpeg_path.relative_to(self.storage_root)).replace("\\", "/")
        capture_id = uuid.uuid4().hex
        sidecar = self._sidecar(item.metadata, capture_id, relative_key)
        sidecar["writeDurationMs"] = round((time.monotonic() - started) * 1000.0, 2)
        try:
            self._atomic_write(sidecar_path, json.dumps(sidecar, ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            with self._lock:
                self._counters["sidecarsFailed"] += 1
            self._log.warning(
                "capture sidecar failed",
                extra={"event": "capture.sidecar_failed", "reason": redact(str(exc))[:200]},
            )

        with self._lock:
            self._counters["written"] += 1
            self._last_capture_at = timestamp.isoformat()
            self._last_capture_error = None
        if self._email_notifier is not None:
            self._email_notifier.enqueue(
                capture_id, relative_key, self.camera_id, timestamp,
                automatic=item.automatic,
                trigger=sidecar.get("trigger", {}),
                defects=sidecar.get("defects", []),
            )
        self._finish(item, CaptureOutcome(
            CaptureStatus.SAVED, capture_id=capture_id, relative_key=relative_key
        ))

    def _sidecar(self, metadata: dict, capture_id: str, relative_key: str) -> dict:
        payload = {key: metadata[key] for key in _SIDECAR_KEYS if key in metadata}
        payload["cameraId"] = self.camera_id
        payload["view"] = self.view
        payload["captureId"] = capture_id
        payload["capturePath"] = relative_key
        payload["pairing"] = None
        payload["service"] = {"version": self.service_version}
        # Whitelist only: never allow an rtsp URL, token or service credential.
        return {key: value for key, value in payload.items() if key in _SIDECAR_KEYS | {
            "captureId", "capturePath"
        }}

    # -- status ---------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            return {
                "enabled": self.enabled,
                "cooldownSeconds": self.cooldown_seconds,
                "queueDepth": self._queue.qsize(),
                "queueMax": self.queue_max,
                "written": self._counters["written"],
                "suppressedCooldown": self._counters["suppressedCooldown"],
                "suppressedDuplicate": self._counters["suppressedDuplicate"],
                "droppedQueueFull": self._counters["droppedQueueFull"],
                "droppedShutdown": self._counters["droppedShutdown"],
                "failed": self._counters["failed"],
                "rateLimited": self._counters["rateLimited"],
                "sidecarsFailed": self._counters["sidecarsFailed"],
                "triggersTotal": self._counters["triggersTotal"],
                "lastCaptureAt": self._last_capture_at,
                "lastCaptureError": self._last_capture_error,
            }

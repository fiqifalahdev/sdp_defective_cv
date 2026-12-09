"""Per-camera configuration and runtime sessions (R03).

One process owns an extensible registry of camera sessions. Each session owns
exactly one reader, one detector and one capture writer; no camera state is
module-global.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import cv2
from fastapi import HTTPException
from pydantic import SecretStr

from core.calibration import Calibration
from core.config import Settings, derive_camera_specs
from core.detection import DetectionResult, build_params
from core.frame import FramePacket
from core.logging import camera_id_ctx, get_logger, redact
from provider.capture_email import CaptureEmailNotifier
from provider.ffmpeg_capture import (
    CaptureOutcome,
    CaptureStatus,
    FrameCaptureWriter,
    encode_jpeg,
)
from provider.fresh_camera_stream import FreshCameraStream
from provider.roi_static_provider import SurfaceDetector

if TYPE_CHECKING:  # pragma: no cover
    pass

_RTSP_CREDENTIALS_RE = re.compile(r"(?P<scheme>rtsps?://[^:/@\s]+:)[^@\s]+(?P<rest>@)")
_FPS_LOG_INTERVAL_SECONDS = 5.0
# k = settings.process_width / ROI_BASE_WIDTH
# self._roi = RoiStaticProvider(
#     x1=round(168 * k),
#     x2=round(911 * k),
#     y1=round(56 * k),
#     y2=round(534 * k),
# )

@dataclass(frozen=True)
class CameraSpec:
    id: str
    view: str
    rtsp_url: SecretStr = field(repr=False)
    process_width: int
    roi: tuple[float, float, float, float]
    calibration: Calibration
    detect_holes: bool = True
    detect_dents: bool = True
    hole_max_mm: float = 12.0
    dent_var_win_mm: float = 7.7
    cooldown_seconds: float = 5.0
    jpeg_quality: int = 90
    preview_fps: int = 10
    max_preview_viewers: int = 5
    show_window: bool = False
    # OpenCV contours run through pixel centres; an N-cell feature spans
    # N-1 centre intervals. Add one pixel of edge support when converting a
    # detected contour to an extent. Fixed here (not env-tunable) so the QA
    # gate cannot be weakened by configuration.
    pixel_support_correction_px: float = 1.0

    @property
    def redacted_rtsp_url(self) -> str:
        """Source with any RTSP password masked; safe for logs."""
        return _RTSP_CREDENTIALS_RE.sub(
            r"\g<scheme>***\g<rest>", self.rtsp_url.get_secret_value()
        )

    @property
    def is_rtsp(self) -> bool:
        return self.rtsp_url.get_secret_value().startswith(("rtsp://", "rtsps://"))

    def roi_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        x1, y1, x2, y2 = self.roi
        return (
            int(round(x1 * width)), int(round(y1 * height)),
            int(round(x2 * width)), int(round(y2 * height)),
        )


class CameraSession:
    """Owns one camera's reader, detector, writer, status and lifecycle."""

    def __init__(
        self,
        spec: CameraSpec,
        settings: Settings,
        detector: SurfaceDetector | None = None,
        writer: FrameCaptureWriter | None = None,
        email_notifier: CaptureEmailNotifier | None = None,
    ) -> None:
        self.spec = spec
        self.settings = settings
        self._log = get_logger("camera_session")
        self._detector = detector or SurfaceDetector(
            build_params(spec, spec.calibration), spec.calibration
        )
        self._writer = writer or FrameCaptureWriter(
            spec.id, spec.view, settings.capture_storage_path,
            jpeg_quality=spec.jpeg_quality,
            cooldown_seconds=spec.cooldown_seconds,
            queue_max=settings.capture_queue_max,
            min_free_mb=settings.capture_min_free_mb,
            rate_limit_per_minute=settings.capture_rate_limit_per_minute,
            service_version=settings.service_version,
            enabled=settings.capture_trigger_enabled,
            email_notifier=email_notifier,
        )

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._frame_lock = threading.Lock()
        self._viewer_lock = threading.Lock()
        self._viewers = 0

        self._status = "disconnected"
        self._error: str | None = None
        self._reconnect_count = 0
        self._stream_epoch = 0
        self._published_frames = 0
        self._last_frame_seq = 0
        self._fps_observed = 0.0
        self._fps_processed = 0.0
        self._dropped_frames = 0
        self._last_frame_at: datetime | None = None
        self._frame_width = 0
        self._frame_height = 0
        self._annotated_frame = None
        self._last_processed: tuple[FramePacket, DetectionResult, tuple[int, int]] | None = None
        self._window_created = False
        self._window_name = f"Camera {spec.id}"
        self._counters = {
            "holesTotal": 0, "dentsTotal": 0, "triggersTotal": 0,
            "calibrationFallbacks": 0,
        }
        self._stream: FreshCameraStream | None = None

    @property
    def detector(self) -> SurfaceDetector:
        return self._detector

    @property
    def writer(self) -> FrameCaptureWriter:
        return self._writer

    @property
    def window_name(self) -> str:
        return self._window_name

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> bool:
        if self.is_running:
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name=f"pipeline-{self.spec.id}", daemon=True
        )
        self._thread.start()
        return True

    def stop(self, timeout: float = 5.0) -> bool:
        if not self.is_running:
            return False
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        self._thread = None
        with self._frame_lock:
            stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
        self._destroy_window()
        return True

    def restart(self) -> None:
        self.stop()
        self.start()

    def _set_state(self, status: str, error: str | None = None) -> None:
        with self._state_lock:
            self._status = status
            self._error = error

    def _run(self) -> None:
        camera_id_ctx.set(self.spec.id)
        retry_delay = self.settings.rtsp_reconnect_initial_seconds
        epoch = 0
        try:
            while not self._stop_event.is_set():
                self._set_state("connecting")
                self._log.info(
                    "opening stream",
                    extra={"event": "camera.connecting", "source": self.spec.redacted_rtsp_url},
                )
                stream = FreshCameraStream(
                    self.spec.rtsp_url.get_secret_value(), stream_epoch=epoch
                )
                if not stream.isOpened():
                    stream.stop()
                    self._set_state("reconnecting", "failed to open stream")
                    self._bump_reconnect(retry_delay)
                    retry_delay = min(
                        retry_delay * 2, self.settings.rtsp_reconnect_max_seconds
                    )
                    continue

                epoch += 1
                retry_delay = self.settings.rtsp_reconnect_initial_seconds
                self._set_state("streaming")
                self._log.info("stream opened", extra={"event": "camera.opened"})
                with self._state_lock:
                    self._stream_epoch = epoch
                self._stream = stream
                stream.start()
                try:
                    self._consume(stream)
                except Exception as exc:
                    self._log.exception("pipeline error", extra={"event": "camera.error"})
                    self._set_state("error", redact(str(exc))[:200])
                finally:
                    stream.stop()
                    with self._frame_lock:
                        if self._stream is stream:
                            self._stream = None
                    self._destroy_window()

                if self._stop_event.is_set():
                    break
                self._set_state("reconnecting", "stream interrupted")
                self._bump_reconnect(retry_delay)
                retry_delay = min(
                    retry_delay * 2, self.settings.rtsp_reconnect_max_seconds
                )
        finally:
            self._set_state("disconnected")
            camera_id_ctx.set(None)
            self._log.info("pipeline stopped", extra={"event": "camera.stopped"})

    def _bump_reconnect(self, retry_delay: float) -> None:
        with self._state_lock:
            self._reconnect_count += 1
        self._log.warning(
            "stream disconnected, reconnecting",
            extra={"event": "camera.disconnected", "retryInSeconds": round(retry_delay, 1)},
        )
        self._stop_event.wait(retry_delay)

    def _destroy_window(self) -> None:
        if self._window_created:
            cv2.destroyWindow(self._window_name)
            self._window_created = False

    # -- frame loop -----------------------------------------------------------
    def _rescale(self, frame):
        original_height, original_width = frame.shape[:2]
        width = self.spec.process_width
        height = max(1, int(original_height * (width / max(1, original_width))))
        return cv2.resize(frame, (width, height))

    def _metadata(self, packet: FramePacket, result: DetectionResult) -> dict:
        return {
            **packet.to_metadata(),
            "cameraId": self.spec.id,
            "view": self.spec.view,
            "trigger": result.trigger_metadata(),
            "defects": [defect.to_metadata() for defect in result.defects],
            "calibration": {
                "mode": self.spec.calibration.mode,
                "degraded": self.spec.calibration.test_only,
                "fallbacks": result.fallbacks,
            },
            "pairing": None,
            "service": {"version": self.settings.service_version},
        }

    def _consume(self, stream: FreshCameraStream) -> None:
        processed = 0
        last_seq = -1
        interval_started = time.monotonic()
        published_at_start = stream.published_count

        while not self._stop_event.is_set():
            packet = stream.latest()
            if packet is None or packet.frame_seq == last_seq:
                time.sleep(0.005)
                continue
            last_seq = packet.frame_seq

            resized = self._rescale(packet.bgr)
            processed_shape = resized.shape[:2]
            result = self._detector.detect(resized)
            annotated = self._detector.render(resized, result)

            with self._frame_lock:
                self._annotated_frame = annotated
                self._last_frame_at = datetime.now(timezone.utc)
                self._frame_height, self._frame_width = annotated.shape[:2]
                self._last_processed = (packet, result, processed_shape)

            with self._state_lock:
                self._last_frame_seq = packet.frame_seq
                self._counters["holesTotal"] += sum(1 for d in result.defects if d.type == "hole")
                self._counters["dentsTotal"] += sum(1 for d in result.defects if d.type == "dent")
                self._counters["calibrationFallbacks"] += result.fallbacks
                if result.triggered:
                    self._counters["triggersTotal"] += 1

            if result.triggered and self.settings.capture_trigger_enabled:
                capture = self._detector.render_capture(packet.bgr, result, processed_shape)
                jpeg = encode_jpeg(capture, self.spec.jpeg_quality)
                if jpeg:
                    self._writer.submit(
                        jpeg, self._metadata(packet, result), automatic=True
                    )

            if self.spec.show_window:
                if not self._window_created:
                    cv2.namedWindow(self._window_name, cv2.WINDOW_NORMAL)
                    self._window_created = True
                cv2.imshow(self._window_name, annotated)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    self._stop_event.set()

            processed += 1
            now = time.monotonic()
            elapsed = now - interval_started
            if elapsed >= _FPS_LOG_INTERVAL_SECONDS:
                published = stream.published_count - published_at_start
                with self._state_lock:
                    self._fps_observed = published / elapsed
                    self._fps_processed = processed / elapsed
                    self._dropped_frames = stream.dropped_count
                self._log.info(
                    "stream statistics",
                    extra={
                        "event": "camera.fps",
                        "fpsObserved": round(published / elapsed, 1),
                        "fpsProcessed": round(processed / elapsed, 1),
                        "droppedFrameCount": stream.dropped_count,
                    },
                )
                processed = 0
                interval_started = now
                published_at_start = stream.published_count

    # -- API-facing helpers ---------------------------------------------------
    def get_frame(self):
        with self._frame_lock:
            return None if self._annotated_frame is None else self._annotated_frame.copy()

    def encode_jpeg(self, quality: int | None = None) -> bytes | None:
        frame = self.get_frame()
        if frame is None:
            return None
        return encode_jpeg(frame, self.spec.jpeg_quality if quality is None else quality)

    def capture_manual(self) -> CaptureOutcome:
        with self._frame_lock:
            latest = self._last_processed
        if latest is None:
            return CaptureOutcome(CaptureStatus.NO_FRAME, reason="no_frame")
        packet, result, processed_shape = latest
        capture = self._detector.render_capture(packet.bgr, result, processed_shape)
        metadata = self._metadata(packet, result)
        metadata["trigger"]["reason"] = "manual"
        metadata["calibration"] = {
            **self.spec.calibration.to_status(),
            "fallbacks": result.fallbacks,
        }
        return self._writer.capture_now(
            packet, metadata, timeout=self.settings.capture_manual_timeout_seconds, bgr=capture
        )

    def snapshot(self) -> dict:
        with self._state_lock:
            state = {
                "cameraId": self.spec.id,
                "view": self.spec.view,
                "connectionStatus": self._status,
                "streamStatus": "streaming" if self._status == "streaming" else self._status,
                "lastFrameAt": self._last_frame_at.isoformat() if self._last_frame_at else None,
                "frameWidth": self._frame_width,
                "frameHeight": self._frame_height,
                "fpsObserved": round(self._fps_observed, 1),
                "fpsProcessed": round(self._fps_processed, 1),
                "droppedFrameCount": self._dropped_frames,
                "streamEpoch": self._stream_epoch,
                "lastFrameSeq": self._last_frame_seq,
                "reconnectCount": self._reconnect_count,
                "error": self._error,
                "calibration": {
                    **self.spec.calibration.to_status(),
                    "fallbacks": self._counters["calibrationFallbacks"],
                },
                "detection": {
                    "holesTotal": self._counters["holesTotal"],
                    "dentsTotal": self._counters["dentsTotal"],
                    "triggersTotal": self._counters["triggersTotal"],
                    "detectHoles": self.spec.detect_holes,
                    "detectDents": self.spec.detect_dents,
                },
                "capture": self._writer.snapshot(),
            }
        return state

    def add_viewer(self) -> int:
        with self._viewer_lock:
            self._viewers += 1
            return self._viewers

    def remove_viewer(self) -> int:
        with self._viewer_lock:
            self._viewers = max(0, self._viewers - 1)
            return self._viewers

    @property
    def viewer_count(self) -> int:
        with self._viewer_lock:
            return self._viewers

    @property
    def viewer_cap(self) -> int:
        return self.spec.max_preview_viewers


class _BrokenSession:
    """Placeholder keeping one bad camera visible without blocking the other."""

    def __init__(self, camera_id: str, view: str, error: str) -> None:
        self._camera_id, self._view, self._error = camera_id, view, error

    def snapshot(self) -> dict:
        return {
            "cameraId": self._camera_id, "view": self._view,
            "connectionStatus": "error", "streamStatus": "error",
            "lastFrameAt": None, "frameWidth": 0, "frameHeight": 0,
            "fpsObserved": 0.0, "fpsProcessed": 0.0, "droppedFrameCount": 0,
            "streamEpoch": 0, "lastFrameSeq": 0, "reconnectCount": 0,
            "error": self._error,
            "calibration": {"mode": "unavailable", "degraded": True},
            "detection": {
                "holesTotal": 0, "dentsTotal": 0, "triggersTotal": 0,
                "detectHoles": None, "detectDents": None,
            },
            "capture": {"enabled": False, "written": 0, "queueDepth": 0},
        }

    def start(self) -> bool:
        return False

    def stop(self) -> bool:
        return False

    def restart(self) -> None:
        return None

    def encode_jpeg(self, quality: int | None = None) -> bytes | None:
        return None

    def capture_manual(self) -> CaptureOutcome:
        return CaptureOutcome(CaptureStatus.FAILED, reason="camera_unavailable")

    def add_viewer(self) -> int:
        return 0

    def remove_viewer(self) -> int:
        return 0

    @property
    def viewer_count(self) -> int:
        return 0

    @property
    def viewer_cap(self) -> int:
        return 0


class CameraManager:
    """Registry with exactly two trial cameras, extensible to N."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._log = get_logger("camera_manager")
        specs = derive_camera_specs(settings)
        self._email_notifier = (
            CaptureEmailNotifier(settings) if settings.capture_email_enabled else None
        )
        self._specs = tuple(specs)
        self._sessions: dict[str, CameraSession | _BrokenSession] = {}
        for spec in specs:
            try:
                self._sessions[spec.id] = CameraSession(
                    spec, settings, email_notifier=self._email_notifier
                )
            except Exception as exc:
                self._log.error(
                    "camera session construction failed",
                    extra={"event": "camera.construction_failed", "reason": redact(str(exc))[:200]},
                )
                self._sessions[spec.id] = _BrokenSession(spec.id, spec.view, "construction_failed")

    @property
    def specs(self) -> tuple[CameraSpec, ...]:
        return self._specs

    def require(self, camera_id: str) -> CameraSession | _BrokenSession:
        session = self._sessions.get(camera_id)
        if session is None:
            # Generic body: the raw id is logged, never reflected to callers.
            self._log.info("unknown camera requested", extra={"event": "camera.not_found"})
            raise HTTPException(status_code=404, detail="camera not found")
        return session

    def snapshots(self) -> list[dict]:
        return [self._sessions[spec.id].snapshot() for spec in self._specs]

    @property
    def service_status(self) -> str:
        snapshots = self.snapshots()
        if snapshots and all(s["connectionStatus"] == "streaming" for s in snapshots):
            return "ready"
        return "degraded"

    def start_all(self) -> None:
        if self._email_notifier is not None:
            self._email_notifier.start()
        for session in self._sessions.values():
            session.start()
            session.writer.start() if isinstance(session, CameraSession) else None

    def stop_all(self) -> None:
        for session in self._sessions.values():
            session.stop()
            if isinstance(session, CameraSession):
                session.writer.stop()
        if self._email_notifier is not None:
            self._email_notifier.stop()

    def viewer_count(self, camera_id: str) -> int:
        return self.require(camera_id).viewer_count

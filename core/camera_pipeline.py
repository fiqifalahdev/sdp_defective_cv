"""Live camera processing pipeline.

`CameraPipeline` owns the RTSP stream, detection, and rendering in a background
thread so the FastAPI event loop stays responsive. It exposes the latest
annotated frame and a status snapshot for HTTP routes.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

import cv2

from core.config import Settings
from core.logging import get_logger
from provider.fresh_camera_stream import FreshCameraStream
from provider.roi_static_provider import RoiStaticProvider
from provider.visualize_provider import VisualizeProvider

WINDOW_NAME = "Camera"
ROI_BASE_WIDTH = 1080
FPS_LOG_INTERVAL_SECONDS = 5.0


class CameraPipeline:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._log = get_logger("camera_pipeline")
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._frame_lock = threading.Lock()

        self._status = "disconnected"
        self._error: str | None = None
        self._reconnect_count = 0
        self._fps = 0.0
        self._last_frame_at: datetime | None = None
        self._frame_width = 0
        self._frame_height = 0
        self._annotated_frame = None
        self._window_created = False

        k = settings.process_width / ROI_BASE_WIDTH
        self._roi = RoiStaticProvider(
            x1=round(168 * k),
            x2=round(911 * k),
            y1=round(56 * k),
            y2=round(534 * k),
        )
        self._viz = VisualizeProvider(offset=(self._roi.x1, self._roi.y1))

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if self.is_running:
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="camera-pipeline", daemon=True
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
        return True

    def restart(self) -> None:
        self.stop()
        self.start()

    def get_frame(self):
        with self._frame_lock:
            if self._annotated_frame is None:
                return None
            return self._annotated_frame.copy()

    def encode_jpeg(self, quality: int | None = None) -> bytes | None:
        frame = self.get_frame()
        if frame is None:
            return None
        quality = self._settings.jpeg_quality if quality is None else quality
        ok, buffer = cv2.imencode(
            ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
        )
        if not ok:
            return None
        return buffer.tobytes()

    def snapshot(self) -> dict:
        with self._state_lock:
            last_frame_at = self._last_frame_at
            return {
                "cameraId": self._settings.camera_id,
                "connectionStatus": self._status,
                "streamStatus": "streaming" if self._status == "streaming" else self._status,
                "lastFrameAt": last_frame_at.isoformat() if last_frame_at else None,
                "frameWidth": self._frame_width,
                "frameHeight": self._frame_height,
                "fpsObserved": round(self._fps, 1),
                "reconnectCount": self._reconnect_count,
                "error": self._error,
            }

    def _set_state(self, status: str, error: str | None = None) -> None:
        with self._state_lock:
            self._status = status
            self._error = error

    def _run(self) -> None:
        retry_delay = self._settings.rtsp_reconnect_initial_seconds
        while not self._stop_event.is_set():
            self._set_state("connecting")
            self._log.info(
                "membuka stream",
                extra={
                    "event": "camera.connecting",
                    "source": self._settings.redacted_camera_url,
                },
            )

            cap = FreshCameraStream(self._settings.camera_rtsp_url)
            if not cap.isOpened():
                cap.release()
                self._set_state("reconnecting", "failed to open stream")
                self._bump_reconnect(retry_delay)
                retry_delay = min(
                    retry_delay * 2, self._settings.rtsp_reconnect_max_seconds
                )
                continue

            retry_delay = self._settings.rtsp_reconnect_initial_seconds
            self._set_state("streaming")
            self._log.info("stream terbuka", extra={"event": "camera.opened"})
            cap.start()

            try:
                self._consume(cap)
            except Exception as exc:
                self._log.exception("pipeline error", extra={"event": "camera.error"})
                self._set_state("error", str(exc))
            finally:
                cap.release()
                self._destroy_window()

            if self._stop_event.is_set():
                break

            self._set_state("reconnecting", "stream interrupted")
            self._bump_reconnect(retry_delay)
            retry_delay = min(
                retry_delay * 2, self._settings.rtsp_reconnect_max_seconds
            )

        self._set_state("disconnected")
        self._log.info("pipeline berhenti", extra={"event": "camera.stopped"})

    def _destroy_window(self) -> None:
        if self._window_created:
            cv2.destroyWindow(WINDOW_NAME)
            self._window_created = False

    def _bump_reconnect(self, retry_delay: float) -> None:
        with self._state_lock:
            self._reconnect_count += 1
        self._log.warning(
            "stream terputus, menyambung ulang",
            extra={
                "event": "camera.disconnected",
                "retryInSeconds": round(retry_delay, 1),
            },
        )
        self._stop_event.wait(retry_delay)

    def _consume(self, cap: FreshCameraStream) -> None:
        frames = 0
        fps_started_at = time.monotonic()

        while not self._stop_event.is_set():
            ok, frame = cap.read()
            if not ok:
                return

            annotated = self._process(frame)
            with self._frame_lock:
                self._annotated_frame = annotated
                self._last_frame_at = datetime.now(timezone.utc)
                self._frame_height, self._frame_width = annotated.shape[:2]

            frames += 1
            now = time.monotonic()
            elapsed = now - fps_started_at
            if elapsed >= FPS_LOG_INTERVAL_SECONDS:
                with self._state_lock:
                    self._fps = frames / elapsed
                self._log.info(
                    "statistik stream",
                    extra={
                        "event": "camera.fps",
                        "fpsObserved": round(frames / elapsed, 1),
                    },
                )
                frames = 0
                fps_started_at = now

            if self._settings.show_window:
                if not self._window_created:
                    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
                    cv2.resizeWindow(WINDOW_NAME, 1280, 800)
                    self._window_created = True
                    self._log.info(
                        "jendela preview dibuka",
                        extra={
                            "event": "camera.window_opened",
                            "frameWidth": self._frame_width,
                            "frameHeight": self._frame_height,
                        },
                    )
                cv2.imshow(WINDOW_NAME, annotated)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    self._stop_event.set()

    def _process(self, frame):
        resized = self._rescale(frame)
        h, w = resized.shape[:2]
        self._roi.x2 = min(self._roi.x2, w)
        self._roi.y2 = min(self._roi.y2, h)

        roi = self._roi.extract_roi(resized)
        flat = self._roi.illuminate(frame=resized, roi=roi)

        holes = (
            self._roi.detect_holes(frame=flat, roi=roi)[0]
            if self._settings.detect_holes
            else []
        )
        if self._settings.detect_dents:
            dents, ignored, _mag, _z, _bw = self._roi.detect_dents(
                frame=flat, roi=roi
            )
        else:
            dents, ignored = [], []

        output = self._roi.render_single_frame(
            frame=resized, illum_roi=flat, mask=roi
        )

        self._viz.bgr = output
        self._viz.offset = (self._roi.x1, self._roi.y1)
        self._viz.mask = roi
        self._viz.holes = holes
        self._viz.dents = dents
        self._viz.ignored = ignored
        return self._viz.annotate()

    def _rescale(self, frame):
        original_height, original_width = frame.shape[:2]
        width = self._settings.process_width
        height = int(original_height * (width / original_width))
        return cv2.resize(frame, (width, height))

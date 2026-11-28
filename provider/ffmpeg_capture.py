import asyncio
import os
import time
import threading
import cv2
import numpy as np

# WAJIB diletakkan SEBELUM import cv2!
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
    "|analyzeduration;1000000|probesize;1000000",
)


class FfmpegCaptureService:
    """
    Separate service module for frame capture during RTSP streaming.

    Purpose: Capture raw frames from RTSP stream while camera is actively streaming.
    Images captured are from raw stream (not pre-processed/calculated frames).

    Key Features:
    - Runs as independent thread during camera streaming
    - Captures frames at configurable FPS interval
    - Saves raw JPEG frames to persistent storage
    - Does NOT apply blackhat/sobel processing (pre-processing done separately in camera_pipeline)
    - Provides capture_frame() API returning raw JPEG bytes
    - Supports start/stop control via internal API
    - Configurable: capture interval, JPEG quality, storage path
    """

    def __init__(
        self,
        rtsp_url: str,
        storage_path: str = "/data/captures",
        jpeg_quality: int = 90,
        capture_fps: int = 1,
    ):
        self.rtsp_url = rtsp_url
        self.storage_path = storage_path
        self.jpeg_quality = jpeg_quality
        self.capture_fps = capture_fps

        # FFmpeg capture options for stable RTSP reading
        self.ffmpeg_options = (
            "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
            "|analyzeduration;1000000|probesize;1000000"
        )

        # State management
        self._cap = None
        self._running = False
        self._thread = None
        self._frame_count = 0
        self._last_capture_time = 0
        self._capture_interval = 1.0 / capture_fps if capture_fps > 0 else 0

        # Ensure storage directory exists
        os.makedirs(storage_path, exist_ok=True)

    def start(self) -> None:
        """Start the capture background thread."""
        if self._running:
            return
        self._running = True
        self._cap = cv2.VideoCapture(
            self.rtsp_url, cv2.CAP_FFMPEG
        )
        self._cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._thread = threading.Thread(target=self._update, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the capture background thread."""
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        self._running = False

    def _update(self) -> None:
        """Background thread: continuously read frames from RTSP stream."""
        while self._running and self._cap is not None and self._cap.isOpened():
            ok, frame = self._cap.read()
            if not ok:
                time.sleep(0.1)
                continue

            # Capture frame at configured FPS interval
            current_time = time.time()
            if current_time - self._last_capture_time >= self._capture_interval:
                self._last_capture_time = current_time
                self._capture_frame(frame)

    def _capture_frame(self, frame: np.ndarray) -> str | None:
        """
        Capture a single frame and save as JPEG to persistent storage.

        Args:
            frame: Raw BGR frame from RTSP stream (not pre-processed)

        Returns:
            Storage key/path of saved JPEG file, or None on failure
        """
        try:
            # Encode frame as JPEG with configured quality
            encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality]
            _, buffer = cv2.imencode(".jpg", frame, encode_param)

            if buffer is None or buffer.size == 0:
                return None

            # Convert to bytes
            jpeg_bytes = buffer.tobytes()

            # Generate filename with timestamp
            timestamp = int(time.time() * 1000)
            filename = f"capture_{self._frame_count:06d}_{timestamp}.jpg"
            filepath = os.path.join(self.storage_path, filename)

            # Save JPEG to persistent storage
            with open(filepath, "wb") as f:
                f.write(jpeg_bytes)

            self._frame_count += 1
            return filepath

        except Exception as exc:
            # Log error but don't crash the service
            print(f"[ffmpeg_capture] capture_frame error: {exc}")
            return None

    def capture_frame(self) -> str | None:
        """
        Public API: Capture a single frame from the streaming RTSP source.

        This method can be called externally to trigger a single capture.
        The returned path points to a raw JPEG saved from the current stream.

        Returns:
            Storage key/path of saved JPEG file, or None if capture failed
        """
        if not self._running or self._cap is None or not self._cap.isOpened():
            return None

        # Read latest frame
        ok, frame = self._cap.read()
        if not ok or frame is None:
            return None

        return self._capture_frame(frame)

    def is_running(self) -> bool:
        """Check if the capture service is currently running."""
        return self._running and self._cap is not None and self._cap.isOpened()

    def get_stats(self) -> dict:
        """Return capture statistics."""
        return {
            "frame_count": self._frame_count,
            "is_running": self._running,
            "capture_fps": self.capture_fps,
            "storage_path": self.storage_path,
            "jpeg_quality": self.jpeg_quality,
        }
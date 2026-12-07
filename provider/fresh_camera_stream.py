"""One RTSP reader: newest-frame-only background reader per camera.

This module is the *only* place that constructs ``cv2.VideoCapture``. The
capture writer never opens a connection; it encodes the packet it is given.
"""

from __future__ import annotations

import threading
import time

import cv2

from core.frame import FramePacket


class FreshCameraStream:
    def __init__(self, url: str, stream_epoch: int = 0, read_poll_seconds: float = 0.01) -> None:
        # Exactly one handle per instance. FFmpeg options are set once in
        # main.py before cv2 is imported, never per instance here.
        self.cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.url = url
        self.stream_epoch = stream_epoch
        self._read_poll_seconds = read_poll_seconds
        self._lock = threading.Lock()
        self._packet: FramePacket | None = None
        self._published_seq = 0
        self._consumed_seq = 0
        self._frame_seq = 0
        self._dropped_count = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def isOpened(self) -> bool:
        return bool(self.cap.isOpened())

    def start(self) -> "FreshCameraStream":
        if self._thread is None or not self._thread.is_alive():
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._update,
                name=f"reader-{self.stream_epoch}",
                daemon=True,
            )
            self._thread.start()
        return self

    def _update(self) -> None:
        while not self._stop_event.is_set():
            ok, frame = self.cap.read()
            if not ok or frame is None:
                time.sleep(self._read_poll_seconds)
                continue
            packet = FramePacket.create(frame, self._frame_seq, self.stream_epoch)
            with self._lock:
                if self._published_seq > self._consumed_seq:
                    self._dropped_count += 1
                self._frame_seq += 1
                self._published_seq = packet.frame_seq
                self._packet = packet
        # Reader thread exits only after stop() sets the event.

    def latest(self) -> FramePacket | None:
        """Return the newest packet; mark it consumed. Never copies ``bgr``."""
        with self._lock:
            packet = self._packet
            if packet is None:
                return None
            self._consumed_seq = packet.frame_seq
            return packet

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count

    @property
    def published_count(self) -> int:
        with self._lock:
            return self._frame_seq

    @property
    def reader_thread(self) -> threading.Thread | None:
        return self._thread

    def stop(self) -> None:
        """Signal, join the reader, then release the handle (in that order)."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self.cap.release()

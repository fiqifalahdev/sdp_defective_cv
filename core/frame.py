"""Immutable frame packet shared by detection, preview and capture."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np


@dataclass(frozen=True)
class FramePacket:
    """One raw frame read from the camera's single RTSP reader.

    ``bgr`` is read-only: annotators must copy it, never mutate it. ``token``
    identifies the exact packet used for a trigger so capture identity can be
    asserted in tests and audited in the sidecar.
    """

    bgr: np.ndarray
    frame_seq: int
    stream_epoch: int
    monotonic_ns: int
    utc_ts: datetime
    token: str

    @classmethod
    def create(
        cls,
        bgr: np.ndarray,
        frame_seq: int,
        stream_epoch: int,
        monotonic_ns: int | None = None,
        utc_ts: datetime | None = None,
    ) -> "FramePacket":
        import time

        packet = cls(
            bgr=bgr,
            frame_seq=frame_seq,
            stream_epoch=stream_epoch,
            monotonic_ns=time.monotonic_ns() if monotonic_ns is None else monotonic_ns,
            utc_ts=datetime.now(timezone.utc) if utc_ts is None else utc_ts,
            token=uuid.uuid4().hex,
        )
        return packet

    def __post_init__(self) -> None:
        self.bgr.setflags(write=False)

    @property
    def monotonic_seconds(self) -> float:
        return self.monotonic_ns / 1_000_000_000.0

    def identity(self) -> tuple[int, int]:
        return self.stream_epoch, self.frame_seq

    def to_metadata(self) -> dict:
        return {
            "capturedAt": self.utc_ts.isoformat().replace("+00:00", "Z"),
            "frameSeq": self.frame_seq,
            "streamEpoch": self.stream_epoch,
            "monotonicNs": self.monotonic_ns,
            "frameToken": self.token,
        }

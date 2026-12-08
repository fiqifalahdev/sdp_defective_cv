"""Millimetre-based detection parameters, measurement and trigger gates.

The physical gates are module constants on purpose: a configuration edit cannot
weaken them. ``HOLE_MIN_DIAMETER_MM`` (0.4 mm) is the hole diameter gate;
``MIN_DEFECT_MM`` (4 mm) is the dent short-extent gate and the reference used by
the candidate shape filters and the reported ``minDefectMm`` threshold;
``DENT_MAX_EXTENT_MM`` (50 mm) is the dent-only cap. ``hole_max_mm`` and the
smoothing parameters are *behaviour* defaults, not QA limits.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from math import ceil, pi
from typing import TYPE_CHECKING

import cv2
import numpy as np

from core.calibration import Calibration

if TYPE_CHECKING:  # avoids a cameras <-> detection cycle at import time
    from core.cameras import CameraSpec

HOLE_MIN_DIAMETER_MM = 0.4
MIN_DEFECT_MM = 4.0
DENT_MAX_EXTENT_MM = 50.0
# cv2.minAreaRect works in float32: a nominal boundary contour measures slightly
# under its exact mm value (e.g. 4.0 mm -> 3.99998 mm at 1.95 px/mm). A 0.001 mm
# tolerance keeps the documented inclusive boundaries stable without changing
# any physical gate.
_MM_EPS = 1e-3
_ASSUMED_HEIGHT_RATIO = 0.75  # 4:3 fallback when process_height is not configured


def next_odd(value: float) -> int:
    result = max(1, int(round(value)))
    return result if result % 2 else result + 1


@dataclass(frozen=True)
class DetectionParams:
    """All detector knobs, derived per camera. No module-level mutable state."""

    process_width: int
    roi: tuple[float, float, float, float]
    roi_s_max: int
    roi_v_min: int
    roi_close_k: int
    roi_erode_px: int
    flat_sigma: float
    flat_downscale: int
    bh_kernel_px: int
    bh_thresh: int
    hole_min_area_px: int
    # Pre-filter floor for black-hat contours (which shrink relative to the
    # physical disk). It tracks the 0.4 mm hole gate so a candidate at the
    # physical minimum can reach the minAreaRect measurement.
    hole_candidate_min_area_px: int
    hole_max_area_px: int
    hole_min_circ: float
    hole_max_aspect: float
    dent_blur: int
    dent_var_win_px: int
    dent_var_thresh: float
    dent_min_area_px: int
    dent_max_area_px: int
    dent_max_aspect: float
    dent_min_score: float
    dent_open_k: int
    dent_close_k: int
    dent_col_min_px: int
    detect_holes: bool
    detect_dents: bool
    hole_min_diameter_mm: float
    hole_max_mm: float
    dent_min_extent_mm: float
    dent_max_extent_mm: float
    dent_var_win_mm: float
    pixel_support_correction_px: float = 1.0

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def fingerprint(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, default=str)


def build_params(spec: "CameraSpec", calibration: Calibration) -> DetectionParams:
    """Derive each camera's pixel parameters from its mm calibration."""
    scale = calibration.px_per_mm
    roi_w = max(1, round((spec.roi[2] - spec.roi[0]) * spec.process_width))
    roi_h = max(
        1, round((spec.roi[3] - spec.roi[1]) * spec.process_width * _ASSUMED_HEIGHT_RATIO)
    )

    hole_min_px = HOLE_MIN_DIAMETER_MM * scale
    dent_min_px = MIN_DEFECT_MM * scale
    hole_max_px = spec.hole_max_mm * scale
    bh_kernel = min(
        next_odd(int(hole_max_px) + 2),
        max(3, min(roi_h, roi_w) - 2),
    )
    if bh_kernel % 2 == 0:
        bh_kernel -= 1

    return DetectionParams(
        process_width=spec.process_width,
        roi=spec.roi,
        roi_s_max=45,
        roi_v_min=140,
        roi_close_k=41,
        roi_erode_px=round(23.0 * scale),
        flat_sigma=round(26.0 * scale),
        flat_downscale=8,
        bh_kernel_px=max(3, bh_kernel),
        bh_thresh=28,
        hole_min_area_px=ceil(pi / 4 * hole_min_px**2),
        hole_candidate_min_area_px=ceil(pi / 4 * hole_min_px**2),
        hole_max_area_px=ceil(pi / 4 * hole_max_px**2),
        hole_min_circ=0.45,
        # Preserve the candidate shape filter (reject hairline folds) while
        # allowing a physically valid 12 mm hole. Kept on the 4 mm reference:
        # this is a segmentation heuristic, not the 0.4 mm diameter gate.
        hole_max_aspect=max(2.5, spec.hole_max_mm / MIN_DEFECT_MM),
        dent_blur=3,
        dent_var_win_px=next_odd(round(spec.dent_var_win_mm * scale)),
        dent_var_thresh=1.6,
        dent_min_area_px=ceil(dent_min_px**2),
        dent_max_area_px=3000,
        # 50 mm / 4 mm is the physical range allowed by the QA gates.
        dent_max_aspect=DENT_MAX_EXTENT_MM / MIN_DEFECT_MM,
        dent_min_score=2.0,
        dent_open_k=next_odd(ceil(2.5 * scale)),
        dent_close_k=next_odd(ceil(5.6 * scale)),
        dent_col_min_px=30,
        detect_holes=spec.detect_holes,
        detect_dents=spec.detect_dents,
        hole_min_diameter_mm=HOLE_MIN_DIAMETER_MM,
        hole_max_mm=spec.hole_max_mm,
        dent_min_extent_mm=MIN_DEFECT_MM,
        dent_max_extent_mm=DENT_MAX_EXTENT_MM,
        dent_var_win_mm=spec.dent_var_win_mm,
        pixel_support_correction_px=spec.pixel_support_correction_px,
    )


@dataclass(frozen=True)
class Defect:
    type: str                    # "hole" | "dent"
    extent_short_mm: float       # minAreaRect short side in mm (minimum diameter/extent)
    extent_long_mm: float        # minAreaRect long side in mm
    equivalent_diameter_mm: float
    zone: str
    px_per_mm: float
    bbox: tuple[int, int, int, int]
    score: float
    angle_deg: float
    area_px: float

    def to_metadata(self) -> dict:
        return {
            "type": self.type,
            "extentShortMm": round(self.extent_short_mm, 3),
            "extentLongMm": round(self.extent_long_mm, 3),
            "equivalentDiameterMm": round(self.equivalent_diameter_mm, 3),
            "zone": self.zone,
            "pxPerMm": self.px_per_mm,
            "bbox": list(self.bbox),
            "score": round(self.score, 3),
        }


@dataclass(frozen=True)
class DetectionResult:
    triggered: bool
    trigger_reason: str          # "" | "hole" | "dent" | "hole+dent"
    defects: tuple[Defect, ...]
    rejected: dict[str, int]
    fallbacks: int
    hole_candidates: int
    dent_candidates: int

    def trigger_metadata(self) -> dict:
        return {
            "reason": self.trigger_reason,
            "thresholds": {
                "minDefectMm": MIN_DEFECT_MM,
                "minHoleDiameterMm": HOLE_MIN_DIAMETER_MM,
                "dentMaxExtentMm": DENT_MAX_EXTENT_MM,
            },
        }


def measure_contour(
    contour: np.ndarray,
    scale_x: float,
    scale_y: float,
    support_correction_px: float = 0.0,
) -> tuple[float, float, float, float]:
    """Return ``(short_mm, long_mm, angle_deg, area_mm2)`` via minAreaRect.

    The rect is converted point-by-point so anisotropic scales are handled
    without approximating a rotated defect with an inflated bounding box.

    ``support_correction_px`` converts centre-to-centre contour extents into
    pixel-cell support edges (an N-cell feature spans N-1 centre intervals).
    It is 0 by default so direct geometric gate tests stay exact; the detector
    passes the fixed per-camera correction for real image candidates.
    """
    rect = cv2.minAreaRect(contour.astype(np.float32))
    points = cv2.boxPoints(rect)
    points_mm = points / np.array([scale_x, scale_y], dtype=np.float32)
    rect_mm = cv2.minAreaRect(points_mm.astype(np.float32))
    (width, height), angle = rect_mm[1], rect_mm[2]
    short, long = sorted((float(width), float(height)))
    if support_correction_px:
        # One pixel of edge support in each axis, converted to mm. Averaging
        # is exact for isotropic scales and within the allowed 5% anisotropy.
        correction_mm = support_correction_px * 0.5 * (1.0 / scale_x + 1.0 / scale_y)
        short += correction_mm
        long += correction_mm
    return short, long, float(angle), float(cv2.contourArea(points_mm.astype(np.float32)))


def hole_reject_reason(
    diameter_mm: float, area_px: float, params: DetectionParams
) -> str | None:
    """Hole gate: only the 0.4 mm minimum applies; no 50 mm cap here."""
    if diameter_mm < HOLE_MIN_DIAMETER_MM - _MM_EPS:
        return "holeTooSmall"
    if area_px > params.hole_max_area_px:
        return "holeTooLarge"
    return None


def dent_reject_reason(
    short_mm: float, long_mm: float, aspect: float, area_px: float,
    params: DetectionParams,
) -> str | None:
    """Dent gate: short extent >= 4 mm and long extent <= 50 mm (inclusive)."""
    if long_mm > DENT_MAX_EXTENT_MM + _MM_EPS:
        return "dentTooLong"
    if short_mm < MIN_DEFECT_MM - _MM_EPS:
        return "dentTooSmall"
    if aspect > params.dent_max_aspect:
        return "dentAspect"
    if area_px > params.dent_max_area_px:
        return "dentTooLarge"
    return None

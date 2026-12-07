"""Per-camera millimetre calibration.

``px_per_mm`` is the scale of the *processed* frame (width = the camera's
``process_width``). Real production values must be measured in the field; this
module only models and validates them. A ``test_only`` calibration is a
synthetic value used by local-video tests and is rejected in production.
"""

from __future__ import annotations

from dataclasses import dataclass

_SCALE_MIN = 0.2
_SCALE_MAX = 50.0
_ANISOTROPY_MAX = 1.05
_MIN_ZONE_COVERAGE = 0.80


@dataclass(frozen=True)
class CalibrationZone:
    """A rectangular sub-area of the ROI with its own scale (crest/valley)."""

    name: str
    rect: tuple[float, float, float, float]  # normalised inside the ROI, x1,y1,x2,y2
    px_per_mm: float


@dataclass(frozen=True)
class Calibration:
    px_per_mm: float
    process_width_at_calibration: int
    method: str
    validated_at: str | None = None
    test_only: bool = False
    zones: tuple[CalibrationZone, ...] = ()
    px_per_mm_x: float | None = None
    px_per_mm_y: float | None = None
    positions_mm: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        self._validate_scale(self.px_per_mm, "px_per_mm")
        for key in ("px_per_mm_x", "px_per_mm_y"):
            value = getattr(self, key)
            if value is not None:
                self._validate_scale(value, key)
        x = self.px_per_mm_x if self.px_per_mm_x is not None else self.px_per_mm
        y = self.px_per_mm_y if self.px_per_mm_y is not None else self.px_per_mm
        if max(x, y) / min(x, y) > _ANISOTROPY_MAX:
            raise ValueError("calibration anisotropy exceeds 5%")
        if not self.method.strip():
            raise ValueError("calibration.method must not be empty")
        if self.zones:
            for zone in self.zones:
                if not zone.name.strip():
                    raise ValueError("calibration zone name must not be empty")
                self._validate_scale(zone.px_per_mm, f"zone {zone.name} px_per_mm")
                x1, y1, x2, y2 = zone.rect
                if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
                    raise ValueError(f"calibration zone {zone.name} rect must be ordered and inside 0..1")
            if self.zone_coverage() < _MIN_ZONE_COVERAGE:
                raise ValueError("calibration zones cover less than 80% of the ROI")

    @staticmethod
    def _validate_scale(value: float, label: str) -> None:
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"{label} must be finite")
        if not (_SCALE_MIN <= value <= _SCALE_MAX):
            raise ValueError(f"{label} must be between {_SCALE_MIN} and {_SCALE_MAX}")

    def zone_coverage(self, roi: tuple[float, float, float, float] | None = None) -> float:
        """Fraction of the ROI covered by the union of zone rectangles.

        Zone rectangles are expressed in ROI-normalised coordinates, so an
        unclipped ROI (``None``) is the unit square.
        """
        if not self.zones:
            return 0.0
        rx1, ry1, rx2, ry2 = roi or (0.0, 0.0, 1.0, 1.0)
        cells: list[tuple[float, float, float, float]] = []
        for zone in self.zones:
            x1, y1, x2, y2 = zone.rect
            cx1, cy1 = max(x1, rx1), max(y1, ry1)
            cx2, cy2 = min(x2, rx2), min(y2, ry2)
            if cx2 > cx1 and cy2 > cy1:
                cells.append((cx1, cy1, cx2, cy2))
        # Grid-cell union: exact for axis-aligned rectangles and cheap enough
        # for the handful of zones supported by a camera.
        xs = sorted({v for cell in cells for v in (cell[0], cell[2])})
        ys = sorted({v for cell in cells for v in (cell[1], cell[3])})
        covered = 0.0
        for i in range(len(xs) - 1):
            for j in range(len(ys) - 1):
                mx, my = (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2
                if any(x1 <= mx < x2 and y1 <= my < y2 for x1, y1, x2, y2 in cells):
                    covered += (xs[i + 1] - xs[i]) * (ys[j + 1] - ys[j])
        roi_area = max(0.0, (rx2 - rx1) * (ry2 - ry1))
        return min(1.0, covered / roi_area) if roi_area else 0.0

    def px_per_mm_at(self, point: tuple[float, float]) -> tuple[float, str]:
        """Return ``(scale, zone_name)`` for an ROI-normalised ``(x, y)``."""
        nx, ny = point
        for zone in self.zones:
            x1, y1, x2, y2 = zone.rect
            if x1 <= nx < x2 and y1 <= ny < y2:
                return zone.px_per_mm, zone.name
        return self.px_per_mm, "global"

    def xy_scales_at(self, point: tuple[float, float]) -> tuple[float, float, str]:
        """Return ``(scale_x, scale_y, zone_name)`` for a point."""
        scale, name = self.px_per_mm_at(point)
        if self.zones:
            return scale, scale, name
        return (
            self.px_per_mm_x if self.px_per_mm_x is not None else scale,
            self.px_per_mm_y if self.px_per_mm_y is not None else scale,
            name,
        )

    @property
    def mode(self) -> str:
        return "zones" if self.zones else "global"

    def to_status(self) -> dict:
        return {
            "mode": self.mode,
            "pxPerMm": self.px_per_mm,
            "degraded": self.test_only,
            "processWidth": self.process_width_at_calibration,
            "minDefectMm": 4.0,
            "dentMaxExtentMm": 50.0,
            "fallbacks": 0,
            "zones": len(self.zones),
            "testOnly": self.test_only,
        }

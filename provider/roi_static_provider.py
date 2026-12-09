"""Surface detector: ROI extraction, flat-field, black-hat holes, Sobel dents.

All parameters come from the per-camera ``DetectionParams`` instance; there is
no module-level mutable ``PARAM`` dict. The detector never opens a stream and
never writes storage: it only turns a *raw* BGR frame into mm measurements.
"""

from __future__ import annotations

import cv2
import numpy as np

from core.calibration import Calibration
from core.detection import (
    Defect,
    DetectionParams,
    DetectionResult,
    dent_reject_reason,
    hole_reject_reason,
    measure_contour,
)
from provider.visualize_provider import VisualizeProvider

_USE_DT_CLOSE_OPEN = True
# Dent candidates are *detected* by local Sobel-variance, but their physical
# footprint is measured from the column-median contrast support. The variance
# envelope is ~2.4x the defect plus the 15 px window and must not be used as a
# physical extent (it turned a 3 px spot into a 14 mm "dent").
_DENT_SUPPORT_MIN_CONTRAST = 6.0   # normalised grey levels (126 baseline)
_DENT_SUPPORT_RATIO = 0.2          # of the anomaly's own peak contrast
_BBOX_OVERLAP_MIN = 0.20           # IoU above which a dent is a hole duplicate


class SurfaceDetector:
    def __init__(self, params: DetectionParams, calibration: Calibration) -> None:
        self.params = params
        self.calibration = calibration
        self._kernels: dict[int, np.ndarray] = {}
        self._static_masks: dict[tuple, np.ndarray] = {}
        # Only the content-independent ROI geometry is cached. Caching the
        # content-derived roof mask would freeze detection to the first frame.
        self._roi_geometry: dict[tuple, np.ndarray] = {}

    # -- parameterised helpers ------------------------------------------------
    def _ellipse_kernel(self, size: int) -> np.ndarray:
        kernel = self._kernels.get(size)
        if kernel is None:
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
            self._kernels[size] = kernel
        return kernel

    @staticmethod
    def _disk_close_open(mask: np.ndarray, radius: int) -> np.ndarray:
        precise = cv2.DIST_MASK_PRECISE
        dilated = np.where(
            cv2.distanceTransform(cv2.bitwise_not(mask), cv2.DIST_L2, precise) <= radius,
            255, 0,
        ).astype(np.uint8)
        closed = np.where(
            cv2.distanceTransform(dilated, cv2.DIST_L2, precise) > radius, 255, 0
        ).astype(np.uint8)
        eroded = np.where(
            cv2.distanceTransform(closed, cv2.DIST_L2, precise) > radius, 255, 0
        ).astype(np.uint8)
        return np.where(
            cv2.distanceTransform(cv2.bitwise_not(eroded), cv2.DIST_L2, precise) <= radius,
            255, 0,
        ).astype(np.uint8)

    @staticmethod
    def _disk_erode(mask: np.ndarray, radius: int) -> np.ndarray:
        padded = cv2.copyMakeBorder(
            mask, radius, radius, radius, radius, cv2.BORDER_CONSTANT, value=0
        )
        distance = cv2.distanceTransform(padded, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
        return np.where(distance[radius:-radius, radius:-radius] > radius, 255, 0).astype(np.uint8)

    @staticmethod
    def _blur_large(arr: np.ndarray, sigma: float, scale: int) -> np.ndarray:
        h, w = arr.shape[:2]
        small_w, small_h = max(1, w // scale), max(1, h // scale)
        small = cv2.resize(arr, (small_w, small_h), interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small, (0, 0), sigmaX=max(float(sigma) / scale, 0.8))
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)

    def _static_mask(self, shape: tuple[int, int]) -> np.ndarray:
        mask = self._static_masks.get(shape)
        if mask is None:
            mask = np.full(shape, 255, np.uint8)
            self._static_masks[shape] = mask
        return mask

    def _roi_rect(self, shape: tuple[int, int]) -> tuple[int, int, int, int]:
        h, w = shape[:2]
        x1, y1, x2, y2 = self.params.roi
        return (
            int(round(x1 * w)), int(round(y1 * h)),
            max(int(round(x1 * w)) + 1, int(round(x2 * w))),
            max(int(round(y1 * h)) + 1, int(round(y2 * h))),
        )

    def _valid_geometry(self, roi_shape: tuple[int, int]) -> np.ndarray:
        key = (roi_shape, self.params.fingerprint, self.params.roi)
        geometry = self._roi_geometry.get(key)
        if geometry is None:
            geometry = self._static_mask(roi_shape)
            if self.params.roi_erode_px > 0:
                geometry = self._disk_erode(geometry, self.params.roi_erode_px)
            self._roi_geometry[key] = geometry
        return geometry

    # -- frame processing -----------------------------------------------------
    def extract_roi(self, frame: np.ndarray) -> np.ndarray:
        x1, y1, x2, y2 = self._roi_rect(frame.shape)
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return np.zeros((max(1, y2 - y1), max(1, x2 - x1)), np.uint8)
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        mask = (
            (hsv[..., 1] <= self.params.roi_s_max)
            & (hsv[..., 2] >= self.params.roi_v_min)
        ).astype(np.uint8) * 255

        if _USE_DT_CLOSE_OPEN:
            mask = self._disk_close_open(mask, self.params.roi_close_k // 2)
        else:
            kernel = self._ellipse_kernel(self.params.roi_close_k)
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)

        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        if count <= 1:
            return np.zeros_like(mask)
        largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        mask = (labels == largest).astype(np.uint8) * 255

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        filled = np.zeros_like(mask)
        cv2.drawContours(filled, contours, -1, 255, cv2.FILLED)
        return cv2.bitwise_and(filled, self._valid_geometry(filled.shape))

    def illuminate(self, frame: np.ndarray, roi: np.ndarray) -> np.ndarray:
        x1, y1, x2, y2 = self._roi_rect(frame.shape)
        crop = frame[y1:y2, x1:x2]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
        mask_bool = roi > 0
        masking = mask_bool.astype(np.float32)
        scale = self.params.flat_downscale
        numerator = self._blur_large(gray * masking, self.params.flat_sigma, scale)
        denominator = self._blur_large(masking, self.params.flat_sigma, scale) + 1e-6
        background = numerator / denominator
        out = gray / (background + 1e-6) * 126.0
        np.clip(out, 0, 255, out=out)
        out[~mask_bool] = 128
        return out.astype(np.float32, copy=False)

    def _hole_contours(
        self, flat: np.ndarray, roi: np.ndarray
    ) -> tuple[list[np.ndarray], np.ndarray, dict[str, int]]:
        kernel = self._ellipse_kernel(self.params.bh_kernel_px)
        blackhat = cv2.morphologyEx(flat.astype(np.uint8), cv2.MORPH_BLACKHAT, kernel)
        binary = ((blackhat >= self.params.bh_thresh) & (roi > 0)).astype(np.uint8) * 255
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        accepted: list[np.ndarray] = []
        rejected = {"holeCandidateArea": 0, "holeCandidateShape": 0}
        for contour in contours:
            area = float(cv2.contourArea(contour))
            if not (self.params.hole_candidate_min_area_px <= area <= self.params.hole_max_area_px):
                rejected["holeCandidateArea"] += 1
                continue
            perimeter = cv2.arcLength(contour, True)
            circularity = 4 * np.pi * area / (perimeter * perimeter + 1e-6)
            x, y, width, height = cv2.boundingRect(contour)
            aspect = max(width, height) / max(1, min(width, height))
            if circularity < self.params.hole_min_circ or aspect > self.params.hole_max_aspect:
                rejected["holeCandidateShape"] += 1
                continue
            accepted.append(contour)
        return accepted, blackhat, rejected

    def _dent_contours(
        self, flat: np.ndarray, roi: np.ndarray
    ) -> tuple[list[np.ndarray], np.ndarray, dict[str, int]]:
        mask = roi > 0
        if not mask.any():
            return [], np.zeros_like(flat), {}
        counts = mask.sum(axis=0)
        sorted_values = np.sort(np.where(mask, flat, np.inf), axis=0)
        columns = np.arange(flat.shape[1])
        low = np.maximum((counts - 1) // 2, 0)
        high = np.minimum(np.where(counts % 2 == 1, low, low + 1), flat.shape[0] - 1)
        median = (sorted_values[low, columns] + sorted_values[high, columns]) * 0.5
        median = np.where(counts > self.params.dent_col_min_px, median, 128.0)
        # `flat` is already normalised around 126; subtracting (median - 128)
        # leaves a +128 baseline and makes any absolute-contrast test useless.
        delta = np.where(mask, flat - median, 0.0).astype(np.float32)
        residual = cv2.GaussianBlur(delta, (0, 0), self.params.dent_blur)

        sobel_x = cv2.Sobel(residual, cv2.CV_32F, 1, 0, ksize=3)
        sobel_y = cv2.Sobel(residual, cv2.CV_32F, 0, 1, ksize=3)
        magnitude = cv2.magnitude(sobel_x, sobel_y)

        window = self.params.dent_var_win_px
        mean = cv2.boxFilter(magnitude, -1, (window, window))
        square = cv2.boxFilter(magnitude * magnitude, -1, (window, window))
        variance = np.maximum(square - mean * mean, 0)
        values = variance[mask]
        z = (variance - values.mean()) / (values.std() + 1e-6)
        z[~mask] = 0

        # Variance only says *where* something anomalous is; its envelope is
        # inflated by the window/morphology. Measure the footprint from the
        # actual contrast support inside each anomaly instead.
        anomaly = (z >= self.params.dent_var_thresh).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(anomaly)
        support = np.zeros_like(flat, np.uint8)
        absolute = np.abs(delta)
        for index in range(1, count):
            if stats[index, cv2.CC_STAT_AREA] < self.params.dent_min_area_px:
                continue
            region = labels == index
            peak = float(absolute[region].max())
            threshold = max(_DENT_SUPPORT_MIN_CONTRAST, _DENT_SUPPORT_RATIO * peak)
            support[region & (absolute >= threshold) & mask] = 255
        contours, _ = cv2.findContours(support, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        accepted: list[np.ndarray] = []
        rejected = {"dentCandidateQuality": 0}
        for contour in contours:
            area = float(cv2.contourArea(contour))
            x, y, width, height = cv2.boundingRect(contour)
            aspect = max(width, height) / max(1, min(width, height))
            score = float(z[y:y + height, x:x + width].max()) if width and height else 0.0
            if (
                area < self.params.dent_min_area_px
                or area > self.params.dent_max_area_px
                or aspect > self.params.dent_max_aspect
                or score < self.params.dent_min_score
            ):
                rejected["dentCandidateQuality"] += 1
                continue
            accepted.append(contour)
        return accepted, z, rejected

    def _touches_roi_border(self, contour: np.ndarray, roi_shape: tuple[int, int]) -> bool:
        points = contour.reshape(-1, 2)
        height, width = roi_shape
        return bool(
            points[:, 0].min() <= 0
            or points[:, 1].min() <= 0
            or points[:, 0].max() >= width - 1
            or points[:, 1].max() >= height - 1
        )

    @staticmethod
    def _bbox_iou(first: tuple[int, int, int, int], second: tuple[int, int, int, int]) -> float:
        x1, y1 = max(first[0], second[0]), max(first[1], second[1])
        x2, y2 = min(first[0] + first[2], second[0] + second[2]), min(
            first[1] + first[3], second[1] + second[3]
        )
        intersection = max(0, x2 - x1) * max(0, y2 - y1)
        union = first[2] * first[3] + second[2] * second[3] - intersection
        return intersection / union if union else 0.0

    def _scale_for(self, contour: np.ndarray, roi_shape: tuple[int, int]) -> tuple[float, float, str, bool]:
        moments = cv2.moments(contour)
        if moments["m00"]:
            cx, cy = moments["m10"] / moments["m00"], moments["m01"] / moments["m00"]
        else:
            points = contour.reshape(-1, 2)
            cx, cy = float(points[:, 0].mean()), float(points[:, 1].mean())
        nx = min(0.999999, max(0.0, cx / max(1, roi_shape[1])))
        ny = min(0.999999, max(0.0, cy / max(1, roi_shape[0])))
        scale_x, scale_y, zone = self.calibration.xy_scales_at((nx, ny))
        return scale_x, scale_y, zone, zone == "global" and bool(self.calibration.zones)

    def detect(self, frame: np.ndarray) -> DetectionResult:
        """Detect and measure defects in a raw (unannotated) processed frame."""
        roi = self.extract_roi(frame)
        flat = self.illuminate(frame, roi) if roi.size else np.zeros_like(roi, dtype=np.float32)
        rejected: dict[str, int] = {}
        fallbacks = 0

        if self.params.detect_holes:
            hole_contours, blackhat, hole_rejects = self._hole_contours(flat, roi)
            rejected.update(hole_rejects)
        else:
            hole_contours, blackhat, hole_rejects = [], np.zeros_like(flat), {}
        if self.params.detect_dents:
            dent_contours, dent_z, dent_rejects = self._dent_contours(flat, roi)
            rejected.update(dent_rejects)
        else:
            dent_contours, dent_z, dent_rejects = [], np.zeros_like(flat), {}

        # A dark spot is a hole candidate. Do not also report its Sobel
        # envelope as a dent: that double-counts one physical feature and
        # would let a sub-4 mm spot masquerade as a large dent.
        if hole_contours and dent_contours:
            hole_boxes = [cv2.boundingRect(contour) for contour in hole_contours]
            kept: list[np.ndarray] = []
            for contour in dent_contours:
                dent_box = cv2.boundingRect(contour)
                if any(self._bbox_iou(dent_box, box) >= _BBOX_OVERLAP_MIN for box in hole_boxes):
                    rejected["dentHoleOverlap"] = rejected.get("dentHoleOverlap", 0) + 1
                    continue
                kept.append(contour)
            dent_contours = kept

        defects: list[Defect] = []
        accepted_types: set[str] = set()

        for kind, contours, debug in (
            ("hole", hole_contours, blackhat),
            ("dent", dent_contours, dent_z),
        ):
            for contour in contours:
                if self._touches_roi_border(contour, roi.shape):
                    rejected["roiBoundary"] = rejected.get("roiBoundary", 0) + 1
                    continue
                scale_x, scale_y, zone, used_fallback = self._scale_for(contour, roi.shape)
                if used_fallback:
                    fallbacks += 1
                short_mm, long_mm, angle, area_mm2 = measure_contour(
                    contour, scale_x, scale_y, self.params.pixel_support_correction_px
                )
                area_px = float(cv2.contourArea(contour))
                aspect = long_mm / max(short_mm, 1e-6)
                equivalent = 2 * (area_mm2 / np.pi) ** 0.5
                x, y, width, height = cv2.boundingRect(contour)
                score = float(debug[y:y + height, x:x + width].max()) if width and height else 0.0

                if kind == "hole":
                    diameter_mm = short_mm
                    reason = hole_reject_reason(diameter_mm, area_px, self.params)
                    if reason:
                        rejected[reason] = rejected.get(reason, 0) + 1
                        continue
                else:
                    reason = dent_reject_reason(short_mm, long_mm, aspect, area_px, self.params)
                    if reason:
                        rejected[reason] = rejected.get(reason, 0) + 1
                        continue

                defects.append(Defect(
                    type=kind,
                    extent_short_mm=short_mm,
                    extent_long_mm=long_mm,
                    equivalent_diameter_mm=float(equivalent),
                    zone=zone,
                    px_per_mm=scale_x,
                    bbox=(x, y, width, height),
                    score=score,
                    angle_deg=angle,
                    area_px=area_px,
                ))
                accepted_types.add(kind)

        if "hole" in accepted_types and "dent" in accepted_types:
            trigger_reason = "hole+dent"
        elif "hole" in accepted_types:
            trigger_reason = "hole"
        elif "dent" in accepted_types:
            trigger_reason = "dent"
        else:
            trigger_reason = ""

        return DetectionResult(
            triggered=bool(defects),
            trigger_reason=trigger_reason,
            defects=tuple(defects),
            rejected=rejected,
            fallbacks=fallbacks,
            hole_candidates=len(hole_contours),
            dent_candidates=len(dent_contours),
        )

    def render(self, frame: np.ndarray, result: DetectionResult) -> np.ndarray:
        """Build the annotated preview. Never mutates the raw frame."""
        roi = self.extract_roi(frame)
        flat = self.illuminate(frame, roi) if roi.size else np.zeros_like(roi, dtype=np.float32)
        output = frame.copy()
        x1, y1, x2, y2 = self._roi_rect(frame.shape)
        roi_area = output[y1:y2, x1:x2]
        illuminated = np.clip(flat, 0, 255).astype(np.uint8)
        if roi.size:
            np.copyto(roi_area, illuminated[..., None], where=(roi > 0)[..., None])
        cv2.rectangle(output, (x1, y1), (x2, y2), (0, 255, 0), 2)

        visual = self._visualizer(output, result, (x1, y1), mask=roi)
        return visual.annotate()

    def render_capture(
        self, frame: np.ndarray, result: DetectionResult, processed_shape: tuple[int, int]
    ) -> np.ndarray:
        """Draw accepted defects at source resolution without mutating the input."""
        if not result.defects:
            return frame

        height, width = frame.shape[:2]
        processed_height, processed_width = processed_shape
        x, y, _, _ = self._roi_rect(processed_shape)
        visual = self._visualizer(frame, result, (x, y))
        return visual.annotate(
            defects_only=True, scale=(width / processed_width, height / processed_height)
        )

    @staticmethod
    def _visualizer(frame, result: DetectionResult, offset, mask=None) -> VisualizeProvider:
        holes = [d.to_metadata() for d in result.defects if d.type == "hole"]
        dents = [d.to_metadata() for d in result.defects if d.type == "dent"]
        return VisualizeProvider(bgr=frame, holes=holes, dents=dents, offset=offset, mask=mask)

    def render_single_frame(self, frame: np.ndarray, result: DetectionResult | None = None) -> np.ndarray:
        """Backward-compatible name for the annotated-only render path."""
        return self.render(frame, result or DetectionResult(False, "", (), {}, 0, 0, 0))


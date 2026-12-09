import numpy as np
import cv2


class VisualizeProvider:
    def __init__(self, lo=None, hi=None, bgr=None, holes=None, dents=None, ignored=(),
                 mask=None, offset=(0, 0)):
        self.lo = lo
        self.hi = hi
        self.bgr = bgr
        self.holes = holes or []
        self.dents = dents or []
        self.ignored = ignored
        self.mask = mask
        self.offset = offset

    def heat(self, frame):
        self.lo = np.percentile(frame, 1) if self.lo is None else self.lo
        self.hi = np.percentile(frame, 99.5) if self.hi is None else self.hi
        u = np.clip((frame - self.lo) / (self.hi - self.lo + 1e-6), 0, 1)
        return cv2.applyColorMap((u * 255).astype(np.uint8), cv2.COLORMAP_JET)

    def annotate(self, roi_frame=None, *, defects_only=False, scale=(1.0, 1.0)):
        out = self.bgr.copy()
        ox, oy = self.offset
        sx, sy = scale

        def point(x, y):
            return round((x + ox) * sx), round((y + oy) * sy)

        mask = self.mask if self.mask is not None else roi_frame
        if not defects_only and mask is not None:
            cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            shifted = [c + np.array([[ox, oy]], dtype=c.dtype) for c in cnts]
            cv2.drawContours(out, shifted, -1, (0, 255, 255), 2)

        for d in self.ignored:
            x, y, w, h = d["bbox"]
            cv2.rectangle(out, point(x, y), point(x + w, y + h), (160, 160, 160), 1)
        thickness = max(2, round(2 * min(sx, sy)))
        for d in self.dents:
            x, y, w, h = d["bbox"]
            cv2.rectangle(out, point(x, y), point(x + w, y + h), (0, 165, 255), thickness)
        for hl in self.holes:
            x, y, w, h = hl["bbox"]
            center = point(x + w // 2, y + h // 2)
            radius = max(1, round((max(w, h) + 8) * max(sx, sy)))
            cv2.circle(out, center, radius, (0, 0, 255), thickness)

        if defects_only:
            return out

        text = f"holes={len(self.holes)}  dents={len(self.dents)}"
        cv2.putText(out, text, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 4)
        cv2.putText(out, text, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2)

        return out

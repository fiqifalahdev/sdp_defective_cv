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

    def _box(self, bbox):
        x, y, w, h = bbox
        ox, oy = self.offset
        return (x + ox, y + oy), (x + w + ox, y + h + oy)

    def heat(self, frame):
        self.lo = np.percentile(frame, 1) if self.lo is None else self.lo
        self.hi = np.percentile(frame, 99.5) if self.hi is None else self.hi
        u = np.clip((frame - self.lo) / (self.hi - self.lo + 1e-6), 0, 1)
        return cv2.applyColorMap((u * 255).astype(np.uint8), cv2.COLORMAP_JET)

    def annotate(self, roi_frame=None):
        out = self.bgr.copy()
        ox, oy = self.offset

        mask = self.mask if self.mask is not None else roi_frame
        if mask is not None:
            cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            shifted = [c + np.array([[ox, oy]], dtype=c.dtype) for c in cnts]
            cv2.drawContours(out, shifted, -1, (0, 255, 255), 2)

        for d in self.ignored:
            p1, p2 = self._box(d["bbox"])
            cv2.rectangle(out, p1, p2, (160, 160, 160), 1)
        for d in self.dents:
            p1, p2 = self._box(d["bbox"])
            cv2.rectangle(out, p1, p2, (0, 165, 255), 2)
        for hl in self.holes:
            x, y, w, h = hl["bbox"]
            cx, cy = x + w // 2 + ox, y + h // 2 + oy
            cv2.circle(out, (cx, cy), max(w, h) + 8, (0, 0, 255), 2)

        text = f"holes={len(self.holes)}  dents={len(self.dents)}"
        cv2.putText(out, text, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 4)
        cv2.putText(out, text, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2)

        return out

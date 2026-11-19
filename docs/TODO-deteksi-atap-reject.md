# TODO — Roof Surface Defect Inspection (UPVC Roof)

Tracks `PRD - Deteksi Atap Reject.md`.
Current state: classical detection (holes + dents) runs live in `main.py`,
but is only validated on a single sample image.

## Phase 0 — Device & Network Validation (highest priority)

- [ ] Validate RTSP stream at the real production camera position
      (record resolution, FPS, stability over 30+ minutes)
- [ ] Confirm camera angle and lighting are suitable for inspection
- [ ] Recalibrate ROI in `main.py:77` against the live view — the current ROI
      was tuned on the sample photo
- [ ] Confirm whether the product is stationary or moving on a conveyor
      (moving → needs `SheetGate` / continuous-scan mode)
- [ ] Decide inspection mode based on the above

## Phase 1 — Dataset Collection

- [ ] Collect 10–20 frames each of `normal` and `ng` (hole/dent) roofs under
      production lighting, saved to disk
- [ ] Cover lighting variations, shifts, and small vs large defects
- [ ] Avoid many sequential frames of one product (data leakage risk)
- [ ] Define QC minimum defect size (mm) → basis for `hole_min_area` /
      `dent_min_area` in `provider/roi_static_provider.py`
- [ ] Validate thresholds on all samples via `test.py`; record misses and
      false positives
- [ ] Create capture utility: keypress in `main.py` saves frame + detection
      results to `out/captures/` (supports dataset collection)
- [ ] Write annotation guideline (image-level label + bounding box/mask)

## Phase 2 — Classical CV Baseline

- [ ] Measure performance: currently ~170 ms/frame @1600px (~6 fps)
- [ ] Decide if sufficient or needs optimization (smaller `PROCESS_WIDTH`,
      detect every Nth frame, or detect at capture-time only)
- [ ] Tune `PARAM` (hole: black-hat; dent: Sobel + local variance) on the
      collected sample set
- [ ] Document known failure modes (reflections, shadows, fold patterns)
- [ ] Decide if the classical detector is the MVP detector or only a stopgap

## Phase 3 — Model AI (only after a representative dataset exists)

- [ ] Build train/validation/test split (product-level, not frame-level)
- [ ] Baseline YOLO and/or Anomalib
- [ ] Evaluate NG precision/recall, false negative rate, false positive rate, mAP
- [ ] Store model version and evaluation results
- [ ] Integrate inference into CV Service (see CV Service PRD TODO)
- [ ] Show inference results in dashboard

## Phase 4 — Production Pilot

- [ ] Run limited pilot in production area
- [ ] Compare system results against manual inspection
- [ ] Log misdetections and evaluate across shifts
- [ ] Get Quality Control approval before operational use

## Open Questions (need answers)

1. Is the product stationary or moving on a conveyor?
2. What is the minimum defect size that matters (mm)?
3. Verified RTSP stream in VLC/OpenCV? (open port ≠ valid stream)
4. How many cameras will be used for the pilot?

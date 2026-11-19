"""
Test algoritma deteksi atap uPVC dari GAMBAR (tanpa RTSP).

Pipeline:
  gambar -> ROI (HSV putih) -> normalisasi iluminasi -> 
     [lubang] Black-hat      -> filter bentuk (bulat, kecil)
     [dekok ] Sobel + Local Variance (setelah buang pola lipatan vertikal)
  -> gambar anotasi + gambar debug per tahap

Pakai:
  python test_detect.py sample-atap.jpeg --out out/
"""
import argparse
import os

import cv2
import numpy as np

# ----------------------------------------------------------------------------
# PARAMETER (semua yang perlu di-tuning ada di sini)
# ----------------------------------------------------------------------------
P = dict(
    # ROI (segmentasi warna atap: putih/pucat = saturasi rendah, value tinggi)
    roi_s_max=45,
    roi_v_min=140,
    roi_close_k=41,       # tutup lubang kecil di mask supaya defek tetap masuk ROI
    roi_erode_px=45,      # margin dari tepi atap (hindari efek tepi/bayangan)
    # static_mask sementara (px, koordinat gambar sampel 1600x1200): batas kiri/kanan/bawah
    # permukaan atap yang valid. Di produksi ganti dari spesifikasi lebar atap (770 mm efektif).
    roi_x_min=235, roi_x_max=1320, roi_y_max=1140,

    # normalisasi iluminasi (flat-field: bagi dengan blur besar)
    flat_sigma=51,

    # lubang (Black-hat)
    bh_kernel=15,         # harus > diameter lubang (px)
    bh_thresh=28,         # ambang respons black-hat (0-255)
    hole_min_area=6,
    hole_max_area=250,
    hole_min_circ=0.45,   # 4*pi*A/P^2 ; garis tipis -> mendekati 0
    hole_max_aspect=2.5,

    # dekok (Sobel + Local Variance)
    dent_blur=3,
    dent_var_win=15,      # jendela variansi lokal (px)
    dent_var_thresh=1.6,  # z-score variansi lokal di atas rata-rata ROI
    dent_min_area=60,
    dent_max_area=3000,
    dent_max_aspect=3.0,  # blob memanjang (lipatan/ridge) tidak dihitung dekok
    dent_min_score=2.0,   # z-score puncak minimal
    dent_open_k=5,
    dent_close_k=11,
)


# ----------------------------------------------------------------------------
# 1. ROI
# ----------------------------------------------------------------------------
def get_roi(bgr, p=P):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = ((hsv[..., 1] <= p["roi_s_max"]) & (hsv[..., 2] >= p["roi_v_min"])).astype(np.uint8) * 255

    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (p["roi_close_k"],) * 2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)

    # ambil komponen terbesar
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask)
    if n <= 1:
        return np.zeros_like(mask)
    big = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
    mask = (lab == big).astype(np.uint8) * 255

    # isi lubang di dalam ROI (defek gelap tidak boleh keluar dari ROI)
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask)
    cv2.drawContours(filled, cnts, -1, 255, cv2.FILLED)

    # static mask (batas permukaan efektif)
    sm = np.zeros_like(filled)
    sm[:p["roi_y_max"], p["roi_x_min"]:p["roi_x_max"]] = 255
    filled = cv2.bitwise_and(filled, sm)

    if p["roi_erode_px"] > 0:
        r = p["roi_erode_px"]
        ke = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2)
        # pad agar tepi gambar juga ikut terkikis
        padded = cv2.copyMakeBorder(filled, r, r, r, r, cv2.BORDER_CONSTANT, value=0)
        filled = cv2.erode(padded, ke)[r:-r, r:-r]
    return filled


# ----------------------------------------------------------------------------
# 2. Normalisasi iluminasi (Flat-Field)
# ----------------------------------------------------------------------------
def flat_field(gray, roi, p=P):
    g = gray.astype(np.float32)
    m = (roi > 0).astype(np.float32)
    # blur ter-normalisasi: hanya piksel di dalam ROI yang dihitung
    num = cv2.GaussianBlur(g * m, (0, 0), p["flat_sigma"])
    den = cv2.GaussianBlur(m, (0, 0), p["flat_sigma"]) + 1e-6
    bg = num / den
    out = g / (bg + 1e-6) * 128.0
    out = np.clip(out, 0, 255)
    out[m == 0] = 128
    return out.astype(np.float32)


# ----------------------------------------------------------------------------
# 3. Lubang: Black-hat
# ----------------------------------------------------------------------------
def detect_holes(flat, roi, p=P):
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (p["bh_kernel"],) * 2)
    bh = cv2.morphologyEx(flat.astype(np.uint8), cv2.MORPH_BLACKHAT, k)
    bw = ((bh >= p["bh_thresh"]) & (roi > 0)).astype(np.uint8) * 255

    cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    holes = []
    for c in cnts:
        a = cv2.contourArea(c)
        if not (p["hole_min_area"] <= a <= p["hole_max_area"]):
            continue
        per = cv2.arcLength(c, True)
        circ = 4 * np.pi * a / (per * per + 1e-6)
        x, y, w, h = cv2.boundingRect(c)
        aspect = max(w, h) / max(1, min(w, h))
        if circ < p["hole_min_circ"] or aspect > p["hole_max_aspect"]:
            continue  # garis/lipatan, bukan lubang
        holes.append(dict(bbox=(x, y, w, h), area=a, circ=circ,
                          score=float(bh[y:y + h, x:x + w].max())))
    return holes, bh, bw


# ----------------------------------------------------------------------------
# 4. Dekok: Sobel + Local Variance
# ----------------------------------------------------------------------------
def detect_dents(flat, roi, p=P):
    m = roi > 0

    # buang pola lipatan vertikal: kurangi median per kolom (atap bergerak vertikal,
    # profil lipatan sama di setiap baris) -> sisa = anomali lokal
    resid = flat.copy()
    for x in range(flat.shape[1]):
        col = m[:, x]
        if col.sum() > 30:
            resid[col, x] -= np.median(flat[col, x]) - 128.0
    resid = cv2.GaussianBlur(resid, (0, 0), p["dent_blur"])

    # Sobel magnitude pada residual
    gx = cv2.Sobel(resid, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(resid, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)

    # variansi lokal dari magnitude
    w = p["dent_var_win"]
    mean = cv2.boxFilter(mag, -1, (w, w))
    sq = cv2.boxFilter(mag * mag, -1, (w, w))
    var = np.maximum(sq - mean * mean, 0)

    # z-score terhadap statistik di dalam ROI
    v = var[m]
    z = (var - v.mean()) / (v.std() + 1e-6)
    z[~m] = 0

    bw = (z >= p["dent_var_thresh"]).astype(np.uint8) * 255
    bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (p["dent_open_k"],) * 2))
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE,
                          cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (p["dent_close_k"],) * 2))

    cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    dents, ignored = [], []
    for c in cnts:
        a = cv2.contourArea(c)
        if a < p["dent_min_area"]:
            continue
        x, y, w_, h = cv2.boundingRect(c)
        aspect = max(w_, h) / max(1, min(w_, h))
        item = dict(bbox=(x, y, w_, h), area=a, aspect=aspect,
                    score=float(z[y:y + h, x:x + w_].max()))
        if aspect > p["dent_max_aspect"] or a > p["dent_max_area"] or item["score"] < p["dent_min_score"]:
            ignored.append(item)
        else:
            dents.append(item)
    return dents, ignored, mag, z, bw


# ----------------------------------------------------------------------------
# Visualisasi
# ----------------------------------------------------------------------------
def heat(x, lo=None, hi=None):
    lo = np.percentile(x, 1) if lo is None else lo
    hi = np.percentile(x, 99.5) if hi is None else hi
    u = np.clip((x - lo) / (hi - lo + 1e-6), 0, 1)
    return cv2.applyColorMap((u * 255).astype(np.uint8), cv2.COLORMAP_JET)


def annotate(bgr, roi, holes, dents, ignored=()):
    out = bgr.copy()
    cnts, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(out, cnts, -1, (0, 255, 255), 2)
    for d in ignored:
        x, y, w, h = d["bbox"]
        cv2.rectangle(out, (x, y), (x + w, y + h), (160, 160, 160), 1)
    for d in dents:
        x, y, w, h = d["bbox"]
        cv2.rectangle(out, (x, y), (x + w, y + h), (0, 165, 255), 2)
    for hl in holes:
        x, y, w, h = hl["bbox"]
        cx, cy = x + w // 2, y + h // 2
        cv2.circle(out, (cx, cy), max(w, h) + 8, (0, 0, 255), 2)
        
    cv2.putText(out, f"holes={len(holes)}  dents={len(dents)}", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 4)
    cv2.putText(out, f"holes={len(holes)}  dents={len(dents)}", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2)
    
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--out", default="out")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    bgr = cv2.imread(a.image)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    roi = get_roi(bgr) # ambil region of interest
    flat = flat_field(gray, roi)
    holes, bh, bh_bw = detect_holes(flat, roi)
    dents, ignored, mag, z, dent_bw = detect_dents(flat, roi)

    cv2.imwrite(f"{a.out}/1_roi.png", cv2.bitwise_and(bgr, bgr, mask=roi))
    cv2.imwrite(f"{a.out}/2_flat.png", flat.astype(np.uint8))
    cv2.imwrite(f"{a.out}/3_blackhat.png", heat(bh.astype(np.float32), 0, 60))
    cv2.imwrite(f"{a.out}/4_dent_zscore.png", heat(z, 0, 6))
    cv2.imwrite(f"{a.out}/5_annotated.png", annotate(bgr, roi, holes, dents, ignored))

    print(f"ROI area      : {int((roi > 0).sum())} px")
    print(f"Holes found   : {len(holes)}")
    for h in holes:
        print("   ", h)
    print(f"Ignored (memanjang/lemah): {len(ignored)}")
    print(f"Dents found   : {len(dents)}")
    for d in dents:
        print("   ", d)


if __name__ == "__main__":
    main()
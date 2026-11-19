import numpy as np
import cv2
# ----------------------------------------------------------------------------
# PARAMETER (semua yang perlu di-tuning ada di sini)
# ----------------------------------------------------------------------------
PARAM = dict(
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
    flat_downscale=8,     # blur di-resize turun lalu dinaikkan lagi (blur besar = sangat mahal)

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
    dent_col_min_px=30,   # kolom ROI dengan < px valid diabaikan saat centering median
)

# ----------------------------------------------------------------------------
# Cache kernel morphology (dibuat sekali, bukan tiap frame)
# ----------------------------------------------------------------------------
_KERNELS = {}

def ellipse_kernel(size):
    k = _KERNELS.get(size)
    if k is None:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
        _KERNELS[size] = k
    return k


def disk_close_open(mask, radius):
    """CLOSE lalu OPEN dengan disk radius R lewat distance transform.

    Setara dengan morphologyEx(CLOSE/OPEN, MORPH_ELLIPSE (2R+1)x(2R+1)) tetapi
    O(N) per tahap (4 distance transform) alih-alih O(N * kernel).
    """
    p = cv2.DIST_MASK_PRECISE
    dil = np.where(cv2.distanceTransform(cv2.bitwise_not(mask), cv2.DIST_L2, p) <= radius, 255, 0).astype(np.uint8)
    closed = np.where(cv2.distanceTransform(dil, cv2.DIST_L2, p) > radius, 255, 0).astype(np.uint8)
    eroded = np.where(cv2.distanceTransform(closed, cv2.DIST_L2, p) > radius, 255, 0).astype(np.uint8)
    return np.where(cv2.distanceTransform(cv2.bitwise_not(eroded), cv2.DIST_L2, p) <= radius, 255, 0).astype(np.uint8)


def disk_erode(mask, radius):
    """ERODE dengan disk radius R, tepi gambar ikut terkikis (border dianggap background)."""
    padded = cv2.copyMakeBorder(mask, radius, radius, radius, radius, cv2.BORDER_CONSTANT, value=0)
    dist = cv2.distanceTransform(padded, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    return np.where(dist[radius:-radius, radius:-radius] > radius, 255, 0).astype(np.uint8)


def blur_large(arr, sigma, scale):
    """GaussianBlur dengan sigma besar, dikerjakan pada citra yang dikecilkan dulu.

    GaussianBlur sigma besar = kernel ratusan piksel (O(N*K^2)). Untuk flat-field
    (background sangat halus) hasilnya identik bila di-downscale dulu.
    """
    h, w = arr.shape[:2]
    sw, sh = max(1, w // scale), max(1, h // scale)
    small = cv2.resize(arr, (sw, sh), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), sigmaX=max(sigma / scale, 0.8))
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


# True : close/open 41px via distance transform (cepat, boundary bisa beda ~1px
#        di piksel isolate)
# False: morphologyEx klasik (lebih lambat ~15-20 ms/frame)
_USE_DT_CLOSE_OPEN = True

_STATIC_MASKS = {}

def static_mask(shape):
    # ROI (x1..x2, y1..y2) sudah berupa area inspeksi terkalibrasi, jadi seluruh
    # crop adalah permukaan valid. Batas roi_x_min/x_max di PARAM memakai koordinat
    # gambar sampel (1600x1200) dan tidak berlaku pada crop yang sudah dipotong.
    sm = _STATIC_MASKS.get(shape)
    if sm is None:
        sm = np.full(shape, 255, np.uint8)
        _STATIC_MASKS[shape] = sm
    return sm


class RoiStaticProvider:
    def __init__(self, x1, y1, x2, y2, kernel=5, sigma=0):
        self.x1=x1
        self.y1=y1
        self.x2=x2
        self.y2=y2
        self.kernel=kernel
        self.sigma=sigma

    def extract_roi(self, frame):
        roi = frame[self.y1:self.y2, self.x1:self.x2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = ((hsv[..., 1] <= PARAM["roi_s_max"]) & (hsv[..., 2] >= PARAM["roi_v_min"])).astype(np.uint8) * 255

        if _USE_DT_CLOSE_OPEN:
            mask = disk_close_open(mask, PARAM["roi_close_k"] // 2)
        else:
            k = ellipse_kernel(PARAM["roi_close_k"])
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

        # static mask (batas permukaan efektif), sudah di-cache per bentuk ROI
        filled = cv2.bitwise_and(filled, static_mask(filled.shape))

        if PARAM["roi_erode_px"] > 0:
            filled = disk_erode(filled, PARAM["roi_erode_px"])

        return filled

    def illuminate(self, frame, roi):
        # Potong frame sesuai koordinat ROI agar ukurannya sama dengan 'roi'
        frame_crop = frame[self.y1:self.y2, self.x1:self.x2]

        # Change to grayscale
        gray = cv2.cvtColor(frame_crop, cv2.COLOR_BGR2GRAY)
        gray_float = gray.astype(np.float32)
        mask_bool = roi > 0
        masking = mask_bool.astype(np.float32)

        # Normalize Illuminate
        scale = PARAM["flat_downscale"]
        num = blur_large(gray_float * masking, PARAM["flat_sigma"], scale)
        den = blur_large(masking, PARAM["flat_sigma"], scale) + 1e-6
        bg = num / den
        out = gray_float / (bg + 1e-6) * 126.0
        np.clip(out, 0, 255, out=out)
        out[~mask_bool] = 128

        return out.astype(np.float32, copy=False)

    def detect_holes(self, frame, roi):
        k = ellipse_kernel(PARAM["bh_kernel"])
        bh = cv2.morphologyEx(frame.astype(np.uint8), cv2.MORPH_BLACKHAT, k)
        bw = ((bh >= PARAM["bh_thresh"]) & (roi > 0)).astype(np.uint8) * 255

        cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        holes = []
        for c in cnts:
            a = cv2.contourArea(c)
            if not (PARAM["hole_min_area"] <= a <= PARAM["hole_max_area"]):
                continue
            per = cv2.arcLength(c, True)
            circ = 4 * np.pi * a / (per * per + 1e-6)
            x, y, w, h = cv2.boundingRect(c)
            aspect = max(w, h) / max(1, min(w, h))
            if circ < PARAM["hole_min_circ"] or aspect > PARAM["hole_max_aspect"]:
                continue  # garis/lipatan, bukan lubang
            holes.append(dict(bbox=(x, y, w, h), area=a, circ=circ,
                                score=float(bh[y:y + h, x:x + w].max())))

        return holes, bh, bw

    def detect_dents(self, frame, roi):
        m = roi > 0

        # buang pola lipatan vertikal: kurangi median per kolom (atap bergerak vertikal,
        # profil lipatan sama di setiap baris) -> sisa = anomali lokal
        # median per kolom dihitung sekali lewat sort 2D (bukan loop Python per kolom)
        cnt = m.sum(axis=0)
        sorted_vals = np.sort(np.where(m, frame, np.inf), axis=0)
        col = np.arange(frame.shape[1])
        lo = np.maximum((cnt - 1) // 2, 0)
        hi = np.minimum(np.where(cnt % 2 == 1, lo, lo + 1), frame.shape[0] - 1)
        med = (sorted_vals[lo, col] + sorted_vals[hi, col]) * 0.5
        med = np.where(cnt > PARAM["dent_col_min_px"], med, 128.0)
        resid = frame - (med - 128.0)[None, :] * m
        resid = cv2.GaussianBlur(resid, (0, 0), PARAM["dent_blur"])

        # Sobel magnitude pada residual
        gx = cv2.Sobel(resid, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(resid, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy)

        # variansi lokal dari magnitude
        w = PARAM["dent_var_win"]
        mean = cv2.boxFilter(mag, -1, (w, w))
        sq = cv2.boxFilter(mag * mag, -1, (w, w))
        var = np.maximum(sq - mean * mean, 0)

        # z-score terhadap statistik di dalam ROI
        v = var[m]
        z = (var - v.mean()) / (v.std() + 1e-6)
        z[~m] = 0

        bw = (z >= PARAM["dent_var_thresh"]).astype(np.uint8) * 255
        bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, ellipse_kernel(PARAM["dent_open_k"]))
        bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, ellipse_kernel(PARAM["dent_close_k"]))

        cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        dents, ignored = [], []
        for c in cnts:
            a = cv2.contourArea(c)
            if a < PARAM["dent_min_area"]:
                continue
            x, y, w_, h = cv2.boundingRect(c)
            aspect = max(w_, h) / max(1, min(w_, h))
            item = dict(bbox=(x, y, w_, h), area=a, aspect=aspect,
                        score=float(z[y:y + h, x:x + w_].max()))
            if aspect > PARAM["dent_max_aspect"] or a > PARAM["dent_max_area"] or item["score"] < PARAM["dent_min_score"]:
                ignored.append(item)
            else:
                dents.append(item)
        return dents, ignored, mag, z, bw

    def render_single_frame(self, frame, illum_roi, mask=None):
        # 1. Salin frame asli agar data kamera murni tidak rusak
        output_frame = frame.copy()

        # 2. Ubah hasil illuminate (2D float32) menjadi uint8 (broadcast 1 channel ke BGR)
        illum_uint8 = np.clip(illum_roi, 0, 255).astype(np.uint8)

        # 3. Tempel hasil illuminate ke posisi ROI di frame utama
        roi_area = output_frame[self.y1:self.y2, self.x1:self.x2]

        # Timpa HANYA pada bagian objek yang terdeteksi mask (mask > 0)
        if mask is not None:
            np.copyto(roi_area, illum_uint8[..., None], where=(mask > 0)[..., None])
        else:
            roi_area[:] = illum_uint8[..., None]

        # 4. Gambar batas kotak hijau dan label teks di atasnya
        cv2.rectangle(output_frame, (self.x1, self.y1), (self.x2, self.y2), (0, 255, 0), 2)
        cv2.putText(output_frame, "Inspeksi Area", (self.x1, max(20, self.y1 - 10)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)

        return output_frame

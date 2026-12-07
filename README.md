# CV Camera Stream

Menampilkan video live dari kamera EZVIZ (RTSP) pakai OpenCV.
Satu file, satu alur: **buka stream → tampilkan jendela video → keluar dengan `q`**.

## Cara pakai

```powershell
# sekali saja: buat venv + install dependensi
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .

# jalankan
.\.venv\Scripts\python stream.py
```

Jendela video langsung muncul. Tekan **`q`** untuk keluar.

Kalau stream putus, script otomatis coba sambung ulang tiap 2 detik.

## Konfigurasi

Edit `.env` (salin dari `.env.example`):

```text
CAMERA_RTSP_URL=rtsp://admin:KODE_VERIFIKASI@IP_KAMERA:554/ch1/main
```

- Password = **kode verifikasi 6 huruf di label kamera**, bukan password akun EZVIZ.
- RTSP harus aktif di aplikasi EZVIZ: Settings → LAN Live View → kamera →
  Local Service Settings → RTSP.

Kandidat URL (coba berurutan di VLC dulu):

```text
rtsp://admin:{kode}@{ip}:554/ch1/main
rtsp://admin:{kode}@{ip}:554/h264/ch1/main/av_stream
rtsp://admin:{kode}@{ip}:554/h264_stream
rtsp://admin:{kode}@{ip}:554/Streaming/Channels/101
```

## R03 — dua kamera, deteksi mm, capture trigger

Satu proses mengelola dua kamera (`top` dan `bottom`) lewat `CAMERAS_CONFIG_JSON`.
Skema dan batas kalibrasi ada di `.env.example`; nilai `px_per_mm` **harus**
diukur di lapangan (lihat protokol di `AGENTS.md`). Konfigurasi produksi tanpa
kalibrasi nyata gagal saat startup — sengaja, agar gates lubang 1 mm / dent 4 mm/50 mm tidak
mengukur skala palsu.

```powershell
# verifikasi lokal (tanpa kamera, memakai test-only calibration)
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m compileall -q core provider main.py

# benchmark offline dua sumber video (tidak membuktikan akurasi kamera nyata)
.\.venv\Scripts\python.exe tests\manual_r03_benchmark.py --frames 60
```

Capture hanya terjadi saat deteksi lubang/cekung diterima, dari frame mentah
yang sama yang dibaca detector. Tidak ada capture berkala/FPS. Semua endpoint
kamera tetap memerlukan JWT yang di-introspect backend; health publik.

## Catatan

- Kode ini juga bisa membuka file video biasa (`.avi`/`.mp4`) — isi `rtsp_url`
  pada entri `CAMERAS_CONFIG_JSON` dengan path file untuk coba-coba tanpa kamera.
- Password tidak pernah dicetak ke layar (di-mask jadi `***`).
- Pasang reverse proxy supaya hanya `$uri` yang dicatat (tanpa query string)
  dan header `Authorization`/`Cookie` tidak pernah masuk log akses.

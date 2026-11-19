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

## Catatan

- Kode ini juga bisa membuka file video biasa (`.avi`/`.mp4`) — isi path file
  ke `CAMERA_RTSP_URL`, berguna untuk coba-coba tanpa kamera.
- Password tidak pernah dicetak ke layar (di-mask jadi `***`).

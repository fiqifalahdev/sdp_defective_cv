# CV Camera Defect Detection Service

FastAPI service untuk membaca stream RTSP, mendeteksi lubang/cekung, menampilkan
preview, dan menyimpan frame pemicu sebagai JPEG beserta metadata JSON.

## Alur kerja

```text
FreshCameraStream (satu pembaca RTSP per kamera)
  -> FramePacket
  -> SurfaceDetector (black-hat/sobel dan pengukuran mm)
  -> deteksi diterima
  -> FrameCaptureWriter (JPEG resolusi asli dengan penanda cacat + sidecar JSON)
```

`FrameCaptureWriter` tidak membuka RTSP atau menjalankan proses FFmpeg. Pembaca
RTSP dimiliki `FreshCameraStream`; writer menyimpan frame yang dikirim pipeline.
Capture otomatis hanya terjadi saat deteksi diterima, bukan berdasarkan interval.

## Menyiapkan service

Perlu Python 3.11 atau lebih baru. Di PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Isi `.env` sebelum menjalankan service. Minimal, tentukan:

- `INTROSPECTION_SERVICE_TOKEN` dan URL backend pada `INTROSPECTION_BASE_URL`.
- Untuk production, `INTROSPECTION_BASE_URL` wajib memakai `https://`.
- Sumber kamera. Untuk production, gunakan `CAMERAS_CONFIG_JSON` berisi dua
  kamera dengan `view` `top` dan `bottom`.
- `CAPTURE_STORAGE_PATH` yang menunjuk ke penyimpanan persisten.

Skema `CAMERAS_CONFIG_JSON` tersedia sebagai komentar di `.env.example`.
Production perlu nilai kalibrasi `px_per_mm` yang diukur pada pemasangan kamera,
dan `process_width_at_calibration` harus sama dengan `process_width`. Jangan
gunakan `test_only: true` atau nilai contoh sebagai kalibrasi production.
Lihat protokol kalibrasi di `AGENTS.md`.

Untuk smoke test development satu kamera, konfigurasi legacy juga tersedia:

```text
APP_ENV=development
INTROSPECTION_SERVICE_TOKEN=<service-token-dari-backend>
CAMERA_ID=cam-top
CAMERA_RTSP_URL=rtsp://admin:<kode-verifikasi>@<ip-kamera>:554/ch1/main
CAMERA_EXPECTED_COUNT=1
CAPTURE_STORAGE_PATH=./captures
```

Mode legacy memakai kalibrasi test-only bawaan. Mode ini hanya untuk development,
bukan untuk memvalidasi ukuran cacat atau menjalankan production. Jangan commit
`.env`, URL RTSP berisi kredensial, atau token.

RTSP harus diaktifkan dari aplikasi kamera. Untuk EZVIZ H3c, URL yang umum diuji
di VLC:

```text
rtsp://admin:<kode-verifikasi>@<ip-kamera>:554/ch1/main
rtsp://admin:<kode-verifikasi>@<ip-kamera>:554/h264/ch1/main/av_stream
rtsp://admin:<kode-verifikasi>@<ip-kamera>:554/h264_stream
rtsp://admin:<kode-verifikasi>@<ip-kamera>:554/Streaming/Channels/101
```

Password adalah kode verifikasi pada label kamera, bukan password akun EZVIZ.

## Menjalankan dan memeriksa

```powershell
.\.venv\Scripts\python.exe main.py
```

Service berjalan pada `APP_HOST` dan `APP_PORT` (default port `8001`). Pipeline
kamera dimulai saat aplikasi startup dan mencoba reconnect jika stream terputus.

Health routes publik, tidak memerlukan JWT:

```text
GET http://localhost:8001/internal/v1/health/live
GET http://localhost:8001/internal/v1/health/ready
GET http://localhost:8001/internal/v1/health/status
```

Semua route kamera memerlukan JWT dari Backend API. CV Service memeriksa token
ke endpoint introspection backend; token hanya diterima jika backend menyatakan
token aktif dan mengembalikan subject pengguna.

| Method | Route | Fungsi |
|---|---|---|
| POST | `/internal/v1/cameras/{camera_id}/connect` | Mulai kamera |
| POST | `/internal/v1/cameras/{camera_id}/disconnect` | Hentikan kamera |
| POST | `/internal/v1/cameras/{camera_id}/reconnect` | Sambungkan ulang |
| GET | `/internal/v1/cameras/{camera_id}/status` | Status kamera dan capture |
| GET | `/internal/v1/cameras/{camera_id}/frame.jpg` | Ambil frame preview terbaru |
| POST | `/internal/v1/cameras/{camera_id}/capture` | Simpan frame terbaru secara manual |
| WebSocket | `/internal/v1/cameras/{camera_id}/stream/ws?token={jwt}` | Preview stream |

Contoh request HTTP berautentikasi di PowerShell:

```powershell
$token = "<jwt-dari-backend>"
Invoke-RestMethod `
  -Uri "http://localhost:8001/internal/v1/cameras/cam-top/status" `
  -Headers @{ Authorization = "Bearer $token" }
```

Token WebSocket dikirim melalui query parameter. Reverse proxy harus menghindari
pencatatan query string dan header `Authorization`/`Cookie` agar token tidak
masuk access log. Gunakan token berumur pendek.

## Capture dan batas deteksi

Capture otomatis menyimpan frame pemicu sebagai JPEG beresolusi asli, dengan
lingkaran merah untuk lubang dan kotak oranye untuk cekung. Capture manual
menggunakan frame terakhir yang selesai diproses beserta hasil deteksinya. Jika
tidak ada cacat yang diterima pada frame tersebut, JPEG disimpan tanpa penanda.
File JPEG dan sidecar JSON ditulis atomik ke `CAPTURE_STORAGE_PATH`,
dikelompokkan per kamera dan tanggal. Route capture manual dilindungi JWT dan
menerapkan rate limit.

Gate pengukuran lubang adalah **0.4 mm**. Gate cekung tetap 4 mm minimum dan
50 mm maksimum; aturan resolusi kalibrasi tetap berbasis cacat 4 mm. Gate 0.4 mm
bukan bukti bahwa kamera dapat melihat lubang sekecil itu: pada skala sekitar
1.95 px/mm, 0.4 mm lebih kecil dari satu pixel. Sensitivitas nyata perlu
divalidasi dengan gambar berlabel dan ukuran ruler untuk tiap kamera, zona,
serta kondisi pencahayaan.

### Notifikasi email melalui Mailpit

Untuk mengirim notifikasi setelah JPEG berhasil disimpan, isi `.env`:

```text
CAPTURE_EMAIL_ENABLED=true
CAPTURE_EMAIL_SMTP_HOST=127.0.0.1
CAPTURE_EMAIL_SMTP_PORT=1025
CAPTURE_EMAIL_FROM=cv-service@example.test
CAPTURE_EMAIL_TO=inspection@example.test
```

Pisahkan beberapa alamat penerima dengan koma. Restart CV Service setelah
mengubah konfigurasi. Buka inbox Mailpit di `http://localhost:8025`.

Capture otomatis dan manual sama-sama mengirim satu email berisi lampiran
JPEG yang tersimpan, ID kamera, dan waktu capture. Jika ada deteksi, email juga
memuat jenis dan ukuran cacat. Worker email terpisah menyimpan antrean di
`CAPTURE_STORAGE_PATH/.email-outbox` dan mencoba kembali setiap lima detik saat
SMTP bermasalah. Pertahankan file JPEG selama notifikasinya masih mengantre.

## Test dan benchmark lokal

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m compileall -q core provider main.py tests
.\.venv\Scripts\python.exe tests\manual_r03_benchmark.py --frames 60
```

Benchmark memakai video sintetis secara default, atau video lokal dari variabel
`R03_BENCH_TOP_VIDEO` dan `R03_BENCH_BOTTOM_VIDEO`. Hasilnya bukan bukti akurasi
deteksi pada kamera production.

# PRD --- Computer Vision Service

**Project:** UPVC Roof Surface Inspection System\
**Version:** 0.1 --- Draft\
**Date:** 5 November 2026

## 1. Overview

Computer Vision Service (CV Service) adalah service Python mandiri untuk
mengelola koneksi kamera EZVIZ melalui RTSP, membaca video/frame,
menyediakan preview, mengambil dan menyimpan gambar, serta menjalankan
inference AI pada tahap lanjutan.

Service ini terpisah dari Backend API (NestJS). Backend mengelola user,
hak akses, kamera sebagai data bisnis, sesi inspeksi, metadata dataset,
dan dashboard API. CV Service hanya menangani perangkat video dan
pemrosesan gambar. Frontend tidak mengakses CV Service atau RTSP secara
langsung; semua perintah operasional melewati Backend.

## 2. Tujuan

-   Membuka dan mempertahankan RTSP stream kamera di LAN.
-   Menyediakan status koneksi kamera dan status stream.
-   Menyediakan preview untuk dashboard.
-   Mengambil frame manual dan menyimpannya ke persistent storage.
-   Mengirim metadata capture ke Backend.
-   Menyediakan heartbeat dan health check.
-   Menyiapkan interface inference YOLO/Anomalib tanpa mewajibkan AI
    pada MVP.

## 3. Scope

### MVP

1.  Satu kamera EZVIZ H3c untuk pilot.
2.  RTSP connection, frame reading, reconnect.
3.  Camera/stream status.
4.  Preview stream lokal.
5.  Manual capture.
6.  Penyimpanan JPEG ke disk/NAS.
7.  Callback metadata capture ke Backend.
8.  Internal API, autentikasi service-to-service, logging, health check.
9.  Docker deployment dan persistent volume.

### Out of scope

-   User login, role, dan manajemen akun.
-   Master produk, shift, karyawan, dan transaksi produksi.
-   Training model AI.
-   Kontrol PLC/conveyor/reject machine.
-   Keputusan kualitas final tanpa validasi QC.
-   Akses database Backend secara langsung.

### Later phase

-   Interval/scheduled capture dan sensor trigger.
-   Multi-camera.
-   YOLO detection/segmentation atau Anomalib.
-   Model versioning dan inference queue.
-   WebRTC untuk banyak viewer atau latensi rendah.

## 4. Arsitektur

``` text
Frontend Dashboard
       |
       v
Backend API (NestJS) ---- PostgreSQL
       |
       | Internal REST commands / callbacks
       v
+---------------------------------------+
| Computer Vision Service (FastAPI)     |
| Camera Manager                        |
| RTSP Client -> Frame Buffer            |
|                  |                     |
|          +-------+-------+             |
|          v               v             |
|       Preview          Capture         |
|                          |              |
|                    Image Storage       |
|                          |              |
|                   Inference (future)   |
+--------------------------+------------+
                           |
                         RTSP/LAN
                           |
                       EZVIZ H3c

Image files -> persistent disk / NAS
```

### Prinsip desain

-   Satu RTSP reader aktif per kamera.
-   Preview dan capture menggunakan frame buffer/pipeline yang sama.
-   Jangan membuka koneksi RTSP baru untuk setiap request capture.
-   Frame buffer dibatasi agar penggunaan RAM stabil.
-   Reconnect menggunakan bounded exponential backoff.
-   Kegagalan satu kamera tidak boleh menghentikan service atau kamera
    lain.
-   CV Service tidak mengakses database Backend secara langsung.
-   Backend menjadi sumber utama metadata bisnis.

## 5. Teknologi

  Area               Teknologi
  ------------------ ----------------------------------
  Language           Python 3.11+
  Internal API       FastAPI + Uvicorn
  Video              OpenCV
  Validation         Pydantic
  HTTP client        httpx
  Logging            Python logging / structured JSON
  Testing            pytest
  Deployment         Docker Compose
  Preview MVP        MJPEG
  Future streaming   MediaMTX/WebRTC jika dibutuhkan

Jika decoding RTSP dengan OpenCV tidak stabil, evaluasi FFmpeg/GStreamer
sebagai backend decoding tanpa mengubah kontrak API.

## 6. Struktur Repository

``` text
cv-service/
├── README.md
├── PRD-CV-Service.md
├── Dockerfile
├── pyproject.toml
├── .env.example
├── .gitignore
├── app/
│   ├── main.py
│   ├── api/
│   │   ├── dependencies.py
│   │   └── routes/
│   │       ├── health.py
│   │       ├── cameras.py
│   │       ├── streams.py
│   │       └── captures.py
│   ├── core/
│   │   ├── config.py
│   │   ├── logging.py
│   │   └── security.py
│   ├── schemas/
│   │   ├── camera.py
│   │   ├── capture.py
│   │   └── events.py
│   ├── services/
│   │   ├── camera_manager.py
│   │   ├── rtsp_client.py
│   │   ├── frame_buffer.py
│   │   ├── capture_service.py
│   │   ├── image_storage.py
│   │   ├── backend_client.py
│   │   └── inference_service.py
│   └── workers/
│       ├── heartbeat_worker.py
│       └── reconnect_worker.py
├── tests/
│   ├── unit/
│   └── integration/
└── storage/                 # runtime volume; jangan commit file gambar
    └── captures/
```

## 7. Konfigurasi

Contoh `.env.example`:

``` env
APP_ENV=development
APP_HOST=0.0.0.0
APP_PORT=8001
LOG_LEVEL=INFO

BACKEND_BASE_URL=http://backend:3000/api/v1
CV_SERVICE_API_KEY=replace_me
BACKEND_SERVICE_TOKEN=replace_me
HEARTBEAT_INTERVAL_SECONDS=15

CAMERA_ID=camera-line-1
CAMERA_RTSP_URL=rtsp://admin:replace_me@192.168.0.86:554/ch1/main

CAPTURE_STORAGE_PATH=/data/captures
JPEG_QUALITY=90
RTSP_OPEN_TIMEOUT_SECONDS=10
RTSP_READ_TIMEOUT_SECONDS=10
RTSP_RECONNECT_INITIAL_SECONDS=2
RTSP_RECONNECT_MAX_SECONDS=30
```

Untuk multi-camera, konfigurasi sebaiknya diambil dari Backend melalui
endpoint internal terautentikasi atau file konfigurasi terproteksi,
bukan menambah environment variable bernomor tanpa batas. Jangan commit
credential atau verification code ke Git dan jangan menulis RTSP URL
lengkap ke log.

## 8. Tanggung Jawab Komponen

  Komponen            Tanggung jawab
  ------------------- -------------------------------------------------
  FastAPI             Internal HTTP API dan lifecycle service
  Camera Manager      Membuat/menghentikan pipeline kamera
  RTSP Client         Membuka stream, membaca frame, reconnect
  Frame Buffer        Menyediakan frame terbaru untuk preview/capture
  Capture Service     Mengambil frame dan membuat capture ID
  Image Storage       Menyimpan file secara aman dan atomik
  Backend Client      Mengirim heartbeat dan metadata/event
  Inference Service   Menjalankan model pada fase lanjutan
  Health Monitor      Memantau status service dan kamera

## 9. Internal API

Semua endpoint ini internal, tidak boleh diekspos langsung ke internet.
Base path: `/internal/v1`. Wajib memakai autentikasi service-to-service.

  Method   Endpoint                             Fungsi
  -------- ------------------------------------ -----------------------------
  GET      `/health/live`                       Proses hidup
  GET      `/health/ready`                      Kesiapan menerima pekerjaan
  GET      `/health/status`                     Status komponen
  POST     `/cameras/{cameraId}/connect`        Mulai pipeline
  POST     `/cameras/{cameraId}/disconnect`     Hentikan pipeline
  POST     `/cameras/{cameraId}/reconnect`      Minta reconnect
  GET      `/cameras/{cameraId}/status`         Status kamera/stream
  GET      `/cameras/{cameraId}/preview.mjpg`   Preview MJPEG MVP
  POST     `/cameras/{cameraId}/captures`       Ambil frame saat ini
  GET      `/captures/{captureId}`              Status capture

Contoh status kamera:

``` json
{
  "cameraId": "camera-line-1",
  "connectionStatus": "connected",
  "streamStatus": "streaming",
  "lastFrameAt": "2026-11-05T09:00:00+07:00",
  "frameWidth": 1920,
  "frameHeight": 1080,
  "fpsObserved": 15
}
```

Contoh capture request dari Backend:

``` json
{
  "sessionId": "session-uuid",
  "label": "normal",
  "requestedBy": "operator-user-id",
  "metadata": {
    "productCode": "UPVC-ROOF-001",
    "notes": "Sampel awal shift pagi"
  }
}
```

Contoh response:

``` json
{
  "captureId": "capture-uuid",
  "status": "saved",
  "capturedAt": "2026-11-05T09:00:00+07:00",
  "image": {
    "storageKey": "captures/2026/11/05/capture-uuid.jpg",
    "width": 1920,
    "height": 1080,
    "sizeBytes": 284120,
    "contentType": "image/jpeg"
  }
}
```

CV Service mengirim callback ke Backend: -
`POST /internal/cv/heartbeat` - `POST /internal/captures/events` -
`POST /internal/inspections/results` (future)

Contoh event capture:

``` json
{
  "eventId": "event-uuid",
  "eventType": "capture.saved",
  "captureId": "capture-uuid",
  "cameraId": "camera-line-1",
  "sessionId": "session-uuid",
  "capturedAt": "2026-11-05T09:00:00+07:00",
  "file": {
    "storageKey": "captures/2026/11/05/capture-uuid.jpg",
    "width": 1920,
    "height": 1080,
    "sizeBytes": 284120
  },
  "label": "normal"
}
```

Backend harus memproses event secara idempotent menggunakan `eventId`
atau `captureId`. `requestedBy` adalah metadata dari Backend setelah
user diotorisasi; CV Service tidak mengautentikasi user aplikasi.

## 10. Live Preview

MVP dapat memakai MJPEG untuk satu kamera dan sedikit viewer di LAN.
Browser umumnya tidak dapat memutar RTSP secara native. RTSP hanya
digunakan antara kamera dan CV Service.

Preview harus dilindungi melalui reverse proxy atau mekanisme akses
terbatas. Jangan menampilkan RTSP URL atau credential di frontend. Jika
jumlah viewer/latensi meningkat, evaluasi MediaMTX/WebRTC. Jangan
mengirim frame video sebagai JSON melalui Backend API.

## 11. Penyimpanan Gambar

-   Simpan gambar di persistent volume atau NAS, bukan sebagai BLOB
    database.
-   Backend menyimpan metadata dan referensi `storageKey`.
-   Jangan mengirim absolute host path kepada Backend.
-   Gunakan folder berdasarkan tanggal.
-   Tulis ke file sementara, flush/close, lalu rename agar penulisan
    atomik.
-   Jika penyimpanan gagal, jangan kirim event `capture.saved`.
-   Terapkan backup, retensi, dan monitoring kapasitas.

Contoh:

``` text
/data/captures/2026/11/05/capture-uuid.jpg
```

## 12. Status dan Reliability

Status kamera: - `disconnected` - `connecting` - `connected` -
`streaming` - `reconnecting` - `error`

Status service: - `starting` - `ready` - `degraded` - `stopping`

Persyaratan: 1. Connection dan read memiliki timeout. 2. Read gagal
memicu reconnect dengan jeda bertahap dan batas maksimum. 3. Jangan
retry dalam tight loop. 4. Frame lama tidak boleh dianggap sebagai live
frame. 5. Capture ditolak/gagal jika tidak ada frame baru yang valid. 6.
Shutdown harus melepas VideoCapture dan worker. 7. Error satu kamera
diisolasi dari kamera lain. 8. Liveness service tetap sehat meskipun
kamera offline; status kamera dilaporkan terpisah.

## 13. Inference AI --- Tahap Lanjutan

Inference dipisahkan dari RTSP capture agar model dapat diganti tanpa
mengubah pipeline kamera.

Interface konseptual:

``` python
class InferenceProvider:
    def load_model(self, model_path: str) -> None:
        ...

    def predict(self, image):
        ...

    def health(self) -> dict:
        ...
```

Hasil inference minimal berisi: - captureId - modelName dan
modelVersion - result: `normal`, `ng`, atau `uncertain` - confidence -
detections (bounding box/mask jika tersedia) - processingTimeMs -
inferredAt

Training model bukan tanggung jawab runtime CV Service. Training dan
evaluasi dilakukan melalui workflow terpisah.

## 14. Keamanan

-   Autentikasi service-to-service pada internal API.
-   Batasi akses jaringan hanya untuk Backend dan reverse proxy yang
    diizinkan.
-   Jangan kirim RTSP credential/verification code ke frontend.
-   Redaksi secret dari log dan error.
-   Validasi camera ID, label, dan metadata capture.
-   Batasi path file pada storage root untuk mencegah path traversal.
-   Batasi jumlah viewer dan laju request capture.
-   Simpan secret di environment/secret store, bukan source code.
-   Gunakan TLS jika melewati jaringan yang tidak tepercaya.

## 15. Observability

Log terstruktur minimal memuat timestamp, level, service/version,
cameraId, captureId, requestId, event, durationMs, errorCode. Jangan
pernah mencatat credential.

Metrik: - camera connection state - timestamp frame terakhir - observed
FPS - reconnect count - capture success/failure - capture latency -
storage write latency - storage free capacity - preview viewer count

## 16. Testing

**Unit test** - Validasi konfigurasi dan redaksi secret. - Pemeriksaan
frame freshness. - Pembuatan capture ID. - Storage success/failure. -
Retry/backoff. - Callback retry dan idempotency.

**Integration test** - Buka test RTSP stream dan decode frame. - Simpan
JPEG dan verifikasi dimensi. - Kirim event ke mock Backend. -
Simulasikan stream putus dan pulih. - Restart container dan pastikan
file persisten.

**Pilot produksi** - Jalankan stream selama durasi yang disepakati. -
Ukur CPU, RAM, bandwidth, FPS, dropped frames. - Uji reconnect setelah
kamera/jaringan restart. - Uji capture saat preview aktif. - Evaluasi
sudut kamera, jarak, dan pencahayaan.

## 17. Acceptance Criteria MVP

1.  Service start dan health endpoint merespons.
2.  CV Service berhasil membaca RTSP stream.
3.  Status koneksi kamera dan stream dilaporkan terpisah.
4.  Preview dan capture memakai satu RTSP reader.
5.  Preview dapat dilihat melalui jalur dashboard yang terlindungi.
6.  Capture menghasilkan JPEG valid pada persistent storage.
7.  Metadata/event capture diterima Backend.
8.  Kegagalan capture dilaporkan sebagai gagal.
9.  Stream reconnect setelah gangguan jaringan sementara.
10. Backend dan CV Service dapat restart secara independen.
11. Credential tidak muncul pada response atau log.
12. Unit dan integration test mencakup stream, capture, dan storage.

## 18. Tahapan Implementasi

### Phase 1 --- RTSP proof of concept

-   Buat project Python.
-   Hubungkan EZVIZ H3c melalui RTSP.
-   Baca dan tampilkan frame OpenCV.
-   Ukur stabilitas dan FPS.
-   Simpan satu gambar uji.

### Phase 2 --- Service foundation

-   Tambahkan FastAPI, config, logging, health endpoint.
-   Implementasi Camera Manager dan RTSP lifecycle.
-   Tambahkan reconnect.
-   Buat Dockerfile dan persistent volume.

### Phase 3 --- Capture & Backend integration

-   Endpoint capture.
-   Atomic image storage.
-   Backend client, heartbeat, capture event.
-   Internal authentication dan idempotency.

### Phase 4 --- Preview & pilot

-   Preview MJPEG.
-   Hubungkan melalui reverse proxy.
-   Uji preview bersamaan dengan capture.
-   Uji stabilitas dan penggunaan resource di area produksi.

### Phase 5 --- AI inference

-   Implementasi model provider.
-   Benchmark YOLO dan Anomalib pada dataset representatif.
-   Integrasikan inference worker.
-   Kirim hasil dan versi model ke Backend.

## 19. Open Decisions

Sebelum produksi, konfirmasi: 1. Model suffix dan firmware EZVIZ H3c
serta dukungan RTSP. 2. RTSP sudah benar-benar berhasil dibuka di
VLC/OpenCV; port 554 terbuka saja belum membuktikan stream valid. 3.
Spesifikasi PC/server: CPU, RAM, GPU, OS, disk. 4. Resolusi, FPS, jarak,
sudut, dan pencahayaan kamera. 5. Produk diam atau bergerak di conveyor.
6. Jumlah kamera dan concurrent dashboard viewers. 7. Disk lokal atau
NAS serta retensi file. 8. Capture manual, interval, atau trigger
sensor.

## 20. Rekomendasi MVP

Mulai dengan satu kamera, satu RTSP reader, OpenCV, FastAPI, preview
MJPEG untuk sedikit viewer LAN, manual capture, local persistent
storage, dan callback metadata ke Backend. Jangan implementasikan AI
inference sebelum capture pipeline stabil dan dataset cukup
representatif.

**Catatan status awal:** kamera saat ini dapat di-ping dari PC dan TCP
port 554 terbuka. Hal tersebut membuktikan keterjangkauan jaringan/port,
bukan keberhasilan decoding RTSP. Validasi RTSP stream tetap menjadi
acceptance test Phase 1.

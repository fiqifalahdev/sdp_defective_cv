# AGENTS.md - CV Camera Defect Detection System

## 1. Overview / Problem Statements

Computer Vision Service for camera defect detection on UPVC roof surfaces. Service handles RTSP camera connections, frame capture, preview, and preprocessing for AI inference.

**Problem Statement:**
- Surface defect detection currently relies on manual operator inspection, which is prone to missed defects (especially small holes/dents), variable lighting conditions, and production speed limitations.
- No automated system exists to consistently capture and classify surface defects across production shifts.
- Existing camera infrastructure (EZVIZ H3c) streams RTSP but lacks structured capture, metadata, and integration with backend systems.

**Current Architecture Gaps:**
- Backend API (NestJS) and CV Service are separate but need coordinated operation
- No authentication on CV Service internal endpoints
- No standardized metadata capture flow from camera to dataset
- Manual processes for status monitoring and capture management

## 2. Goals & Success Metrics

**Primary MVP Goals:**
1. Service starts and health endpoints respond (liveness/readiness/status)
2. CV Service reads RTSP stream successfully from EZVIZ H3c camera
3. Camera and stream status reported separately (connection vs streaming)
4. Preview and capture use single RTSP reader pipeline
5. Preview accessible via protected dashboard path with JWT auth
6. Capture produces valid JPEG to persistent storage
7. Metadata/event capture received by Backend API
8. Capture failures reported as failed (not silently swallowed)
9. Stream reconnect after temporary network disruption
10. Backend and CV Service can restart independently
11. Credentials (RTSP password) not in response or logs
12. Unit and integration tests cover stream, capture, and storage

**Success Metrics:**
- RTSP stream stability: >95% uptime during production shifts
- Capture latency: <2s from request to saved JPEG
- Authentication: 100% of camera endpoints protected, 0% unauthenticated access
- Test coverage: ≥80% on stream, capture, and storage modules
- Memory: Frame buffer <100MB under sustained operation

## 3. Target User & User Stories/Flows

**Primary Users:**
- **Operator**: Monitors live stream status; system automatically captures when defects detected. No manual interaction required for capture.
- **Supervisor**: Monitors dashboard, reviews capture history, manages camera config, watches NG trend analysis
- **Admin**: Registers cameras, configures service, manages users and roles, monitors system health

**User Stories/ flows:**

| User | Story |
|------|-------|
| Operator | "I login to dashboard and view live camera stream" |
| Operator | "System automatically captures JPEG when hole/dent detected and saves to storage" |
| Operator | "I see live preview from camera in the dashboard" |
| Supervisor | "I can check camera status and stream health from the dashboard" |
| Supervisor | "I review capture history and NG trend reports" |
| Admin | "I add a new camera via the backend and it becomes available to operators" |
| Admin | "I receive JWT token from backend and use it to access CV Service endpoints" |

**Automatic Capture Flow:**
```
CV Service Camera Pipeline → defect detection (blackhat/sobel) → if hole/dent detected → capture JPEG → save to storage → send metadata to Backend API
```

**Authentication Flow:**
1. Admin logs into Backend API → receives JWT access token
2. Client calls CV Service internal endpoints with `Authorization: Bearer <token>`
3. CV Service validates token via HS256 using `cv_service_api_key`
4. Health endpoints remain public for monitoring/load balancer checks

## 4. Requirements & Scope

### 4.1 In Scope — MVP

| ID | Requirement |
|----|------------|
| FR-01 | Admin dapat mengelola kamera |
| FR-02 | Sistem menampilkan status konektivitas kamera |
| FR-03 | CV Service dapat membuka RTSP stream |
| FR-04 | Sistem otomatis menangkap frame ketika terdeteksi lubang/cekung |
| FR-05 | Capture menghasilkan JPEG valid ke storage |
| FR-06 | Gambar memiliki label normal/NG/uncertain (auto-detected) |
| FR-07 | Dashboard dapat melihat daftar dan detail gambar |
| FR-08 | Sistem menyimpan metadata capture ke backend |
| FR-09 | Kredensial kamera tidak tampil di response/log |
| FR-10 | Autentikasi JWT pada endpoint kamera internal |
| FR-11 | Health check endpoint publik untuk monitoring |
| FR-12 | Stream reconnect setelah gangguan jaringan |

### 4.2 Out of Scope — MVP

- Kontrol otomatis mesin produksi atau conveyor
- Penolakan produk otomatis (reject mechanism)
- Training model AI langsung dari dashboard
- Multi-camera synchronization
- User role-based access control (hanya admin untuk sekarang)
- Penentuan kualitas produk final tanpa validasi operator
- Akses database backend secara langsung dari frontend
- Manual capture by operator (capture done automatically by system)

### 4.3 Later Phase (Post-MVP)

- Inference model YOLO/Anomalib
- Deteksi dan lokalisasi area cacot
- Riwayat hasil inspeksi dan tren NG
- Notifikasi jika tingkat NG melewati ambang batas
- Multi-line dan multi-camera
- Integrasi PLC/SCADA
- Analitik prediktif proses produksi

### 4.4 Non-Functional Requirements

- Backend dan CV Service dapat dijalankan, dihentikan, dan diperbarui secara terpisah
- Kegagalan CV Service tidak membuatBackend API ikut berhenti
- CV Service memiliki mekanisme reconnect dan timeout
- File gambar tidak hilang ketika container direstart
- API menggunakan autentikasi dan otorisasi
- Credential kamera tidak ditampilkan di dashboard atau log
- Semua service menyediakan health check
- Log memiliki timestamp dan correlation/request ID
- Pengambilan frame tidak menyebabkan memory terus meningkat
- Resolusi, FPS, dan interval capture dapat dikonfigurasi
- Sistem harus dapat berjalan di jaringan lokal pabrik tanpa ketergantungan cloud

## 4.5 FFmpeg Capture Service (New)

**Separate service module for frame capture during RTSP streaming:**

**Purpose:** Capture raw frames from RTSP stream while camera is actively streaming. Images captured are from raw stream (not pre-processed/calculated frames).

**Location:** `provider/ffmpeg_capture.py` - separate module from main camera pipeline

**Key Features:**
- Runs as independent process/thread during camera streaming
- Captures frames at configurable FPS interval
- Saves raw JPEG frames to persistent storage
- Does NOT apply blackhat/sobel processing (pre-processing done separately in camera_pipeline)
- Provides frame capture API: `capture_frame()` returns raw JPEG bytes
- Supports start/stop control via internal API
- Configurable: capture interval, JPEG quality, storage path

**Data Flow:**
```
RTSP Stream → FFmpeg Capture Service (raw frame extraction) → JPEG Storage → Metadata → Backend API
                                    ↑
                            Camera Pipeline (blackhat/sobel pre-processing separate)
```

### 4.1 In Scope — MVP (Updated)

| ID | Requirement |
|----|------------|
| FR-04 | Sistem otomatis menangkap frame ketika terdeteksi lubang/cekung *(via FFmpeg Capture Service)* |

## 5. Design, Risks, & Open Questions

### 5.1 Design Decisions

**Authentication Design:**
- JWT Bearer token via `Authorization: Bearer <token>` header
- Secret key from `.env` `cv_service_api_key` using HS256 algorithm
- Health endpoints public; all camera endpoints require valid token
- WebSocket authentication via `?token=<jwt>` query parameter

**Camera Pipeline Design:**
- Single RTSP reader per camera (no new connection per request)
- FFmpeg Capture Service extracts raw frames independently from OpenCV pipeline
- Preview and capture share same RTSP source but have separate frame processing paths
- MJPEG preview endpoint for dashboard
- Atomic JPEG capture to persistent storage via FFmpeg service
- Blackhat/sobel pre-processing done in Camera Pipeline, NOT in FFmpeg Capture Service

**Data Flow:**
```
RTSP Stream
       ↓
Camera Pipeline (OpenCV) → blackhat/sobel pre-processing → defect detection
       ↓
FFmpeg Capture Service → raw JPEG frames → storage → metadata → Backend API
       ↑
   preview MJPEG endpoint

Operator → Backend API (JWT auth) → CV Service internal endpoints
```

### 5.2 Risks

| Risk | Impact | Mitigation |
|------|--------|------------|
| RTSP stream unstable | Captures fail, dashboard preview breaks | Reconnect with exponential backoff, heartbeat monitoring, timeout configuration |
| Kamera tidak mendukung fitur tertentu | Feature gaps in defect detection | Validasi model/firmware dan uji protokol sebelum commit |
| Cacat sulit terlihat | High false negative rate | Evaluasi posisi kamera, lensa, pencahayaan, sudut; guideline annotasi |
| Dataset tidak representatif | Model bias, poor production performance | Ambil sampel lintas produk, shift, dan kondisi; review berkala |
| Label tidak konsisten | Training data quality issues | Guideline anotasi dan review sampel antar annotator |
| False negative tinggi | Cacat terlewat produksi | Prioritaskan recall NG dan evaluasi threshold; QC review |
| Storage cepat penuh | Service berhenti, data loss | Retensi, monitoring kapasitas, NAS dengan ruang tape backup |
| CV Service berhenti | All camera feeds stop | Restart policy, health monitoring, liveness service tetap sehat |
| FFmpeg capture gagal | Missing frames in dataset | Fallback to OpenCV capture, alert admin, retry mechanism |
| Kredensial terekspos | Security breach | Redaksi secret dari log, simpan di environment/secret store, jangan commit .env |
| FFmpeg service overloaded | Memory/CPU exhaustion | Configurable FPS limit, frame buffer size monitoring |

### 5.3 Open Questions / Decisions Needed

1. **Kamera configuration**: Satu EZVIZ H3c untuk pilot, atau berapa banyak kamera initial?
2. **PC inspeksi spesifikasi**: CPU, RAM, GPU, OS, dan lokasi penyimpanan?
3. **Database**: PostgreSQL atau perusahaan memiliki database standar?
4. **Frontend**: React/Vue dashboard yang sudah ada atau perlu dibangun dari nol?
5. **Penyimpanan**: Disk lokal PC, NAS, atau object storage?
6. **Pengambilan gambar**: Automatic trigger by defect detection, atau interval timer?
7. **Inspeksi**: Kamera melihat produk diam atau bergerak di conveyor?
8. **Live view berapa banyak user**: Seberapa banyak pengguna dashboard yang perlu stream bersamaan?
9. **Model AI timing**: Kapan diintegrasikan setelah capture pipeline stabil?
10. **Retensi file**: Seberapa lama simpan capture sebelum arsip/hapus?
11. **FFmpeg interval**: FPS berapa untuk capture otomatis?
12. **Processing separation**: Pastikan blackhat/sobel tidak berjalan di FFmpeg service?

**Decision Priorities for Phase 1:**
- Start dengan satu kamera, satu RTSP reader
- OpenCV + FastAPI untuk pipeline + FFmpeg service untuk capture
- Preview MJPEG untuk sedikit viewer LAN
- Auto-capture triggered by defect detection (blackhat/sobel)
- Local persistent storage
- Callback metadata ke Backend
- AI inference setelah capture pipeline stabil dan dataset cukup representatif

**Status Awal:**
- Kamera dapat di-ping dari PC dan TCP port 554 terbuka
- Hal tersebut membuktikan keterjangkauan jaringan/port, bukan keberhasilan decoding RTSP
- Validasi RTSP stream menjadi acceptance test Phase 1
- FFmpeg service separate dari OpenCV pipeline untuk captured frames raw
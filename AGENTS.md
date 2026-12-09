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
2. Client calls CV Service internal endpoints with `Authorization: Bearer <token>` (WebSocket: `?token=<jwt>`)
3. CV Service calls the backend introspection endpoint `POST {INTROSPECTION_BASE_URL}{INTROSPECTION_PATH}` (default `/introspect`) with `X-Service-Token` and `JWT-Token: Bearer <jwt>`. A token is authoritative only when the response is `success: true` with `data.active: true` and a non-empty `data.sub` (used as the user id). No local signature check is performed.
4. Invalid/revoked tokens and malformed backend responses are fail-closed 401; backend unavailability (timeout, 5xx, 429, config error) is 503 for every camera route and WS 1013. Health endpoints remain public for monitoring/load balancer checks.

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

## 4.5 FFmpeg Capture Service (R03: trigger-driven)

**Location:** `provider/ffmpeg_capture.py` — now `FrameCaptureWriter`, still separate from the detection pipeline.

**Purpose:** Save the exact frame that caused an accepted hole/dent detection, at source resolution with defect markings. `cv2.VideoCapture` is constructed only by `FreshCameraStream`, once per camera. There is no interval/FPS capture path.

**Key Features:**
- One writer thread per camera with a bounded queue (`CAPTURE_QUEUE_MAX`, default 4), a cooldown gate (default 5 s) and a `(streamEpoch, frameSeq)` dedup guard.
- The pipeline draws the accepted defect markings on a source-resolution copy of the triggering `FramePacket.bgr` and encodes that copy as JPEG. The preview uses a separate processed array.
- Atomic write (temp file + `fsync` + `os.replace`) and a JSON sidecar with mm measurements; no URL, token or credential in either.
- Counters for written / suppressed / dropped / failed triggers; every submitted trigger has a terminal counter.
- Manual capture uses the latest processed packet and its matching detections. The protected API route bypasses cooldown but respects the per-minute rate limit.

**Data Flow:**
```
FreshCameraStream (1 RTSP handle/camera) → FramePacket
        → SurfaceDetector (blackhat/sobel, mm gates) → accepted defect
        → mark the same frame at source resolution → FrameCaptureWriter → JPEG + JSON sidecar
```

### 4.1 In Scope — MVP (Updated)

| ID | Requirement |
|----|------------|
| FR-04 | Sistem otomatis menangkap frame ketika terdeteksi lubang/cekung *(via FFmpeg Capture Service)* |

## 5. Design, Risks, & Open Questions

### 5.1 Design Decisions

**Authentication Design:**
- JWT Bearer token via `Authorization: Bearer <token>` header (HTTP routes) or `?token=<jwt>` query parameter (WebSocket)
- The backend introspection endpoint is the single authority: CV Service sends `X-Service-Token` + `JWT-Token: Bearer <jwt>` to `{INTROSPECTION_BASE_URL}{INTROSPECTION_PATH}` (default `/introspect`). A token is accepted only when the 200 response is `success: true`, `data` is an object, `data.active is true` and `data.sub` is a non-empty string (the user id); `message` is ignored and no top-level `active`/`sub` fallback exists. No local signature verification is performed.
- Invalid/revoked tokens, malformed responses and malformed tokens fail closed with a generic 401 (WS 1008); backend unavailability is 503 (WS 1013) for **every** camera route — there is no read-only exception for `frame.jpg` or status.
- Health endpoints are public and never call introspection (FR-11). `cv_service_api_key` is no longer an authorisation control; it is retained only for configuration backward compatibility.
- Deployment runbook (WS token in query string): the reverse proxy must log only `$uri` (no query string) and must never log `Authorization`/`Cookie` headers. Prefer short-lived tokens; moving the token to `Sec-WebSocket-Protocol` is a follow-up round.

**Camera Pipeline Design (R03 — two-camera trial):**
- One process owns a registry of exactly 2 cameras (top/bottom), extensible to N; one `CameraSession` per camera owns its reader, detector, writer, counters and viewer cap.
- Exactly one `cv2.VideoCapture` per camera, created only by `FreshCameraStream`; capture and preview never open another handle.
- Preview and capture use the same raw `FramePacket`. The capture JPEG contains defect markings at source resolution, and the preview uses a separate processed array.
- Blackhat/sobel pre-processing and mm measurement live in `SurfaceDetector`; the capture writer never runs detection.
- Physical gates are constant: hole diameter ≥ 0.4 mm, dent short extent ≥ 4 mm, dent long extent ≤ 50 mm (holes are not capped). Hole and dent minima are separate constants (`HOLE_MIN_DIAMETER_MM`, `MIN_DEFECT_MM`); changing the hole gate does not move the dent thresholds or the 4 mm calibration-resolution safety rule. Each camera has its own validated px/mm calibration; production fails closed without real calibration. The 0.4 mm hole gate is a measurement floor, not proven imaging sensitivity: at typical full-width scales a 0.4 mm hole is sub-pixel and cannot reach the black-hat measurement; the empirical segmentation floor must be verified with labelled real frames.
- MJPEG preview endpoint for dashboard; atomic JPEG capture with sidecar to persistent storage.
- All camera routes still require backend introspection; health routes stay public.
- Detector enablement (`detect_holes`/`detect_dents`) is configuration, never a gate change: per camera via the `detection` block of `CAMERAS_CONFIG_JSON`, globally via `DETECT_HOLES`/`DETECT_DENTS` on the legacy development-only single-camera path. The 0.4 mm / 4 mm / 50 mm gates stay in `core/detection.py`. A holes-only deployment deliberately loses dent recall; it is a trial mode, reverted with one env line.

**Data Flow:**
```
RTSP Stream (cam-top)  → CameraSession(top)    → SurfaceDetector(cal A) ─┐
RTSP Stream (cam-bottom) → CameraSession(bottom) → SurfaceDetector(cal B) ─┤
                                                                          ├─ trigger → marked source frame → FrameCaptureWriter → JPEG + sidecar
                                                                          └─ annotated frame → protected frame.jpg / WS preview

Operator → Backend API (JWT auth) → CV Service internal endpoints
```

**Calibration protocol (field engineer, one-off per camera):**
1. Mount and focus; lock exposure / white balance / gain; stream at the production resolution and `process_width`.
2. Photograph a steel ruler lying in the sheet plane at crest and valley depth; measure ≥ 500 mm of ruler pixels at left / centre / right in the processed frame. Record each position in `calibration.positions_mm`.
3. Compute `px_per_mm` at every position. Spread `max/min ≤ 1.10` → one global scale; `1.10–1.20` → global scale plus zone map; `> 1.20` → zone map required (production startup fails without it).
4. Record `method`, `validated_at` and `process_width_at_calibration`; it must equal the camera's `process_width`.
5. If `4 mm × px_per_mm < 4 px`, production startup fails; `< 6 px` warns. Re-validate after any mount, lens, resolution or `process_width` change.
6. Assumptions: locally planar surface near-perpendicular to the optical axis; lens distortion small inside the ROI; locked exposure/focus/zoom; motion blur does not shorten a defect below its true size.

No real px/mm values ship with the code. `test_only: true` values exist solely for local-video tests and are rejected in production.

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
- Capture writer terpisah dari pipeline OpenCV yang menandai frame

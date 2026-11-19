# TODO — CV Service (Detailed)

Tracks `PRD-CV-Service.md`.
Current state: Phase 1 proof of concept only (`stream.py`, `main.py`,
`FreshCameraStream`). FastAPI service foundation not started.

Legend: `[ ]` todo · `[x]` done · `[~]` partial. Each task lists **what**,
**why**, and **done when** where useful.

---

## 0. Key concepts (read this first)

This explains the components named in the PRD so the tasks below make sense.

### What is a "CameraManager"?

A **CameraManager** is the single object that owns the lifecycle of every
camera pipeline. It is *not* a video reader itself — it is the supervisor.

Think of it as a registry + controller:

```
CameraManager
  ├── register(camera_id, rtsp_url)     # add a camera
  ├── connect(camera_id)                # create + start its pipeline
  ├── disconnect(camera_id)             # stop + release it
  ├── reconnect(camera_id)              # force a restart
  ├── status(camera_id)                 # connected? fps? last frame time?
  └── get_frame(camera_id)              # latest frame for capture/preview
```

Each camera gets its own **pipeline** made of:

| Component      | Job                                                        |
|----------------|------------------------------------------------------------|
| RTSP Client    | Open `VideoCapture`, read frames, detect drops             |
| Frame Buffer   | Keep only the **latest** frame (bounded, never grows)      |
| Reconnect loop | Bounded exponential backoff when read fails                |
| Status tracker | `disconnected/connecting/connected/streaming/reconnecting/error` |

**Why it exists:**

1. **One reader per camera.** The PRD says preview and capture must share one
   RTSP connection. If you opened a new `VideoCapture` inside every HTTP
   request, the camera would drop/refuse connections. CameraManager gives
   everyone the same live frame.
2. **Fault isolation.** If camera A dies, camera B and the FastAPI process keep
   running. The manager catches the error and reports `error`/`reconnecting`
   for only that camera.
3. **No stale frames.** Capture must reject old frames. The buffer stores a
   timestamp, so the manager can say "this frame is 2s old → not live".
4. **Restart without restarting the service.** Backend calls
   `POST /cameras/{id}/disconnect` then `/connect`; the manager tears down and
   rebuilds only that pipeline.
5. **One place to report status** to `/health/status` and to Backend heartbeat.

In this repo today, `FreshCameraStream` (`provider/fresh_camera_stream.py`) is
a **mini camera pipeline already** (background thread + latest frame). A
CameraManager would wrap one `FreshCameraStream` per camera, manage
start/stop/reconnect/status around it, and expose the latest frame to preview
and capture. So you are not starting from zero — you are promoting it.

### Other components (brief)

- **Frame Manager / Buffer** — holds the newest frame + timestamp. Preview and
  capture read from here. Bounded = one frame, so RAM is stable.
- **Capture Service** — given `cameraId`, grabs the latest fresh frame, makes a
  UUID, writes JPEG atomically, returns metadata.
- **Image Storage** — writes to `storage/captures/YYYY/MM/DD/<uuid>.jpg` via
  temp file + rename; returns a safe relative `storageKey`.
- **Backend Client** — sends heartbeat and `capture.saved` events to the
  NestJS backend with the service token; retries idempotently.
- **Inference Service** — later-phase model wrapper (`load_model`, `predict`,
  `health`), kept separate from capture.

### Target repository layout

```
app/
├── main.py                 # FastAPI app + startup/shutdown
├── api/
│   ├── dependencies.py     # auth, get_camera_manager()
│   └── routes/
│       ├── health.py
│       ├── cameras.py      # connect / disconnect / status / preview
│       └── captures.py     # capture + capture status
├── core/
│   ├── config.py           # Pydantic settings from .env
│   ├── logging.py          # JSON logs + secret redaction
│   └── security.py         # service-to-service auth
├── schemas/                # request/response Pydantic models
├── services/
│   ├── camera_manager.py
│   ├── rtsp_client.py
│   ├── frame_buffer.py
│   ├── capture_service.py
│   ├── image_storage.py
│   ├── backend_client.py
│   └── inference_service.py (later)
└── workers/
    ├── heartbeat_worker.py
    └── reconnect_worker.py (or handled inside camera_manager)
tests/{unit,integration}
storage/captures/
```

Migration note: keep the existing `provider/` code as the detection/preview
reference while building `app/`; move reusable logic into `app/services/`.

---

## Phase 0 — Device & Network Validation

- [ ] **Validate RTSP actually decodes.**
	What: open the stream in VLC *and* with `cv2.VideoCapture`, confirm frames arrive. 
	Why: an open TCP port 554 does not prove a valid stream. 
	Done when: a frame is saved to disk.
- [ ] **Record stream specs.** 
    What: fill a short table — resolution, FPS, codec (`h264`/`h265`), bitrate. 
    Why: sets `PROCESS_WIDTH`, CPU budget, and capture JPEG size. 
    Done when: values written in `docs/notes/camera-spec.md`.
- [ ] **Stability run.** 
    What: stream for 30+ minutes, count drops/reconnects.
    Why: decides reconnect tuning. 
    Done when: drop count recorded.
- [ ] **Verify secret handling.** 
    What: confirm the RTSP URL with password is never printed in full. 
    Why: security requirement. 
    Done when: logs show `rtsp://user:***@host` only.

## Phase 1 — RTSP Proof of Concept

- [x] Create Python project + `.venv`, install `opencv-python`, `python-dotenv`.
- [x] Connect EZVIZ H3c over RTSP (`FreshCameraStream`).
- [x] Read frames on a background thread and display them.
- [x] Reconnect loop with a fixed 2s delay (in `main.py`).
- [x] Save a test image (via `out/` debug output).
- [x] **Measure FPS / latency properly.** 
    What: log read FPS and end-to-end delay (frame timestamp → display). 
    Why: PRD Phase 1 acceptance and later detection budget. 
    Done when: numbers recorded.
- [x] **Confirm file/video playback fallback.** 
    What: point `CAMERA_RTSP_URL` to an `.mp4` and confirm the same pipeline works.
    Why: enables development without the camera. 
    Done when: file plays.

## Phase 2 — Service Foundation

### 2.1 Project/config
- [x] **Pydantic Settings** in `app/core/config.py`. 
    What: load `APP_ENV`,`APP_PORT`, `CAMERA_ID`, `CAMERA_RTSP_URL`, timeouts, storage path, backend URL/token, heartbeat interval. 
    Why: no scattered `os.getenv`.
	Done when: app fails fast on missing required vars with a clear message.
- [x] **`.env.example`** updated with every var (no secrets committed).

### 2.2 Logging
- [x] **Structured JSON logging** in `app/core/logging.py`. 
    What: fields `timestamp`, `level`, `service`, `version`, `cameraId`, `captureId`, `requestId`, `event`, `durationMs`, `errorCode`. Why: PRD observability.
- [x] **Secret redaction filter.** What: regex-scrub `rtsp://user:pass@`.
      Why: credentials must never leak. Done when: unit test asserts redaction.

### 2.3 Health endpoints
- [ ] `GET /internal/v1/health/live` → 200 if process is alive.
- [ ] `GET /internal/v1/health/ready` → 200 only when config loaded and
      manager initialized.
- [ ] `GET /internal/v1/health/status` → service status + per-camera status.
      Why: liveness must stay healthy even if cameras are offline.

### 2.4 CameraManager + RTSP client  ← the core of this phase
- [ ] **`FrameBuffer`** (`frame_buffer.py`). What: thread-safe slot holding
      `(frame, captured_at)`; `get_latest(max_age_ms)` returns `None` if stale.
      Why: preview/capture share one frame; no memory growth; no stale frames.
      Done when: unit test shows stale frame rejected.
- [ ] **`RtspClient`** (`rtsp_client.py`). What: wraps
      `FreshCameraStream`: open with timeout, background read thread, expose
      `read_latest()`, `stop()`. Why: isolates OpenCV from the API layer.
- [ ] **`CameraManager`** (`camera_manager.py`). What: dict of
      `camera_id → pipeline`; methods `connect`, `disconnect`, `reconnect`,
      `status`, `get_frame`. Why: one owner, fault isolation, shared frame.
      Done when:
      - `connect` is idempotent (calling twice is safe);
      - `disconnect` releases `VideoCapture` and joins the thread;
      - one camera's failure leaves others and the API healthy.
- [ ] **Bounded exponential backoff reconnect.** What: delay starts at
      `RTSP_RECONNECT_INITIAL_SECONDS`, doubles, caps at
      `RTSP_RECONNECT_MAX_SECONDS`. Why: PRD requires no tight-loop retries.
      Done when: unit test verifies the backoff sequence.
- [ ] **Status model.** What: each camera reports
      `connectionStatus`, `streamStatus`, `lastFrameAt`, `frameWidth`,
      `frameHeight`, `fpsObserved`, `reconnectCount`. Why: matches PRD JSON and
      the Backend/dashboard need. Done when: `/health/status` returns it.
- [ ] **Wire into FastAPI lifecycle.** What: `connect` on startup (or on
      Backend command), `disconnect` all on shutdown. Why: clean release of
      `VideoCapture` and threads. Done when: Ctrl-C leaves no hanging thread.
- [ ] **Implement camera routes:** `POST /cameras/{id}/connect`,
      `/disconnect`, `/reconnect`, `GET /cameras/{id}/status`. Why: internal
      control surface the Backend drives.

### 2.5 Packaging
- [ ] **Dockerfile** (Python 3.11+, non-root, OpenCV deps).
- [ ] **docker-compose.yml** with service + persistent volume for
      `storage/`.
- [ ] **Persistent volume mounted** so captures survive container restart.
      Done when: restart container, earlier file still present.
- [ ] **Healthcheck in compose** hitting `/health/live`.

## Phase 3 — Capture & Backend Integration

- [ ] **Service-to-service auth** (`core/security.py`). What: require
      `X-Api-Key`/Bearer matching `CV_SERVICE_API_KEY` on all `/internal/*`
      routes; dependency in `api/dependencies.py`. Why: internal endpoints must
      not be open. Done when: unauthenticated request → 401.
- [ ] **`ImageStorage`** (`image_storage.py`). What: `save_jpeg(frame)` →
      temp file → flush/close → atomic `os.replace` into
      `storage/captures/YYYY/MM/DD/<uuid>.jpg`; return relative `storageKey`,
      width, height, `sizeBytes`. Why: atomic write + no host paths to Backend.
      Done when: unit test for success and simulated write failure.
- [ ] **`CaptureService`** (`capture_service.py`). What: get fresh frame from
      manager (`get_frame`), generate UUID, save via storage, return metadata;
      **fail if no fresh frame** or storage fails. Why: PRD freshness rule.
      Done when: capture with stale/no frame returns an error, not a fake image.
- [ ] **`POST /internal/v1/cameras/{cameraId}/captures`**. What: accept
      `sessionId`, `label`, `requestedBy`, `metadata`; return `captureId`,
      `status`, `capturedAt`, `image{storageKey,width,height,sizeBytes,contentType}`.
      Why: contract in PRD §9.
- [ ] **`GET /internal/v1/captures/{captureId}`** → capture status/metadata.
- [ ] **`BackendClient`** (`backend_client.py`). What: `httpx` client sending
      `POST /internal/cv/heartbeat` and `POST /internal/captures/events` with
      the service token; retries with backoff. Why: Backend integration.
- [ ] **Idempotency.** What: events include `eventId`; retries do not create
      duplicates. Why: PRD requires it. Done when: replaying same event is
      harmless.
- [ ] **Do not emit `capture.saved` if storage failed.** Why: PRD rule.
- [ ] **`heartbeat_worker.py`.** What: background task sending heartbeat every
      `HEARTBEAT_INTERVAL_SECONDS`, including status. Why: Backend knows the
      service is alive and cameras' state. Done when: heartbeats stop on
      shutdown.

## Phase 4 — Preview & Pilot

- [ ] **`GET /internal/v1/cameras/{cameraId}/preview.mjpg`.** What: MJPEG
      multipart stream reading from the frame buffer. Why: browsers can't play
      RTSP. Done when: preview works while capture also works (same reader).
- [ ] **Protect preview.** What: place behind reverse proxy / restricted
      network or require the service token. Why: don't expose raw video
      broadly. Done when: direct unauthenticated access is blocked.
- [ ] **Resource measurement.** What: CPU, RAM, bandwidth, FPS, dropped frames
      under preview + capture. Why: confirms PC capacity. Done when: recorded.
- [ ] **Reconnect test.** What: restart camera/network, confirm automatic
      recovery with backoff. Done when: status returns to `streaming` and
      capture works again without restarting the service.
- [ ] **Multi-viewer sanity.** What: confirm `BUFFERSIZE=1` and one reader keep
      RAM/flat latency stable with N viewers. Why: PRD bounded memory.

## Phase 5 — AI Inference (later)

- [ ] **`InferenceProvider` interface** (`inference_service.py`):
      `load_model(path)`, `predict(image)`, `health()`.
- [ ] **Separate inference from RTSP.** What: predict on a captured frame or a
      worker queue, not inside the read thread. Why: model swap without
      touching the camera pipeline.
- [ ] **Result shape:** `captureId`, `modelName`, `modelVersion`, `result`
      (`normal|ng|uncertain`), `confidence`, `detections`,
      `processingTimeMs`, `inferredAt`.
- [ ] **`POST /internal/inspections/results`** to Backend.
- [ ] **Benchmark YOLO vs Anomalib** on a representative dataset before choosing.

## Cross-cutting requirements

- [ ] Auth on **all** internal endpoints.
- [ ] Never log RTSP credentials / verification codes (redaction test).
- [ ] Connection and read timeouts enforced.
- [ ] No tight-loop retries (bounded backoff).
- [ ] Stale frames never treated as live.
- [ ] Clean shutdown releases `VideoCapture` and all workers.
- [ ] Bounded frame buffer (stable RAM over time).
- [ ] Path safety in storage (no traversal; only under storage root).
- [ ] Config validation with clear errors; secret-safe repr.
- [ ] **Unit tests:** config, redaction, frame freshness, capture ID, storage
      success/failure, backoff, callback retry/idempotency.
- [ ] **Integration tests:** decode RTSP, save JPEG + verify dimensions, send
      event to mock Backend, simulate disconnect/recovery, container restart
      persistence.
- [ ] **Acceptance (PRD §17):** health responds, RTSP read works, connection
      vs stream status separate, preview+capture share one reader, valid JPEG
      on persistent storage, event reaches Backend, failure reported, reconnect
      works, services restart independently, no credential leaks, tests cover
      stream/capture/storage.

## Open questions (need answers)

1. PC/server specs: CPU, RAM, GPU, OS, disk?
2. Camera resolution, FPS, distance, angle, lighting?
3. Local disk or NAS, and retention policy?
4. Manual capture, interval, or sensor trigger?
5. How many concurrent dashboard viewers?
6. Single camera for pilot, or multiple?

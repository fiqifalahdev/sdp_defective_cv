import asyncio
import os
import time

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect, Security, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

# WAJIB diletakkan SEBELUM import cv2!
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
    "|analyzeduration;1000000|probesize;1000000",
)

from contextlib import asynccontextmanager

from fastapi import Request

from core.cameras import CameraManager
from core.config import get_settings
from core.introspection import (
    IntrospectionOutcome,
    TokenIntrospector,
    get_introspector,
    set_introspector,
)
from core.logging import get_logger, setup_logging
from provider.ffmpeg_capture import CaptureStatus

settings = get_settings()
setup_logging(settings)
log = get_logger("cv_service")

manager = CameraManager(settings)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Security(HTTPBearer()),
) -> dict:
    """Authorise via backend token introspection (the single authority)."""
    decision = await get_introspector().introspect(credentials.credentials)
    if decision.outcome is IntrospectionOutcome.ALLOWED:
        return {"user_id": decision.subject}
    if decision.is_unavailable:
        raise HTTPException(status_code=503, detail="authentication service unavailable")
    raise HTTPException(status_code=401, detail="Invalid authentication credentials")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info(
        "service starting",
        extra={
            "event": "service.starting",
            "env": settings.app_env,
            "cameraCount": len(manager.specs),
            "detectors": [
                {
                    "cameraId": s.id,
                    "detectHoles": s.detect_holes,
                    "detectDents": s.detect_dents,
                }
                for s in manager.specs
            ],
        },
    )
    # Build before the pipeline starts. A construction failure is logged inside
    # TokenIntrospector and degrades to fail-closed 503 responses, so health
    # endpoints still come up.
    introspector = TokenIntrospector(settings)
    set_introspector(introspector)
    manager.start_all()
    try:
        yield
    finally:
        manager.stop_all()
        await introspector.aclose()
        set_introspector(None)
        log.info("service stopped", extra={"event": "service.stopped"})


app = FastAPI(
    title="CV Service",
    version=settings.service_version,
    lifespan=lifespan,
)


# Health routes are deliberately public and must NOT gain auth dependencies or
# call the backend introspection endpoint: FR-11 requires monitoring/load balancer
# checks to keep answering while the backend is down. Do not "fix" this.
@app.get("/internal/v1/health/live")
def health_live() -> dict:
    return {"status": "alive"}


@app.get("/internal/v1/health/ready")
def health_ready() -> dict:
    return {"status": "ready"}


@app.get("/internal/v1/health/status")
def health_status() -> dict:
    return {
        "serviceStatus": manager.service_status,
        "version": settings.service_version,
        "cameras": manager.snapshots(),
    }


@app.post("/internal/v1/cameras/{camera_id}/connect")
def connect_camera(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    session = manager.require(camera_id)
    started = session.start()
    if started and hasattr(session, "writer"):
        session.writer.start()
    log.info(
        "connect requested",
        extra={"event": "camera.connect", "started": started},
    )
    return {"cameraId": camera_id, "started": started, "camera": session.snapshot()}


@app.post("/internal/v1/cameras/{camera_id}/disconnect")
def disconnect_camera(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    session = manager.require(camera_id)
    stopped = session.stop()
    if stopped and hasattr(session, "writer"):
        session.writer.stop()
    log.info(
        "disconnect requested",
        extra={"event": "camera.disconnect", "stopped": stopped},
    )
    return {"cameraId": camera_id, "stopped": stopped, "camera": session.snapshot()}


@app.post("/internal/v1/cameras/{camera_id}/reconnect")
def reconnect_camera(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    session = manager.require(camera_id)
    was_running = session.is_running if hasattr(session, "is_running") else False
    if was_running:
        session.stop()
        if hasattr(session, "writer"):
            session.writer.stop()
    session.start()
    if hasattr(session, "writer"):
        session.writer.start()
    log.info("reconnect requested", extra={"event": "camera.reconnect"})
    return {"cameraId": camera_id, "camera": session.snapshot()}


@app.get("/internal/v1/cameras/{camera_id}/status")
def camera_status(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    return manager.require(camera_id).snapshot()


@app.get("/internal/v1/cameras/{camera_id}/frame.jpg")
def camera_frame(camera_id: str, user: dict = Depends(get_current_user)) -> Response:
    jpeg = manager.require(camera_id).encode_jpeg()
    if jpeg is None:
        raise HTTPException(status_code=503, detail="no frame available")
    return Response(content=jpeg, media_type="image/jpeg")


_CAPTURE_HTTP_ERRORS = {
    CaptureStatus.NO_FRAME: (503, "no frame available for capture"),
    CaptureStatus.QUEUE_FULL: (503, "capture queue saturated"),
    CaptureStatus.RATE_LIMITED: (429, "capture rate limit exceeded"),
    CaptureStatus.FAILED: (503, "capture_failed"),
    CaptureStatus.DISABLED: (503, "capture disabled"),
    CaptureStatus.DUPLICATE: (503, "duplicate frame"),
    CaptureStatus.COOLDOWN: (503, "capture in cooldown"),
    CaptureStatus.TIMEOUT: (503, "capture timeout"),
}


@app.post("/internal/v1/cameras/{camera_id}/capture")
def capture_frame(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    session = manager.require(camera_id)
    outcome = session.capture_manual()
    if outcome.status in _CAPTURE_HTTP_ERRORS:
        status, detail = _CAPTURE_HTTP_ERRORS[outcome.status]
        raise HTTPException(status_code=status, detail=detail)
    log.info(
        "capture completed",
        extra={
            "event": "camera.capture",
            "cameraId": camera_id,
            "captureId": outcome.capture_id,
        },
    )
    return {
        "cameraId": camera_id,
        "captureId": outcome.capture_id,
        "capturePath": outcome.relative_key,
        "status": "saved",
    }


@app.websocket("/internal/v1/cameras/{camera_id}/stream/ws")
async def camera_stream_ws(
    websocket: WebSocket,
    camera_id: str,
    fps: int | None = None,
    quality: int | None = None,
    token: str | None = None,
) -> None:
    await websocket.accept()

    # Authenticate the query-parameter token via backend introspection. This
    # must complete before the viewer counter is incremented or a frame is sent.
    if not token:
        await websocket.send_json({"error": "missing authentication token"})
        await websocket.close(code=1008)
        return

    decision = await get_introspector().introspect(token)
    if decision.outcome is not IntrospectionOutcome.ALLOWED:
        # Uses the same decision-level classification as the HTTP dependency,
        # so oversize/3xx INVALID_RESPONSE map to 1013 everywhere.
        if decision.is_unavailable:
            await websocket.send_json({"error": "authentication temporarily unavailable"})
            await websocket.close(code=1013)
        else:
            await websocket.send_json({"error": "unauthorized"})
            await websocket.close(code=1008)
        return

    # Camera existence is checked only after auth, so an unknown id cannot be
    # used as an authentication oracle.
    try:
        session = manager.require(camera_id)
    except HTTPException:
        await websocket.send_json({"error": "camera not found"})
        await websocket.close(code=1008)
        return

    if session.viewer_count >= session.viewer_cap:
        await websocket.send_json(
            {"error": "too many viewers", "max": session.viewer_cap}
        )
        await websocket.close(code=1013)
        return

    rate = session.spec.preview_fps if fps is None else fps
    rate = max(1, min(rate, 60))
    interval = 1.0 / rate
    jpeg_quality = None if quality is None else max(1, min(quality, 100))

    session.add_viewer()
    log.info(
        "ws stream opened",
        extra={
            "event": "camera.ws_opened",
            "cameraId": camera_id,
            "fps": rate,
            "clients": session.viewer_count,
        },
    )

    try:
        while True:
            started = time.monotonic()
            jpeg = session.encode_jpeg(quality=jpeg_quality)
            if jpeg is not None:
                await websocket.send_bytes(jpeg)
            else:
                await asyncio.sleep(0.05)
            elapsed = time.monotonic() - started
            if elapsed < interval:
                await asyncio.sleep(interval - elapsed)
    except WebSocketDisconnect:
        log.info(
            "ws stream closed",
            extra={"event": "camera.ws_closed", "cameraId": camera_id},
        )
    except Exception as exc:
        log.warning(
            "ws stream error",
            extra={"event": "camera.ws_error", "error": str(exc)},
        )
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
    finally:
        session.remove_viewer()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=settings.app_host, port=settings.app_port)

import asyncio
import os
import time
import jwt
from datetime import datetime, timedelta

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

from core.camera_pipeline import CameraPipeline
from provider.ffmpeg_capture import FfmpegCaptureService
from core.config import get_settings
from core.logging import get_logger, setup_logging

settings = get_settings()
setup_logging(settings)
log = get_logger("cv_service")

pipeline = CameraPipeline(settings)
ffmpeg_capture = FfmpegCaptureService(
    rtsp_url=settings.camera_rtsp_url,
    storage_path=str(settings.capture_storage_path),
    jpeg_quality=settings.jpeg_quality,
    capture_fps=5,
)

# JWT Authentication
jwt_secret = settings.cv_service_api_key.get_secret_value() if settings.cv_service_api_key else "super-secret-key"
jwt_algorithm = "HS256"
jwt_expire_hours = 24


def create_jwt_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """Create a new JWT token."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(hours=jwt_expire_hours)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, jwt_secret, algorithm=jwt_algorithm)
    return encoded_jwt


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Security(HTTPBearer()),
) -> dict:
    """Validate JWT token from Authorization header."""
    token = credentials.credentials
    try:
        payload = jwt.decode(token, jwt_secret, algorithms=[jwt_algorithm])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid authentication credentials")
        return {"user_id": user_id}
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token has expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid authentication credentials")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info(
        "service starting",
        extra={
            "event": "service.starting",
            "env": settings.app_env,
            "source": settings.redacted_camera_url,
        },
    )
    pipeline.start()
    ffmpeg_capture.start()
    try:
        yield
    finally:
        ffmpeg_capture.stop()
        pipeline.stop()
        log.info("service stopped", extra={"event": "service.stopped"})


app = FastAPI(
    title="CV Service",
    version=settings.service_version,
    lifespan=lifespan,
)


def _require_camera(camera_id: str) -> None:
    if camera_id != settings.camera_id:
        raise HTTPException(status_code=404, detail=f"camera '{camera_id}' not found")


@app.get("/internal/v1/health/live")
def health_live() -> dict:
    return {"status": "alive"}


@app.get("/internal/v1/health/ready")
def health_ready() -> dict:
    return {"status": "ready"}


@app.get("/internal/v1/health/status")
def health_status() -> dict:
    return {
        "serviceStatus": "ready" if pipeline.is_running else "degraded",
        "version": settings.service_version,
        "cameras": [pipeline.snapshot()],
    }


@app.post("/internal/v1/cameras/{camera_id}/connect")
def connect_camera(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    _require_camera(camera_id)
    started = pipeline.start()
    log.info(
        "connect requested",
        extra={"event": "camera.connect", "started": started},
    )
    return {"cameraId": camera_id, "started": started, "camera": pipeline.snapshot()}


@app.post("/internal/v1/cameras/{camera_id}/disconnect")
def disconnect_camera(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    _require_camera(camera_id)
    stopped = pipeline.stop()
    log.info(
        "disconnect requested",
        extra={"event": "camera.disconnect", "stopped": stopped},
    )
    return {"cameraId": camera_id, "stopped": stopped, "camera": pipeline.snapshot()}


@app.post("/internal/v1/cameras/{camera_id}/reconnect")
def reconnect_camera(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    _require_camera(camera_id)
    pipeline.restart()
    log.info("reconnect requested", extra={"event": "camera.reconnect"})
    return {"cameraId": camera_id, "camera": pipeline.snapshot()}


@app.get("/internal/v1/cameras/{camera_id}/status")
def camera_status(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    _require_camera(camera_id)
    return pipeline.snapshot()


@app.get("/internal/v1/cameras/{camera_id}/frame.jpg")
def camera_frame(camera_id: str, user: dict = Depends(get_current_user)) -> Response:
    _require_camera(camera_id)
    jpeg = pipeline.encode_jpeg()
    if jpeg is None:
        raise HTTPException(status_code=503, detail="no frame available")
    return Response(content=jpeg, media_type="image/jpeg")


@app.post("/internal/v1/cameras/{camera_id}/capture")
def capture_frame(camera_id: str, user: dict = Depends(get_current_user)) -> dict:
    _require_camera(camera_id)
    captured_path = ffmpeg_capture.capture_frame()
    if captured_path is None:
        raise HTTPException(status_code=503, detail="no frame available for capture")
    log.info(
        "capture completed",
        extra={
            "event": "camera.capture",
            "capturePath": captured_path,
            "cameraId": camera_id,
        },
    )
    return {
        "cameraId": camera_id,
        "capturePath": captured_path,
        "status": "saved",
    }


_ws_clients = 0


@app.websocket("/internal/v1/cameras/{camera_id}/stream/ws")
async def camera_stream_ws(
    websocket: WebSocket,
    camera_id: str,
    fps: int | None = None,
    quality: int | None = None,
    token: str | None = None,
) -> None:
    global _ws_clients

    await websocket.accept()

    # Authenticate via JWT token in query parameter
    if not token:
        await websocket.send_json({"error": "missing authentication token"})
        await websocket.close(code=1008)
        return

    try:
        payload = jwt.decode(token, jwt_secret, algorithms=[jwt_algorithm])
        user_id: str = payload.get("sub")
        if user_id is None:
            await websocket.send_json({"error": "invalid token"})
            await websocket.close(code=1008)
            return
    except jwt.ExpiredSignatureError:
        await websocket.send_json({"error": "token has expired"})
        await websocket.close(code=1008)
        return
    except jwt.InvalidTokenError:
        await websocket.send_json({"error": "invalid token"})
        await websocket.close(code=1008)
        return

    if camera_id != settings.camera_id:
        await websocket.send_json({"error": f"camera '{camera_id}' not found"})
        await websocket.close(code=1008)
        return

    if _ws_clients >= settings.max_preview_viewers:
        await websocket.send_json(
            {"error": "too many viewers", "max": settings.max_preview_viewers}
        )
        await websocket.close(code=1013)
        return

    rate = settings.preview_fps if fps is None else fps
    rate = max(1, min(rate, 60))
    interval = 1.0 / rate
    jpeg_quality = None if quality is None else max(1, min(quality, 100))

    _ws_clients += 1
    log.info(
        "ws stream opened",
        extra={
            "event": "camera.ws_opened",
            "cameraId": camera_id,
            "fps": rate,
            "clients": _ws_clients,
        },
    )

    try:
        while True:
            started = time.monotonic()
            jpeg = pipeline.encode_jpeg(quality=jpeg_quality)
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
        _ws_clients -= 1


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=settings.app_host, port=settings.app_port)

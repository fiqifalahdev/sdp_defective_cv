import os

# WAJIB diletakkan SEBELUM import cv2!
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
    "|analyzeduration;1000000|probesize;1000000",
)

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response

from core.camera_pipeline import CameraPipeline
from core.config import get_settings
from core.logging import get_logger, setup_logging

settings = get_settings()
setup_logging(settings)
log = get_logger("cv_service")

pipeline = CameraPipeline(settings)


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
    try:
        yield
    finally:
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
def connect_camera(camera_id: str) -> dict:
    _require_camera(camera_id)
    started = pipeline.start()
    log.info(
        "connect requested",
        extra={"event": "camera.connect", "started": started},
    )
    return {"cameraId": camera_id, "started": started, "camera": pipeline.snapshot()}


@app.post("/internal/v1/cameras/{camera_id}/disconnect")
def disconnect_camera(camera_id: str) -> dict:
    _require_camera(camera_id)
    stopped = pipeline.stop()
    log.info(
        "disconnect requested",
        extra={"event": "camera.disconnect", "stopped": stopped},
    )
    return {"cameraId": camera_id, "stopped": stopped, "camera": pipeline.snapshot()}


@app.post("/internal/v1/cameras/{camera_id}/reconnect")
def reconnect_camera(camera_id: str) -> dict:
    _require_camera(camera_id)
    pipeline.restart()
    log.info("reconnect requested", extra={"event": "camera.reconnect"})
    return {"cameraId": camera_id, "camera": pipeline.snapshot()}


@app.get("/internal/v1/cameras/{camera_id}/status")
def camera_status(camera_id: str) -> dict:
    _require_camera(camera_id)
    return pipeline.snapshot()


@app.get("/internal/v1/cameras/{camera_id}/frame.jpg")
def camera_frame(camera_id: str) -> Response:
    _require_camera(camera_id)
    jpeg = pipeline.encode_jpeg()
    if jpeg is None:
        raise HTTPException(status_code=503, detail="no frame available")
    return Response(content=jpeg, media_type="image/jpeg")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=settings.app_host, port=settings.app_port)

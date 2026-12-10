"""Application configuration loaded from environment / `.env`.

All settings are validated at import time so the service fails fast when a
required value is missing or malformed. Secret values use ``SecretStr`` so they
never appear in logs or tracebacks by accident.
"""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.calibration import Calibration, CalibrationZone

_RTSP_CREDENTIALS_RE = re.compile(r"(?P<scheme>rtsps?://[^:/@\s]+:)[^@\s]+(?P<rest>@)")
_INTROSPECTION_PATH_RE = re.compile(r"^/[A-Za-z0-9._~\-/]*$")
_CAMERA_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ZONE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

_config_log = logging.getLogger("cv_service.config")
_ROI_BASE_WIDTH = 1080


# ---------------------------------------------------------------------------
# Two-camera configuration models (R03)
# ---------------------------------------------------------------------------
class RoiModel(BaseModel):
    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)
    x2: float = Field(ge=0.0, le=1.0)
    y2: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _ordered_with_area(self) -> "RoiModel":
        if self.x2 <= self.x1 or self.y2 <= self.y1:
            raise ValueError("roi coordinates must be ordered")
        if (self.x2 - self.x1) * (self.y2 - self.y1) < 0.10:
            raise ValueError("roi must cover at least 10% of the frame")
        return self


class CalibrationZoneModel(BaseModel):
    name: str
    rect: tuple[float, float, float, float]
    px_per_mm: float = Field(gt=0)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not _ZONE_NAME_RE.fullmatch(value):
            raise ValueError("zone name contains disallowed characters")
        return value

    @field_validator("rect")
    @classmethod
    def _valid_rect(
        cls, value: tuple[float, float, float, float]
    ) -> tuple[float, float, float, float]:
        x1, y1, x2, y2 = value
        if not any(0.0 <= v <= 1.0 for v in value):
            raise ValueError("zone rect values must be normalised 0..1")
        if not all(0.0 <= v <= 1.0 for v in value):
            raise ValueError("zone rect values must be normalised 0..1")
        if x2 <= x1 or y2 <= y1:
            raise ValueError("zone rect must be ordered")
        return value


class CalibrationModel(BaseModel):
    px_per_mm: float = Field(gt=0)
    process_width_at_calibration: int = Field(ge=320, le=3840)
    method: str
    validated_at: str | None = None
    test_only: bool = False
    px_per_mm_x: float | None = None
    px_per_mm_y: float | None = None
    zones: tuple[CalibrationZoneModel, ...] = ()
    positions_mm: tuple[float, ...] = ()

    @field_validator("method")
    @classmethod
    def _method_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("calibration.method must not be empty")
        return value.strip()

    @model_validator(mode="after")
    def _build_calibration(self) -> "CalibrationModel":
        # Build the frozen domain object here so all calibration invariants are
        # enforced at config-load time, not at first detection.
        Calibration(
            px_per_mm=self.px_per_mm,
            process_width_at_calibration=self.process_width_at_calibration,
            method=self.method,
            validated_at=self.validated_at,
            test_only=self.test_only,
            zones=tuple(
                CalibrationZone(name=z.name, rect=z.rect, px_per_mm=z.px_per_mm)
                for z in self.zones
            ),
            px_per_mm_x=self.px_per_mm_x,
            px_per_mm_y=self.px_per_mm_y,
            positions_mm=tuple(self.positions_mm),
        )
        return self

    def to_domain(self) -> Calibration:
        return Calibration(
            px_per_mm=self.px_per_mm,
            process_width_at_calibration=self.process_width_at_calibration,
            method=self.method,
            validated_at=self.validated_at,
            test_only=self.test_only,
            zones=tuple(
                CalibrationZone(name=z.name, rect=z.rect, px_per_mm=z.px_per_mm)
                for z in self.zones
            ),
            px_per_mm_x=self.px_per_mm_x,
            px_per_mm_y=self.px_per_mm_y,
            positions_mm=tuple(self.positions_mm),
        )


class DetectionOverridesModel(BaseModel):
    detect_holes: bool = True
    detect_dents: bool = True
    hole_max_mm: float = Field(default=12.0, gt=0)
    dent_var_win_mm: float = Field(default=7.7, gt=0)


class CaptureOverridesModel(BaseModel):
    cooldown_seconds: float | None = Field(default=None, ge=1, le=300)


class CameraSpecModel(BaseModel):
    id: str
    view: Literal["top", "bottom"]
    rtsp_url: SecretStr
    process_width: int = Field(default=1600, ge=320, le=3840)
    roi: RoiModel
    calibration: CalibrationModel
    detection: DetectionOverridesModel = Field(default_factory=DetectionOverridesModel)
    capture: CaptureOverridesModel = Field(default_factory=CaptureOverridesModel)
    jpeg_quality: int = Field(default=90, ge=1, le=100)
    preview_fps: int = Field(default=10, gt=0)
    max_preview_viewers: int = Field(default=5, ge=1)
    show_window: bool = False

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not _CAMERA_ID_RE.fullmatch(value):
            raise ValueError("camera id must match ^[a-z0-9][a-z0-9_-]{0,31}$")
        return value

    @field_validator("rtsp_url")
    @classmethod
    def _valid_source(cls, value: SecretStr) -> SecretStr:
        cleaned = value.get_secret_value().strip()
        if not cleaned:
            raise ValueError("rtsp_url must not be empty")
        if "://" in cleaned and not cleaned.startswith(("rtsp://", "rtsps://")):
            raise ValueError("rtsp_url must be an rtsp:// URL or a local file path")
        return SecretStr(cleaned)

    @model_validator(mode="after")
    def _width_matches_calibration(self) -> "CameraSpecModel":
        if self.calibration.process_width_at_calibration != self.process_width:
            raise ValueError(
                "calibration.process_width_at_calibration must equal process_width"
            )
        return self


class Settings(BaseSettings):
    """Runtime configuration for the CV Service.
    Env var names are matched case-insensitively (``APP_PORT`` -> ``app_port``). Unknown variables are ignored so unrelated env vars do not break startup.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_parse_none_str="",
    )

    # --- Application ---
    app_env: Literal["development", "staging", "production", "test"] = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8001, ge=1, le=65535)
    log_level: str = "INFO"
    service_version: str = "0.1.0"

    # --- Backend API (internal service-to-service) ---
    backend_base_url: str = "http://backend:3000/api/v1"
    cv_service_api_key: SecretStr
    backend_service_token: SecretStr
    heartbeat_interval_seconds: int = Field(default=15, gt=0)
    backend_timeout_seconds: float = Field(default=5.0, gt=0)

    # --- Backend token introspection (CV Service -> Backend API) ---
    introspection_base_url: str = "https://api-mobile.sumberdjajaperkasa.my.id"
    # introspection_base_url: str = "http://localhost:3000"
    introspection_path: str = "/introspect"
    introspection_service_token: SecretStr
    introspection_timeout_seconds: float = Field(default=2.0, gt=0, le=10)
    introspection_fail_mode: Literal["closed", "open"] = "closed"
    introspection_cache_ttl_seconds: float = Field(default=0.0, ge=0, le=60)
    introspection_max_response_bytes: int = Field(default=65536, ge=1024, le=1048576)
    introspection_max_concurrency: int = Field(default=32, ge=1, le=256)
    introspection_allowed_hosts: str = ""

    # --- Legacy single camera (development/test only) ---
    camera_id: str | None = None
    camera_rtsp_url: str | None = None
    rtsp_open_timeout_seconds: int = Field(default=10, gt=0)
    rtsp_read_timeout_seconds: int = Field(default=10, gt=0)
    rtsp_reconnect_initial_seconds: float = Field(default=2.0, gt=0)
    rtsp_reconnect_max_seconds: float = Field(default=30.0, gt=0)

    # --- Camera registry (R03) ---
    cameras_config_json: str = ""
    camera_expected_count: int = Field(default=2, ge=1, le=32)
    camera_max_count: int = Field(default=2, ge=1, le=32)

    # --- Storage ---
    capture_storage_path: Path = Path("/data/captures")
    jpeg_quality: int = Field(default=90, ge=1, le=100)

    # --- Triggered capture (R03) ---
    capture_trigger_enabled: bool = True
    capture_cooldown_seconds: float = Field(default=5.0, ge=1, le=300)
    capture_queue_max: int = Field(default=4, ge=1, le=32)
    capture_manual_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    capture_min_free_mb: int = Field(default=256, ge=0)
    calibration_min_px_per_4mm: float = Field(default=4.0, gt=0)

    # --- Capture email via SMTP (Mailpit for local development) ---
    capture_email_enabled: bool = False
    capture_email_smtp_host: str = "127.0.0.1"
    capture_email_smtp_port: int = Field(default=1025, ge=1, le=65535)
    capture_email_smtp_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    capture_email_from: str = "cv-service@example.test"
    capture_email_to: str = "inspection@example.test"

    # --- Frame / preview / rate limits ---
    frame_stale_after_seconds: float = Field(default=2.0, gt=0)
    preview_fps: int = Field(default=10, gt=0)
    max_preview_viewers: int = Field(default=5, ge=1)
    capture_rate_limit_per_minute: int = Field(default=30, gt=0)

    # --- Detection pipeline defaults ---
    process_width: int = Field(default=1600, ge=320, le=3840)
    detect_holes: bool = True
    detect_dents: bool = True
    show_window: bool = False

    # --- Inference / heuristic decision (later phase) ---
    inference_enabled: bool = False
    heuristic_uncertain_score: float = Field(default=0.12, ge=0, le=1)
    heuristic_ng_score: float = Field(default=0.22, ge=0, le=1)
    heuristic_min_area_ratio: float = Field(default=0.0005, ge=0, le=1)
    heuristic_max_area_ratio: float = Field(default=0.15, ge=0, le=1)

    # --- Validators ---
    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        allowed = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}
        if level not in allowed:
            raise ValueError(f"log_level must be one of {sorted(allowed)}")
        return level

    @field_validator("camera_id", "service_version")
    @classmethod
    def _not_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return value
        cleaned = value.strip()
        if not cleaned:
            raise ValueError(f"{info.field_name} must not be empty")
        return cleaned

    @field_validator("backend_base_url")
    @classmethod
    def _validate_backend_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("backend_base_url must start with http:// or https://")
        return cleaned

    @field_validator("introspection_base_url")
    @classmethod
    def _validate_introspection_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned:
            raise ValueError("introspection_base_url must not be empty")
        if len(cleaned) > 512:
            raise ValueError("introspection_base_url must be <= 512 characters")
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
            raise ValueError(
                "introspection_base_url must not contain whitespace or control characters"
            )
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError(
                "introspection_base_url must start with http:// or https://"
            )
        try:
            parts = urlsplit(cleaned)
        except ValueError as exc:
            raise ValueError("introspection_base_url is not a valid URL") from exc
        if not parts.hostname:
            raise ValueError("introspection_base_url must include a hostname")
        if "@" in cleaned or parts.username is not None or parts.password is not None:
            raise ValueError("introspection_base_url must not contain credentials")
        if parts.query or parts.fragment:
            raise ValueError(
                "introspection_base_url must not contain a query or fragment"
            )
        return cleaned

    @field_validator("introspection_path")
    @classmethod
    def _validate_introspection_path(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.startswith("/"):
            raise ValueError("introspection_path must start with '/'")
        if len(cleaned) > 200:
            raise ValueError("introspection_path must be <= 200 characters")
        if "//" in cleaned or "?" in cleaned or "#" in cleaned:
            raise ValueError("introspection_path must not contain '//', '?' or '#'")
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
            raise ValueError(
                "introspection_path must not contain whitespace or control characters"
            )
        if not _INTROSPECTION_PATH_RE.fullmatch(cleaned):
            raise ValueError("introspection_path contains disallowed characters")
        return cleaned

    @field_validator("introspection_service_token")
    @classmethod
    def _not_blank_introspection_secret(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("introspection_service_token must not be blank")
        return value

    @field_validator("camera_rtsp_url")
    @classmethod
    def _validate_camera_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("camera_rtsp_url must not be empty")
        if "://" in cleaned and not cleaned.startswith(("rtsp://", "rtsps://")):
            raise ValueError("camera_rtsp_url must be an rtsp:// URL or a file path")
        return cleaned

    @field_validator("cameras_config_json")
    @classmethod
    def _validate_camera_json(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            return ""
        try:
            parsed = json.loads(cleaned)
        except (ValueError, TypeError) as exc:
            raise ValueError("CAMERAS_CONFIG_JSON must be valid JSON") from exc
        if not isinstance(parsed, list):
            raise ValueError("CAMERAS_CONFIG_JSON must be a JSON array")
        return cleaned

    @field_validator("capture_storage_path")
    @classmethod
    def _expand_storage_path(cls, value: Path) -> Path:
        return value.expanduser()

    @model_validator(mode="after")
    def _check_reconnect_bounds(self) -> "Settings":
        if self.rtsp_reconnect_max_seconds < self.rtsp_reconnect_initial_seconds:
            raise ValueError(
                "rtsp_reconnect_max_seconds must be >= rtsp_reconnect_initial_seconds"
            )
        if self.heuristic_ng_score < self.heuristic_uncertain_score:
            raise ValueError("heuristic_ng_score must be >= heuristic_uncertain_score")
        if self.camera_max_count < self.camera_expected_count:
            raise ValueError("camera_max_count must be >= camera_expected_count")
        return self

    @model_validator(mode="after")
    def _check_introspection_policy(self) -> "Settings":
        if self.introspection_fail_mode == "open" and self.app_env != "development":
            raise ValueError(
                "introspection_fail_mode='open' is allowed only in development"
            )
        if self.app_env == "production" and not self.introspection_base_url.startswith(
            "https://"
        ):
            raise ValueError("introspection_base_url must use https:// in production")
        allowed = self._parse_allowed_hosts
        if allowed:
            host = urlsplit(self.introspection_base_url).hostname or ""
            if host.lower() not in allowed:
                raise ValueError(
                    "introspection_base_url host is not in introspection_allowed_hosts"
                )
        return self

    # --- Convenience helpers ---
    @property
    def _parse_allowed_hosts(self) -> tuple[str, ...]:
        """Configured egress allowlist as lowercased, de-duplicated-order hosts."""
        return tuple(
            host.strip().lower()
            for host in self.introspection_allowed_hosts.split(",")
            if host.strip()
        )

    @property
    def introspection_url(self) -> str:
        """Full backend introspection endpoint (base + path)."""
        return f"{self.introspection_base_url}{self.introspection_path}"

    @property
    def is_rtsp(self) -> bool:
        """True when the legacy camera source is an RTSP stream (not a file)."""
        return bool(
            self.camera_rtsp_url
            and self.camera_rtsp_url.startswith(("rtsp://", "rtsps://"))
        )

    @property
    def redacted_camera_url(self) -> str:
        """Legacy camera URL with the password masked, safe for logs."""
        return _RTSP_CREDENTIALS_RE.sub(
            r"\g<scheme>***\g<rest>", self.camera_rtsp_url or ""
        )

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


def derive_camera_specs(settings: Settings) -> tuple:
    """Parse ``CAMERAS_CONFIG_JSON`` into validated camera specs.

    The legacy single-camera settings remain supported for local development
    and tests only. Both sources configured at once is an error; no precedence
    is guessed. Production requires explicit, non-test-only calibration.
    """
    # Local imports avoid a config <-> cameras import cycle at module load.
    from core.cameras import CameraSpec
    from core.detection import MIN_DEFECT_MM

    raw = settings.cameras_config_json.strip()
    legacy = bool(settings.camera_id and settings.camera_rtsp_url)
    if raw and legacy:
        raise ValueError(
            "CAMERAS_CONFIG_JSON and legacy CAMERA_ID/CAMERA_RTSP_URL are mutually exclusive"
        )

    if raw:
        data = json.loads(raw)
        models = [CameraSpecModel.model_validate(item) for item in data]
        if not settings.detect_holes or not settings.detect_dents:
            _config_log.warning(
                "DETECT_HOLES/DETECT_DENTS are ignored when CAMERAS_CONFIG_JSON is set; "
                'set detect_holes/detect_dents in each camera\'s "detection" block instead',
                extra={
                    "event": "camera.config.detect_env_ignored",
                    "detectHoles": settings.detect_holes,
                    "detectDents": settings.detect_dents,
                },
            )
    elif legacy:
        if settings.app_env in ("production", "staging"):
            raise ValueError(
                "legacy single-camera configuration is not allowed outside development/test"
            )
        _config_log.warning(
            "legacy single camera configuration",
            extra={"event": "camera.config.legacy_single_camera"},
        )

        models = [
            CameraSpecModel.model_validate(
                {
                    "id": settings.camera_id,
                    "view": "top",
                    "rtsp_url": settings.camera_rtsp_url,
                    "process_width": settings.process_width,
                    "roi": {
                        "x1": 0.10,
                        "y1": 0.05,
                        "x2": 0.90,
                        "y2": 0.90,
                    },  # Set Width and Height of ROI
                    "calibration": {
                        "px_per_mm": 1.95,
                        "process_width_at_calibration": settings.process_width,
                        "method": "legacy-test-only-placeholder",
                        "test_only": True,
                    },
                    "detection": {
                        "detect_holes": settings.detect_holes,
                        "detect_dents": settings.detect_dents,
                    },
                    "jpeg_quality": settings.jpeg_quality,
                    "preview_fps": settings.preview_fps,
                    "max_preview_viewers": settings.max_preview_viewers,
                    "show_window": settings.show_window,
                }
            )
        ]
    else:
        raise ValueError(
            "no camera configured: set CAMERAS_CONFIG_JSON (or legacy camera settings in development)"
        )

    if len(models) > settings.camera_max_count:
        raise ValueError(
            f"at most {settings.camera_max_count} cameras are allowed in this trial"
        )
    if len(models) != settings.camera_expected_count:
        message = (
            f"expected {settings.camera_expected_count} cameras, got {len(models)}"
        )
        if settings.app_env == "production":
            raise ValueError(message)
        _config_log.warning(message, extra={"event": "camera.config.count_mismatch"})

    ids = [m.id for m in models]
    views = [m.view for m in models]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate camera id")
    if len(set(views)) != len(views):
        raise ValueError("the trial cameras must have different views (top/bottom)")

    specs: list = []
    for model in models:
        calibration = model.calibration.to_domain()
        floor_px = MIN_DEFECT_MM * calibration.px_per_mm
        if floor_px < settings.calibration_min_px_per_4mm:
            message = (
                f"camera {model.id}: 4 mm measures {floor_px:.2f} px, below the "
                f"{settings.calibration_min_px_per_4mm} px detector floor"
            )
            if settings.app_env == "production":
                raise ValueError(message)
            _config_log.warning(
                message, extra={"event": "calibration.resolution_marginal"}
            )
        elif floor_px < 6.0:
            _config_log.warning(
                f"camera {model.id}: 4 mm measures only {floor_px:.2f} px",
                extra={"event": "calibration.resolution_marginal"},
            )
        if settings.app_env == "production" and calibration.test_only:
            raise ValueError(
                f"camera {model.id}: test_only calibration is not valid in production"
            )
        specs.append(
            CameraSpec(
                id=model.id,
                view=model.view,
                rtsp_url=model.rtsp_url,
                process_width=model.process_width,
                roi=(model.roi.x1, model.roi.y1, model.roi.x2, model.roi.y2),
                calibration=calibration,
                detect_holes=model.detection.detect_holes,
                detect_dents=model.detection.detect_dents,
                hole_max_mm=model.detection.hole_max_mm,
                dent_var_win_mm=model.detection.dent_var_win_mm,
                cooldown_seconds=(
                    model.capture.cooldown_seconds
                    if model.capture.cooldown_seconds is not None
                    else settings.capture_cooldown_seconds
                ),
                jpeg_quality=model.jpeg_quality,
                preview_fps=model.preview_fps,
                max_preview_viewers=model.max_preview_viewers,
                show_window=model.show_window,
            )
        )
    return tuple(specs)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    return Settings()

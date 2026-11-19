"""Application configuration loaded from environment / `.env`.

All settings are validated at import time so the service fails fast when a
required value is missing or malformed. Secret values use ``SecretStr`` so they
never appear in logs or tracebacks by accident.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_RTSP_CREDENTIALS_RE = re.compile(r"(?P<scheme>rtsps?://[^:/@\s]+:)[^@\s]+(?P<rest>@)")


class Settings(BaseSettings):
    """Runtime configuration for the CV Service.
       Env var names are matched case-insensitively (``APP_PORT`` -> ``app_port``). Unknown variables are ignored so unrelated env vars do not break startup.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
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

    # --- Camera / RTSP ---
    camera_id: str
    camera_rtsp_url: str
    rtsp_open_timeout_seconds: int = Field(default=10, gt=0)
    rtsp_read_timeout_seconds: int = Field(default=10, gt=0)
    rtsp_reconnect_initial_seconds: float = Field(default=2.0, gt=0)
    rtsp_reconnect_max_seconds: float = Field(default=30.0, gt=0)

    # --- Storage ---
    capture_storage_path: Path = Path("/data/captures")
    jpeg_quality: int = Field(default=90, ge=1, le=100)

    # --- Frame / preview / rate limits ---
    frame_stale_after_seconds: float = Field(default=2.0, gt=0)
    preview_fps: int = Field(default=10, gt=0)
    max_preview_viewers: int = Field(default=5, ge=1)
    capture_rate_limit_per_minute: int = Field(default=30, gt=0)

    # --- Detection pipeline (main.py) ---
    # Detection parameters are calibrated at 1600px wide.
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
    def _not_blank(cls, value: str, info: ValidationInfo) -> str:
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

    @field_validator("camera_rtsp_url")
    @classmethod
    def _validate_camera_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("camera_rtsp_url must not be empty")
        # Accept rtsp(s) URLs or a local video file path (useful for development).
        if "://" in cleaned and not cleaned.startswith(("rtsp://", "rtsps://")):
            raise ValueError("camera_rtsp_url must be an rtsp:// URL or a file path")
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
            raise ValueError(
                "heuristic_ng_score must be >= heuristic_uncertain_score"
            )
        return self

    # --- Convenience helpers ---
    @property
    def is_rtsp(self) -> bool:
        """True when the camera source is an RTSP stream (not a file)."""
        return self.camera_rtsp_url.startswith(("rtsp://", "rtsps://"))

    @property
    def redacted_camera_url(self) -> str:
        """Camera URL with the password masked, safe for logs."""
        return _RTSP_CREDENTIALS_RE.sub(r"\g<scheme>***\g<rest>", self.camera_rtsp_url)

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    return Settings()

"""Persistent SMTP notifications for saved automatic and manual captures."""

from __future__ import annotations

import json
import os
import smtplib
import threading
from contextlib import closing
from datetime import datetime
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from core.config import Settings
from core.logging import get_logger

_RETRY_SECONDS = 5.0


class CaptureEmailNotifier:
    """Persist small jobs beside the captures and send them on one worker."""

    def __init__(self, settings: Settings) -> None:
        self._root = settings.capture_storage_path
        self._outbox = self._root / ".email-outbox"
        self._host = settings.capture_email_smtp_host
        self._port = settings.capture_email_smtp_port
        self._timeout = settings.capture_email_smtp_timeout_seconds
        self._sender = Address(addr_spec=settings.capture_email_from.strip())
        self._recipients = tuple(
            Address(addr_spec=value.strip())
            for value in settings.capture_email_to.split(",")
            if value.strip()
        )
        if not self._recipients:
            raise ValueError("CAPTURE_EMAIL_TO must contain at least one email address")
        self._log = get_logger("capture_email")
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="capture-email", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=self._timeout + 1)

    def enqueue(
        self,
        capture_id: str,
        relative_key: str,
        camera_id: str,
        captured_at: datetime,
        *,
        automatic: bool,
        trigger: dict,
        defects: list[dict],
    ) -> None:
        pending = self._outbox / f"{capture_id}.tmp"
        job = {
            "capture_id": capture_id,
            "relative_key": relative_key,
            "camera_id": camera_id,
            "captured_at": captured_at.isoformat(),
            "mode": "automatic" if automatic else "manual",
            "reason": trigger.get("reason", ""),
            "defects": defects,
        }
        try:
            self._outbox.mkdir(parents=True, exist_ok=True)
            with pending.open("w", encoding="utf-8") as handle:
                json.dump(job, handle)
                handle.flush()
                os.fsync(handle.fileno())
            pending.replace(pending.with_suffix(".json"))
        except OSError:
            self._log.error(
                "could not queue capture email",
                extra={"event": "capture.email.queue_failed", "captureId": capture_id},
            )
            return
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            retry = False
            for path in sorted(self._outbox.glob("*.json")):
                if self._stop.is_set():
                    return
                try:
                    message = self._build_message(path)
                except (FileNotFoundError, ValueError, KeyError, TypeError) as exc:
                    self._log.error(
                        "could not build capture email",
                        extra={
                            "event": "capture.email.invalid_job",
                            "captureId": path.stem,
                            "errorType": type(exc).__name__,
                        },
                    )
                    self._settle(path, failed=True)
                    continue
                except OSError as exc:
                    self._log_retry(path, exc)
                    retry = True
                    continue
                try:
                    self._send(message, path.stem)
                except OSError as exc:
                    self._log_retry(path, exc)
                    retry = True
                    break
                self._settle(path)
            if retry:
                self._stop.wait(_RETRY_SECONDS)
            else:
                self._wake.wait(_RETRY_SECONDS)

    def _log_retry(self, path: Path, exc: OSError) -> None:
        self._log.warning(
            "capture email delivery will retry",
            extra={
                "event": "capture.email.retry",
                "captureId": path.stem,
                "errorType": type(exc).__name__,
            },
        )

    def _settle(self, path: Path, *, failed: bool = False) -> None:
        try:
            if failed:
                path.replace(path.with_suffix(".failed"))
            else:
                path.unlink()
        except OSError:
            self._log.error(
                "could not update capture email outbox",
                extra={"event": "capture.email.outbox_error", "captureId": path.stem},
            )

    def _build_message(self, path: Path) -> EmailMessage:
        job = json.loads(path.read_text(encoding="utf-8"))
        jpeg_path = self._root / job["relative_key"]
        message = EmailMessage()
        message["From"] = self._sender
        message["To"] = self._recipients
        message["Subject"] = f"Inspection capture ({job['mode']}) - {job['camera_id']}"
        message["Message-ID"] = f"<{job['capture_id']}@{self._sender.domain}>"
        message["Date"] = format_datetime(datetime.fromisoformat(job["captured_at"]))
        lines = [
            f"Camera: {job['camera_id']}",
            f"Captured at (UTC): {job['captured_at']}",
            f"Capture ID: {job['capture_id']}",
            f"Trigger: {job['reason']}",
        ]
        for defect in job["defects"]:
            lines.append(
                f"{defect['type']}: {defect['extentShortMm']:.2f} × "
                f"{defect['extentLongMm']:.2f} mm"
            )
        message.set_content("\n".join(lines))
        message.add_attachment(
            jpeg_path.read_bytes(), maintype="image", subtype="jpeg", filename=jpeg_path.name
        )
        return message

    def _send(self, message: EmailMessage, capture_id: str) -> None:
        with closing(smtplib.SMTP(self._host, self._port, timeout=self._timeout)) as smtp:
            rejected = smtp.send_message(message)
        if rejected:
            self._log.warning(
                "SMTP rejected some capture email recipients",
                extra={"event": "capture.email.recipients_rejected", "captureId": capture_id},
            )
        self._log.info(
            "capture email sent",
            extra={"event": "capture.email.sent", "captureId": capture_id},
        )

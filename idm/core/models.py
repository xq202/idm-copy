"""Core data models for downloads, segments, queues, categories, and settings."""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class DownloadStatus(str, Enum):
    """Lifecycle states matching IDM's download list semantics."""

    QUEUED = "Queued"
    CONNECTING = "Connecting"
    DOWNLOADING = "Downloading"
    PAUSED = "Paused"
    COMPLETE = "Complete"
    ERROR = "Error"
    STOPPED = "Stopped"


ACTIVE_STATUSES = frozenset({DownloadStatus.CONNECTING, DownloadStatus.DOWNLOADING})
FINISHED_STATUSES = frozenset({DownloadStatus.COMPLETE})


@dataclass
class SegmentState:
    """Byte range and progress for one concurrent connection segment."""

    seg_id: int
    start: int
    current: int
    end: int  # inclusive; -1 means unknown open-ended stream
    status: str = "Receiving data..."
    speed_bps: float = 0.0
    error: str = ""

    @property
    def downloaded(self) -> int:
        return max(0, self.current - self.start)

    @property
    def total(self) -> int:
        if self.end < 0:
            return -1
        return max(0, self.end - self.start + 1)

    @property
    def is_done(self) -> bool:
        if self.end < 0:
            return self.status == "Complete"
        return self.current > self.end

    def to_dict(self) -> dict[str, Any]:
        return {
            "seg_id": self.seg_id,
            "start": self.start,
            "current": self.current,
            "end": self.end,
            "status": self.status,
            "speed_bps": round(self.speed_bps, 2),
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SegmentState:
        return cls(
            seg_id=int(data["seg_id"]),
            start=int(data["start"]),
            current=int(data["current"]),
            end=int(data["end"]),
            status=str(data.get("status", "Paused")),
            speed_bps=float(data.get("speed_bps", 0.0)),
            error=str(data.get("error", "")),
        )


@dataclass
class DownloadItem:
    """Full metadata and runtime state for a single IDM download entry."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    url: str = ""
    final_url: str = ""
    filename: str = ""
    save_dir: str = ""
    save_path: str = ""
    temp_path: str = ""
    category: str = "General"
    queue_name: str = "Main Download Queue"
    queue_order: int = 0
    status: DownloadStatus = DownloadStatus.QUEUED
    total_size: int = -1
    downloaded_size: int = 0
    speed_bps: float = 0.0
    eta_seconds: float | None = None
    resume_capable: bool = False
    etag: str = ""
    last_modified: str = ""
    content_type: str = ""
    description: str = ""
    referer: str = ""
    user_agent: str = ""
    cookies: str = ""
    headers_json: str = "{}"
    auth_user: str = ""
    auth_pass: str = ""
    max_connections: int = 8
    speed_limit_kbps: int = 0
    speed_limit_enabled: bool = False
    media_mode: str = "http"  # http | hls | ytdlp
    media_format: str = ""
    on_complete_json: str = "{}"
    error_message: str = ""
    created_at: float = field(default_factory=time.time)
    last_try_at: float = 0.0
    completed_at: float = 0.0
    segments: list[SegmentState] = field(default_factory=list)

    @property
    def progress_percent(self) -> float:
        if self.status == DownloadStatus.COMPLETE:
            return 100.0
        if self.total_size <= 0:
            return 0.0
        return min(100.0, max(0.0, (self.downloaded_size / self.total_size) * 100.0))

    @property
    def on_complete_options(self) -> dict[str, Any]:
        try:
            data = json.loads(self.on_complete_json or "{}")
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    @on_complete_options.setter
    def on_complete_options(self, value: dict[str, Any]) -> None:
        self.on_complete_json = json.dumps(value or {})

    @property
    def custom_headers(self) -> dict[str, str]:
        try:
            data = json.loads(self.headers_json or "{}")
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def snapshot(self) -> DownloadItem:
        """Create a detached shallow-copied snapshot with copied segments for thread-safe UI reads."""
        return DownloadItem(
            id=self.id,
            url=self.url,
            final_url=self.final_url,
            filename=self.filename,
            save_dir=self.save_dir,
            save_path=self.save_path,
            temp_path=self.temp_path,
            category=self.category,
            queue_name=self.queue_name,
            queue_order=self.queue_order,
            status=self.status,
            total_size=self.total_size,
            downloaded_size=self.downloaded_size,
            speed_bps=self.speed_bps,
            eta_seconds=self.eta_seconds,
            resume_capable=self.resume_capable,
            etag=self.etag,
            last_modified=self.last_modified,
            content_type=self.content_type,
            description=self.description,
            referer=self.referer,
            user_agent=self.user_agent,
            cookies=self.cookies,
            headers_json=self.headers_json,
            auth_user=self.auth_user,
            auth_pass=self.auth_pass,
            max_connections=self.max_connections,
            speed_limit_kbps=self.speed_limit_kbps,
            speed_limit_enabled=self.speed_limit_enabled,
            media_mode=self.media_mode,
            media_format=self.media_format,
            on_complete_json=self.on_complete_json,
            error_message=self.error_message,
            created_at=self.created_at,
            last_try_at=self.last_try_at,
            completed_at=self.completed_at,
            segments=[
                SegmentState(
                    seg_id=s.seg_id,
                    start=s.start,
                    current=s.current,
                    end=s.end,
                    status=s.status,
                    speed_bps=s.speed_bps,
                    error=s.error,
                )
                for s in self.segments
            ],
        )


@dataclass
class CategoryConfig:
    """Download file-type category and target save directory."""

    name: str
    extensions: list[str] = field(default_factory=list)
    save_dir: str = ""
    is_builtin: bool = False


@dataclass
class QueueConfig:
    """Download queue and schedule settings."""

    name: str
    is_builtin: bool = False
    max_concurrent: int = 4
    schedule_enabled: bool = False
    start_time: str = "00:00"
    stop_time: str = "00:00"
    stop_time_enabled: bool = False
    schedule_mode: str = "daily"  # once | daily | weekly
    days_mask: int = 0b1111111  # Mon=bit0 .. Sun=bit6
    start_on_launch: bool = False
    post_action: str = "none"  # none | exit_idm | shutdown | sleep | hibernate
    retries: int = 5


@dataclass
class SiteLogin:
    """Saved Basic Auth login credential for a site host pattern."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    host_pattern: str = ""
    username: str = ""
    password: str = ""


@dataclass
class GrabberProject:
    """Saved Site Grabber crawl result."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    name: str = ""
    start_url: str = ""
    created_at: float = field(default_factory=time.time)
    files_json: str = "[]"

    @property
    def files(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.files_json or "[]")
            return data if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []


def default_data_dir() -> Path:
    """Default persistent data directory for IDM Copy."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "IDMCopy"


def default_downloads_dir() -> Path:
    """Default base downloads directory."""
    if sys.platform.startswith("linux"):
        xdg_dl = os.environ.get("XDG_DOWNLOAD_DIR", "").strip()
        if xdg_dl:
            return Path(xdg_dl) / "IDM"
    return Path.home() / "Downloads" / "IDM"


@dataclass
class AppSettings:
    """Application-wide configurable preferences matching IDM Options."""

    default_save_dir: str = field(default_factory=lambda: str(default_downloads_dir()))
    temp_dir: str = field(default_factory=lambda: str(default_data_dir() / "temp"))
    default_connections: int = 8
    dynamic_segmentation: bool = True
    connect_timeout: int = 15
    read_timeout: int = 30
    max_retries: int = 5
    retry_delay: float = 2.0
    global_speed_limit_enabled: bool = False
    global_speed_limit_kbps: int = 1024
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    proxy_mode: str = "none"  # none | system | manual
    proxy_type: str = "http"  # http | socks5
    proxy_host: str = ""
    proxy_port: int = 8080
    proxy_user: str = ""
    proxy_pass: str = ""
    monitor_clipboard: bool = True
    show_info_dialog: bool = True
    show_progress_dialog: bool = True
    show_complete_dialog: bool = True
    minimize_to_tray: bool = True
    play_sounds: bool = True
    start_with_windows: bool = False
    bridge_enabled: bool = True
    bridge_port: int = 16888
    theme: str = "classic"  # classic | light | dark
    language: str = "en"  # en | vi
    toolbar_style: str = "classic_large"  # classic_large | classic_small | modern_large | modern_small
    toolbar_show_labels: bool = True
    show_drop_target: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppSettings:
        base = cls()
        for key, val in data.items():
            if hasattr(base, key):
                expected_type = type(getattr(base, key))
                try:
                    if expected_type is bool:
                        if isinstance(val, str):
                            setattr(base, key, val.lower() in ("1", "true", "yes", "on"))
                        else:
                            setattr(base, key, bool(val))
                    elif expected_type is int:
                        setattr(base, key, int(val))
                    elif expected_type is float:
                        setattr(base, key, float(val))
                    else:
                        setattr(base, key, str(val))
                except (TypeError, ValueError):
                    pass
        return base

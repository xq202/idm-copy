"""SQLite persistence layer for downloads, segments, categories, queues, logins, and settings."""

from __future__ import annotations

import fnmatch
import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .models import (
    AppSettings,
    CategoryConfig,
    DownloadItem,
    DownloadStatus,
    GrabberProject,
    QueueConfig,
    SegmentState,
    SiteLogin,
)

BUILTIN_CATEGORY_DEFS: list[tuple[str, list[str], str]] = [
    (
        "Compressed",
        ["zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cab", "arj", "lzh", "z"],
        "Compressed",
    ),
    (
        "Documents",
        ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "csv", "odt", "epub"],
        "Documents",
    ),
    (
        "Music",
        ["mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "opus", "mid"],
        "Music",
    ),
    (
        "Programs",
        ["exe", "msi", "dmg", "deb", "rpm", "apk", "appimage", "bat", "jar"],
        "Programs",
    ),
    (
        "Video",
        ["mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "mpg", "mpeg", "ts", "3gp"],
        "Video",
    ),
    ("General", [], ""),
]


class Database:
    """Thread-safe SQLite database wrapper with WAL mode and automatic schema seeding."""

    def __init__(self, db_path: str | Path, default_save_dir: str | None = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._create_schema()
            self._migrate_schema()
            self._seed_defaults(default_save_dir)

    @property
    def is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS downloads (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                final_url TEXT NOT NULL DEFAULT '',
                filename TEXT NOT NULL DEFAULT '',
                save_dir TEXT NOT NULL DEFAULT '',
                save_path TEXT NOT NULL DEFAULT '',
                temp_path TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'General',
                queue_name TEXT NOT NULL DEFAULT 'Main Download Queue',
                queue_order INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'Queued',
                total_size INTEGER NOT NULL DEFAULT -1,
                downloaded_size INTEGER NOT NULL DEFAULT 0,
                speed_bps REAL NOT NULL DEFAULT 0.0,
                eta_seconds REAL,
                resume_capable INTEGER NOT NULL DEFAULT 0,
                etag TEXT NOT NULL DEFAULT '',
                last_modified TEXT NOT NULL DEFAULT '',
                content_type TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                referer TEXT NOT NULL DEFAULT '',
                user_agent TEXT NOT NULL DEFAULT '',
                cookies TEXT NOT NULL DEFAULT '',
                headers_json TEXT NOT NULL DEFAULT '{}',
                auth_user TEXT NOT NULL DEFAULT '',
                auth_pass TEXT NOT NULL DEFAULT '',
                max_connections INTEGER NOT NULL DEFAULT 8,
                speed_limit_kbps INTEGER NOT NULL DEFAULT 0,
                speed_limit_enabled INTEGER NOT NULL DEFAULT 0,
                media_mode TEXT NOT NULL DEFAULT 'http',
                media_format TEXT NOT NULL DEFAULT '',
                on_complete_json TEXT NOT NULL DEFAULT '{}',
                error_message TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL DEFAULT 0.0,
                last_try_at REAL NOT NULL DEFAULT 0.0,
                completed_at REAL NOT NULL DEFAULT 0.0,
                segments_json TEXT NOT NULL DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS categories (
                name TEXT PRIMARY KEY,
                extensions_json TEXT NOT NULL DEFAULT '[]',
                save_dir TEXT NOT NULL DEFAULT '',
                is_builtin INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS queues (
                name TEXT PRIMARY KEY,
                is_builtin INTEGER NOT NULL DEFAULT 0,
                max_concurrent INTEGER NOT NULL DEFAULT 4,
                schedule_enabled INTEGER NOT NULL DEFAULT 0,
                start_time TEXT NOT NULL DEFAULT '00:00',
                stop_time TEXT NOT NULL DEFAULT '00:00',
                stop_time_enabled INTEGER NOT NULL DEFAULT 0,
                schedule_mode TEXT NOT NULL DEFAULT 'daily',
                days_mask INTEGER NOT NULL DEFAULT 127,
                start_on_launch INTEGER NOT NULL DEFAULT 0,
                post_action TEXT NOT NULL DEFAULT 'none',
                retries INTEGER NOT NULL DEFAULT 5
            );

            CREATE TABLE IF NOT EXISTS site_logins (
                id TEXT PRIMARY KEY,
                host_pattern TEXT NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                password TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS grabber_projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                start_url TEXT NOT NULL,
                created_at REAL NOT NULL DEFAULT 0.0,
                files_json TEXT NOT NULL DEFAULT '[]'
            );
            """
        )
        self._conn.commit()

    def _migrate_schema(self) -> None:
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(downloads)").fetchall()
        }
        if "media_mode" not in cols:
            self._conn.execute(
                "ALTER TABLE downloads ADD COLUMN media_mode TEXT NOT NULL DEFAULT 'http'"
            )
        if "media_format" not in cols:
            self._conn.execute(
                "ALTER TABLE downloads ADD COLUMN media_format TEXT NOT NULL DEFAULT ''"
            )
        self._conn.commit()

    def _seed_defaults(self, default_save_dir: str | None = None) -> None:
        existing_settings = self._load_raw_settings()
        base_settings = AppSettings()
        if default_save_dir:
            base_settings.default_save_dir = str(default_save_dir)
        if "temp_dir" not in existing_settings:
            base_settings.temp_dir = str(self.db_path.parent / "temp")

        defaults_dict = base_settings.to_dict()
        for key, val in defaults_dict.items():
            if key not in existing_settings:
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, str(val)),
                )

        effective_save_dir = existing_settings.get("default_save_dir", base_settings.default_save_dir)
        cat_count = self._conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
        if cat_count == 0:
            for name, exts, subfolder in BUILTIN_CATEGORY_DEFS:
                save_dir = (
                    str(Path(effective_save_dir) / subfolder)
                    if subfolder
                    else str(Path(effective_save_dir))
                )
                self._conn.execute(
                    "INSERT INTO categories (name, extensions_json, save_dir, is_builtin) VALUES (?, ?, ?, 1)",
                    (name, json.dumps(exts), save_dir),
                )

        queue_count = self._conn.execute("SELECT COUNT(*) FROM queues").fetchone()[0]
        if queue_count == 0:
            self.save_queue(QueueConfig(name="Main Download Queue", is_builtin=True, max_concurrent=4))
            self.save_queue(QueueConfig(name="Synchronization Queue", is_builtin=True, max_concurrent=2))

        self._conn.commit()

    def _load_raw_settings(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

    # ── Settings ─────────────────────────────────────────────────────────────

    def load_settings(self) -> AppSettings:
        with self._lock:
            return AppSettings.from_dict(self._load_raw_settings())

    def save_settings(self, settings: AppSettings) -> None:
        with self._lock:
            for key, val in settings.to_dict().items():
                self._conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, str(val)),
                )
            self._conn.commit()

    def get_ui_pref(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key=?", (f"ui.{key}",)).fetchone()
            return row["value"] if row else default

    def set_ui_pref(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (f"ui.{key}", str(value)),
            )
            self._conn.commit()

    # ── Downloads ────────────────────────────────────────────────────────────

    @staticmethod
    def _row_to_download(row: sqlite3.Row) -> DownloadItem:
        raw_segs = json.loads(row["segments_json"] or "[]")
        segments = [SegmentState.from_dict(s) for s in raw_segs]
        try:
            status = DownloadStatus(row["status"])
        except ValueError:
            status = DownloadStatus.PAUSED
        return DownloadItem(
            id=row["id"],
            url=row["url"],
            final_url=row["final_url"],
            filename=row["filename"],
            save_dir=row["save_dir"],
            save_path=row["save_path"],
            temp_path=row["temp_path"],
            category=row["category"],
            queue_name=row["queue_name"],
            queue_order=int(row["queue_order"]),
            status=status,
            total_size=int(row["total_size"]),
            downloaded_size=int(row["downloaded_size"]),
            speed_bps=float(row["speed_bps"]),
            eta_seconds=row["eta_seconds"],
            resume_capable=bool(row["resume_capable"]),
            etag=row["etag"],
            last_modified=row["last_modified"],
            content_type=row["content_type"],
            description=row["description"],
            referer=row["referer"],
            user_agent=row["user_agent"],
            cookies=row["cookies"],
            headers_json=row["headers_json"],
            auth_user=row["auth_user"],
            auth_pass=row["auth_pass"],
            max_connections=int(row["max_connections"]),
            speed_limit_kbps=int(row["speed_limit_kbps"]),
            speed_limit_enabled=bool(row["speed_limit_enabled"]),
            media_mode=str(row["media_mode"]) if "media_mode" in row.keys() else "http",
            media_format=str(row["media_format"]) if "media_format" in row.keys() else "",
            on_complete_json=row["on_complete_json"],
            error_message=row["error_message"],
            created_at=float(row["created_at"]),
            last_try_at=float(row["last_try_at"]),
            completed_at=float(row["completed_at"]),
            segments=segments,
        )

    def load_downloads(self) -> list[DownloadItem]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC"
            ).fetchall()
            return [self._row_to_download(r) for r in rows]

    def save_download(self, item: DownloadItem) -> None:
        segs_json = json.dumps([s.to_dict() for s in item.segments])
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO downloads (
                    id, url, final_url, filename, save_dir, save_path, temp_path,
                    category, queue_name, queue_order, status, total_size, downloaded_size,
                    speed_bps, eta_seconds, resume_capable, etag, last_modified, content_type,
                    description, referer, user_agent, cookies, headers_json, auth_user,
                    auth_pass, max_connections, speed_limit_kbps, speed_limit_enabled,
                    media_mode, media_format,
                    on_complete_json, error_message, created_at, last_try_at, completed_at,
                    segments_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    url=excluded.url,
                    final_url=excluded.final_url,
                    filename=excluded.filename,
                    save_dir=excluded.save_dir,
                    save_path=excluded.save_path,
                    temp_path=excluded.temp_path,
                    category=excluded.category,
                    queue_name=excluded.queue_name,
                    queue_order=excluded.queue_order,
                    status=excluded.status,
                    total_size=excluded.total_size,
                    downloaded_size=excluded.downloaded_size,
                    speed_bps=excluded.speed_bps,
                    eta_seconds=excluded.eta_seconds,
                    resume_capable=excluded.resume_capable,
                    etag=excluded.etag,
                    last_modified=excluded.last_modified,
                    content_type=excluded.content_type,
                    description=excluded.description,
                    referer=excluded.referer,
                    user_agent=excluded.user_agent,
                    cookies=excluded.cookies,
                    headers_json=excluded.headers_json,
                    auth_user=excluded.auth_user,
                    auth_pass=excluded.auth_pass,
                    max_connections=excluded.max_connections,
                    speed_limit_kbps=excluded.speed_limit_kbps,
                    speed_limit_enabled=excluded.speed_limit_enabled,
                    media_mode=excluded.media_mode,
                    media_format=excluded.media_format,
                    on_complete_json=excluded.on_complete_json,
                    error_message=excluded.error_message,
                    created_at=excluded.created_at,
                    last_try_at=excluded.last_try_at,
                    completed_at=excluded.completed_at,
                    segments_json=excluded.segments_json
                """,
                (
                    item.id,
                    item.url,
                    item.final_url,
                    item.filename,
                    item.save_dir,
                    item.save_path,
                    item.temp_path,
                    item.category,
                    item.queue_name,
                    item.queue_order,
                    item.status.value,
                    item.total_size,
                    item.downloaded_size,
                    item.speed_bps,
                    item.eta_seconds,
                    int(item.resume_capable),
                    item.etag,
                    item.last_modified,
                    item.content_type,
                    item.description,
                    item.referer,
                    item.user_agent,
                    item.cookies,
                    item.headers_json,
                    item.auth_user,
                    item.auth_pass,
                    item.max_connections,
                    item.speed_limit_kbps,
                    int(item.speed_limit_enabled),
                    item.media_mode,
                    item.media_format,
                    item.on_complete_json,
                    item.error_message,
                    item.created_at,
                    item.last_try_at,
                    item.completed_at,
                    segs_json,
                ),
            )
            self._conn.commit()

    def delete_download(self, item_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM downloads WHERE id=?", (item_id,))
            self._conn.commit()

    def next_queue_order(self, queue_name: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(queue_order), 0) AS max_ord FROM downloads WHERE queue_name=?",
                (queue_name,),
            ).fetchone()
            return int(row["max_ord"]) + 1

    # ── Categories ───────────────────────────────────────────────────────────

    def load_categories(self) -> list[CategoryConfig]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM categories ORDER BY is_builtin DESC, name COLLATE NOCASE ASC"
            ).fetchall()
            return [
                CategoryConfig(
                    name=r["name"],
                    extensions=list(json.loads(r["extensions_json"] or "[]")),
                    save_dir=r["save_dir"],
                    is_builtin=bool(r["is_builtin"]),
                )
                for r in rows
            ]

    def save_category(self, category: CategoryConfig) -> None:
        cleaned_exts = [e.lower().lstrip(".").strip() for e in category.extensions if e.strip()]
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO categories (name, extensions_json, save_dir, is_builtin)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    extensions_json=excluded.extensions_json,
                    save_dir=excluded.save_dir
                """,
                (category.name, json.dumps(cleaned_exts), category.save_dir, int(category.is_builtin)),
            )
            self._conn.commit()

    def delete_category(self, name: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT is_builtin FROM categories WHERE name=?", (name,)).fetchone()
            if not row or row["is_builtin"]:
                return False
            self._conn.execute("DELETE FROM categories WHERE name=?", (name,))
            self._conn.commit()
            return True

    def resolve_category_for_filename(self, filename: str) -> CategoryConfig:
        ext = os.path.splitext(filename)[1].lower().lstrip(".")
        categories = self.load_categories()
        if ext:
            # Prefer user-defined categories over built-ins when extensions overlap
            ordered = sorted(categories, key=lambda c: (c.is_builtin, c.name.lower()))
            for cat in ordered:
                if ext in {e.lower().lstrip(".") for e in cat.extensions}:
                    return cat
        for cat in categories:
            if cat.name == "General":
                return cat
        settings = self.load_settings()
        return CategoryConfig(name="General", extensions=[], save_dir=settings.default_save_dir, is_builtin=True)

    # ── Queues ───────────────────────────────────────────────────────────────

    def load_queues(self) -> list[QueueConfig]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM queues ORDER BY is_builtin DESC, name COLLATE NOCASE ASC"
            ).fetchall()
            return [
                QueueConfig(
                    name=r["name"],
                    is_builtin=bool(r["is_builtin"]),
                    max_concurrent=int(r["max_concurrent"]),
                    schedule_enabled=bool(r["schedule_enabled"]),
                    start_time=r["start_time"],
                    stop_time=r["stop_time"],
                    stop_time_enabled=bool(r["stop_time_enabled"]),
                    schedule_mode=r["schedule_mode"],
                    days_mask=int(r["days_mask"]),
                    start_on_launch=bool(r["start_on_launch"]),
                    post_action=r["post_action"],
                    retries=int(r["retries"]),
                )
                for r in rows
            ]

    def get_queue(self, name: str) -> QueueConfig | None:
        for q in self.load_queues():
            if q.name == name:
                return q
        return None

    def save_queue(self, queue: QueueConfig) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO queues (
                    name, is_builtin, max_concurrent, schedule_enabled, start_time,
                    stop_time, stop_time_enabled, schedule_mode, days_mask,
                    start_on_launch, post_action, retries
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    max_concurrent=excluded.max_concurrent,
                    schedule_enabled=excluded.schedule_enabled,
                    start_time=excluded.start_time,
                    stop_time=excluded.stop_time,
                    stop_time_enabled=excluded.stop_time_enabled,
                    schedule_mode=excluded.schedule_mode,
                    days_mask=excluded.days_mask,
                    start_on_launch=excluded.start_on_launch,
                    post_action=excluded.post_action,
                    retries=excluded.retries
                """,
                (
                    queue.name,
                    int(queue.is_builtin),
                    queue.max_concurrent,
                    int(queue.schedule_enabled),
                    queue.start_time,
                    queue.stop_time,
                    int(queue.stop_time_enabled),
                    queue.schedule_mode,
                    queue.days_mask,
                    int(queue.start_on_launch),
                    queue.post_action,
                    queue.retries,
                ),
            )
            self._conn.commit()

    def delete_queue(self, name: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT is_builtin FROM queues WHERE name=?", (name,)).fetchone()
            if not row or row["is_builtin"]:
                return False
            self._conn.execute(
                "UPDATE downloads SET queue_name='Main Download Queue' WHERE queue_name=?",
                (name,),
            )
            self._conn.execute("DELETE FROM queues WHERE name=?", (name,))
            self._conn.commit()
            return True

    # ── Site Logins ──────────────────────────────────────────────────────────

    def load_site_logins(self) -> list[SiteLogin]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM site_logins ORDER BY host_pattern ASC").fetchall()
            return [
                SiteLogin(
                    id=r["id"],
                    host_pattern=r["host_pattern"],
                    username=r["username"],
                    password=r["password"],
                )
                for r in rows
            ]

    def save_site_login(self, login: SiteLogin) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO site_logins (id, host_pattern, username, password)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    host_pattern=excluded.host_pattern,
                    username=excluded.username,
                    password=excluded.password
                """,
                (login.id, login.host_pattern.strip(), login.username, login.password),
            )
            self._conn.commit()

    def delete_site_login(self, login_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM site_logins WHERE id=?", (login_id,))
            self._conn.commit()

    def find_login_for_url(self, url: str) -> SiteLogin | None:
        host = (urlsplit(url).hostname or "").lower()
        if not host:
            return None
        for login in self.load_site_logins():
            pattern = login.host_pattern.lower().strip()
            if not pattern:
                continue
            if host == pattern or fnmatch.fnmatch(host, pattern) or fnmatch.fnmatch(url.lower(), pattern):
                return login
        return None

    # ── Grabber Projects ─────────────────────────────────────────────────────

    def load_grabber_projects(self) -> list[GrabberProject]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM grabber_projects ORDER BY created_at DESC"
            ).fetchall()
            return [
                GrabberProject(
                    id=r["id"],
                    name=r["name"],
                    start_url=r["start_url"],
                    created_at=float(r["created_at"]),
                    files_json=r["files_json"],
                )
                for r in rows
            ]

    def save_grabber_project(self, project: GrabberProject) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO grabber_projects (id, name, start_url, created_at, files_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    start_url=excluded.start_url,
                    created_at=excluded.created_at,
                    files_json=excluded.files_json
                """,
                (project.id, project.name, project.start_url, project.created_at, project.files_json),
            )
            self._conn.commit()

    def delete_grabber_project(self, project_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM grabber_projects WHERE id=?", (project_id,))
            self._conn.commit()

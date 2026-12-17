"""Site Grabber recursive crawler for extracting downloadable files from websites."""

from __future__ import annotations

import posixpath
import threading
from collections import deque
from dataclasses import dataclass
from typing import Callable
from urllib.parse import unquote, urljoin, urlsplit, urldefrag

from bs4 import BeautifulSoup

from .engine import build_requests_session
from .models import AppSettings
from .utils import is_valid_http_url, sanitize_filename

FILE_TYPE_GROUPS: dict[str, set[str]] = {
    "Images": {"jpg", "jpeg", "png", "gif", "webp", "svg", "bmp", "ico", "tiff"},
    "Videos": {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "ts"},
    "Audio": {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "opus"},
    "Documents": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "epub", "rtf"},
    "Archives": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"},
    "Programs": {"exe", "msi", "dmg", "deb", "rpm", "apk", "jar"},
}

HTML_LIKE_EXTS = {"", "html", "htm", "php", "asp", "aspx", "jsp", "cfm", "cgi"}


@dataclass
class GrabbedFile:
    """Discovered downloadable resource found during Site Grabber crawl."""

    url: str
    filename: str
    file_type: str
    category: str
    source_page: str


def _classify_extension(ext: str) -> str:
    ext_l = ext.lower().lstrip(".")
    for group_name, exts in FILE_TYPE_GROUPS.items():
        if ext_l in exts:
            return group_name
    return "Other"


class SiteGrabber:
    """BFS website crawler extracting links matching requested file types and depth."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings

    def crawl(
        self,
        start_url: str,
        *,
        max_depth: int = 1,
        same_domain_only: bool = True,
        max_pages: int = 40,
        max_files: int = 500,
        include_groups: set[str] | None = None,
        custom_extensions: set[str] | None = None,
        progress_cb: Callable[[int, int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[GrabbedFile]:
        if not is_valid_http_url(start_url):
            return []

        max_depth = max(0, min(5, int(max_depth)))
        start_host = (urlsplit(start_url).hostname or "").lower()
        target_groups = include_groups if include_groups is not None else set(FILE_TYPE_GROUPS.keys())
        custom_exts = {e.lower().lstrip(".").strip() for e in (custom_extensions or set()) if e.strip()}

        session = build_requests_session(self.settings)
        timeout = (self.settings.connect_timeout, self.settings.read_timeout)

        visited_pages: set[str] = set()
        seen_files: set[str] = set()
        found_files: list[GrabbedFile] = []
        queue: deque[tuple[str, int]] = deque([(urldefrag(start_url)[0], 0)])

        try:
            while queue and len(visited_pages) < max_pages and len(found_files) < max_files:
                if cancel_event and cancel_event.is_set():
                    break

                page_url, depth = queue.popleft()
                if page_url in visited_pages:
                    continue
                if same_domain_only and (urlsplit(page_url).hostname or "").lower() != start_host:
                    continue

                visited_pages.add(page_url)
                if progress_cb:
                    progress_cb(len(visited_pages), len(found_files), page_url)

                try:
                    resp = session.get(page_url, timeout=timeout, allow_redirects=True)
                except Exception:
                    continue

                ctype = resp.headers.get("Content-Type", "").lower()
                if resp.status_code >= 400 or ("html" not in ctype and "xml" not in ctype):
                    resp.close()
                    continue

                html = resp.text
                base_url = resp.url or page_url
                resp.close()

                soup = BeautifulSoup(html, "html.parser")
                candidates: list[tuple[str, bool]] = []
                for tag in soup.find_all("a", href=True):
                    candidates.append((tag["href"], True))
                for tag_name, attr in (("img", "src"), ("video", "src"), ("audio", "src"), ("source", "src")):
                    for tag in soup.find_all(tag_name):
                        val = tag.get(attr)
                        if val:
                            candidates.append((val, False))

                for raw_ref, can_crawl_page in candidates:
                    if len(found_files) >= max_files:
                        break
                    abs_url, _ = urldefrag(urljoin(base_url, str(raw_ref).strip()))
                    if not is_valid_http_url(abs_url):
                        continue

                    parsed = urlsplit(abs_url)
                    if same_domain_only and (parsed.hostname or "").lower() != start_host:
                        continue

                    basename = unquote(posixpath.basename(parsed.path))
                    ext = posixpath.splitext(basename)[1].lower().lstrip(".")
                    group = _classify_extension(ext)

                    matches_ext = (ext in custom_exts) if custom_exts else False
                    matches_group = ext != "" and group in target_groups and ext not in HTML_LIKE_EXTS
                    if (matches_group or matches_ext) and abs_url not in seen_files:
                        seen_files.add(abs_url)
                        safe_name = sanitize_filename(basename or f"file.{ext or 'bin'}")
                        found_files.append(
                            GrabbedFile(
                                url=abs_url,
                                filename=safe_name,
                                file_type=ext.upper() or "FILE",
                                category=group if group != "Other" else "General",
                                source_page=base_url,
                            )
                        )
                    elif can_crawl_page and depth < max_depth and ext in HTML_LIKE_EXTS:
                        if abs_url not in visited_pages:
                            queue.append((abs_url, depth + 1))

                if progress_cb:
                    progress_cb(len(visited_pages), len(found_files), page_url)
        finally:
            session.close()

        return found_files

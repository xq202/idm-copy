"""Streaming media resolver and download tasks (HLS .m3u8 with AES-128 + yt-dlp + ffmpeg)."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import requests

from .dns_fallback import install_doh_fallback, resolve_all_ips
from .fast_http import (
    NativeCurlWorker,
    NativeHttpError,
    NativeNetworkError,
    NativeTransferAborted,
    is_native_curl_available,
)
from .models import AppSettings, DownloadItem, DownloadStatus, SegmentState
from .speed_limiter import TokenBucketLimiter
from .utils import (
    HEAVY_FILE_IO_THRESHOLD,
    LOW_IO_COPY_RATE_BPS,
    clear_sparse_attribute,
    hidden_subprocess_kwargs,
    install_silent_subprocess,
    low_io_command_prefix,
    low_io_subprocess_kwargs,
    move_file_low_io,
    open_sparse_random_file,
    run_low_io_subprocess,
    sanitize_filename,
    set_process_low_io_priority,
    unique_filepath,
    windows_background_io_mode,
    write_all_at,
)

install_silent_subprocess()
install_doh_fallback()

if TYPE_CHECKING:
    from .engine import DownloadManager

_VIDEO_SITE_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "facebook.com",
    "fb.watch",
    "tiktok.com",
    "vimeo.com",
    "bilibili.com",
    "dailymotion.com",
    "dai.ly",
    "twitch.tv",
    "x.com",
    "twitter.com",
    "instagram.com",
    "soundcloud.com",
    "reddit.com",
    "v.redd.it",
    "vk.com",
    "ok.ru",
    "streamable.com",
    "rumble.com",
    "odysee.com",
)

_MEDIA_CACHE_LOCK = threading.Lock()
_MEDIA_CACHE: dict[tuple[str, bool], tuple[float, "MediaResolveResult"]] = {}
_CACHE_TTL_SEC = 300.0

_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("([^"]*)"|[^,]*)')


def get_ffmpeg_path() -> str:
    """Locate system ffmpeg or bundled imageio-ffmpeg binary."""
    found = shutil.which("ffmpeg")
    if found and os.path.isfile(found):
        return found
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    return ""


def get_deno_path() -> str:
    """Locate deno JS runtime executable (from Scripts/.venv, frozen bundle, or PATH) for yt-dlp."""
    try:
        import deno

        exe = deno.find_deno_bin()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    search_dirs: list[Path] = [
        Path(sys.executable).resolve().parent,
        Path(sys.executable).resolve().parent / "_internal",
    ]
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        search_dirs.insert(0, Path(meipass))
    for d in search_dirs:
        for name in ("deno.exe", "deno"):
            cand = d / name
            if cand.is_file():
                return str(cand)
    found = shutil.which("deno")
    return found if (found and os.path.isfile(found)) else ""


def extract_facebook_video_url(url: str) -> str:
    """Extract canonical https://www.facebook.com/watch/?v=<id> from fbcdn efg parameter if present."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if "fbcdn.net" not in host:
        return ""
    qs = parse_qs(parsed.query)
    efg_vals = qs.get("efg")
    if not efg_vals:
        return ""
    raw_efg = efg_vals[0]
    try:
        padded = raw_efg + "=" * ((4 - len(raw_efg) % 4) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="ignore")
        obj = json.loads(decoded)
        vid = obj.get("video_id")
        if vid:
            return f"https://www.facebook.com/watch/?v={vid}"
    except Exception:
        pass
    return ""


def extract_video_id_from_url(url: str) -> str:
    """Extract canonical platform video ID from YouTube, Facebook, TikTok, or X/Twitter URLs."""
    raw = (url or "").strip()
    if not raw:
        return ""
    fb_watch = extract_facebook_video_url(raw)
    if fb_watch:
        return fb_watch.rsplit("v=", 1)[-1]
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    qs = parse_qs(parsed.query)

    if host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        v = (qs.get("v") or [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", v):
            return v
        m = re.match(r"^/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})(?:/|$)", path)
        if m:
            return m.group(1)
    elif host == "youtu.be" or host.endswith(".youtu.be"):
        seg = path.strip("/").split("/")[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", seg):
            return seg
    elif "facebook.com" in host or host == "fb.watch" or host.endswith(".fb.watch"):
        m = re.search(r"/videos/(?:pcb\.\d+/)?(\d{6,25})(?:/|$)", path)
        if m:
            return m.group(1)
        m = re.search(r"/reel/(\d{6,25})(?:/|$)", path)
        if m:
            return m.group(1)
        v = (qs.get("v") or [""])[0]
        if re.fullmatch(r"\d{6,25}", v):
            return v
    elif "tiktok.com" in host:
        m = re.search(r"/video/(\d+)", path)
        if m:
            return m.group(1)
    elif host == "x.com" or host.endswith(".x.com") or "twitter.com" in host:
        m = re.search(r"/status/(\d+)", path)
        if m:
            return m.group(1)
    return ""


def canonicalize_video_url(url: str) -> str:
    """Normalize fbcdn video links and strip YouTube playlist/tracking query params."""
    raw = (url or "").strip()
    if not raw:
        return ""
    fb_canonical = extract_facebook_video_url(raw)
    if fb_canonical:
        return fb_canonical
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    qs = parse_qs(parsed.query)

    if host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        if path == "/watch":
            v = (qs.get("v") or [""])[0]
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", v):
                return f"https://www.youtube.com/watch?v={v}"
        m = re.match(r"^/(?:embed|live)/([A-Za-z0-9_-]{11})(?:/|$)", path)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
    elif host == "youtu.be" or host.endswith(".youtu.be"):
        seg = path.strip("/").split("/")[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", seg):
            return f"https://www.youtube.com/watch?v={seg}"
    return raw


def strip_byte_range_query(url: str) -> str:
    """Remove partial DASH bytestart/byteend/range query params from a direct media CDN URL."""
    parsed = urlsplit(url)
    if not parsed.query:
        return url
    qs = parse_qs(parsed.query, keep_blank_values=True)
    changed = False
    for k in ("bytestart", "byteend", "range"):
        if k in qs:
            qs.pop(k, None)
            changed = True
    if not changed:
        return url
    new_query = urlencode(qs, doseq=True)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))


def is_hls_url(url: str, content_type: str = "") -> bool:
    """Return True if URL or MIME type indicates an HLS (.m3u8) playlist."""
    if "mpegurl" in (content_type or "").lower():
        return True
    path = urlsplit(url).path.lower()
    return path.endswith(".m3u8") or ".m3u8" in path


def is_dash_url(url: str, content_type: str = "") -> bool:
    """Return True if URL or MIME type indicates a DASH (.mpd) manifest."""
    if "dash+xml" in (content_type or "").lower():
        return True
    path = urlsplit(url).path.lower()
    return path.endswith(".mpd")


def is_video_site_url(url: str) -> bool:
    """Return True if URL belongs to a video/audio platform handled by yt-dlp."""
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in _VIDEO_SITE_DOMAINS)


def detect_media_mode(url: str, content_type: str = "") -> str:
    """Classify URL into 'hls', 'ytdlp', or 'http'."""
    if is_hls_url(url, content_type):
        return "hls"
    if is_dash_url(url, content_type) or is_video_site_url(url) or extract_facebook_video_url(url):
        return "ytdlp"
    return "http"


@dataclass
class MediaFormat:
    """Selectable video or audio format exposed in browser panel & File Info dialog."""

    format_id: str
    label: str
    ext: str = "mp4"
    height: int = 0
    filesize: int = -1
    media_mode: str = "ytdlp"
    target_url: str = ""
    audio_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "format_id": self.format_id,
            "label": self.label,
            "ext": self.ext,
            "height": self.height,
            "filesize": self.filesize,
            "media_mode": self.media_mode,
            "target_url": self.target_url,
            "audio_only": self.audio_only,
        }


@dataclass
class MediaResolveResult:
    """Resolved media title and downloadable quality variants for a URL."""

    title: str = ""
    page_url: str = ""
    duration: float = 0.0
    formats: list[MediaFormat] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": not bool(self.error),
            "title": self.title,
            "page_url": self.page_url,
            "duration": self.duration,
            "formats": [f.to_dict() for f in self.formats],
            "error": self.error,
        }


def _netscape_cookie_domain(host: str) -> tuple[str, str]:
    """Return (domain, domain_specified) matching Netscape cookies.txt invariant."""
    clean = host.strip().lower()
    if not clean or "." not in clean:
        return (clean or "localhost"), "FALSE"
    try:
        ipaddress.ip_address(clean)
        return clean, "FALSE"
    except ValueError:
        pass
    parts = clean.split(".")
    if len(parts) >= 3 and not (len(parts[-1]) == 2 and len(parts[-2]) <= 3):
        return "." + ".".join(parts[-2:]), "TRUE"
    return "." + clean, "TRUE"


def cookies_header_to_netscape_file(cookies_header: str, url: str) -> str:
    """Write a Cookie HTTP header string into a temporary Netscape cookies.txt file."""
    parsed = urlsplit(url)
    host = parsed.hostname or "localhost"
    domain, domain_specified = _netscape_cookie_domain(host)
    secure = "TRUE" if parsed.scheme.lower() == "https" else "FALSE"
    expires = str(int(time.time()) + 86400)
    lines = ["# Netscape HTTP Cookie File"]
    for pair in cookies_header.split(";"):
        part = pair.strip()
        if not part or "=" not in part:
            continue
        name, val = part.split("=", 1)
        clean_name = re.sub(r"[\t\r\n]+", "", name).strip()
        clean_val = re.sub(r"[\t\r\n]+", "", val).strip()
        if not clean_name:
            continue
        lines.append(f"{domain}\t{domain_specified}\t/\t{secure}\t{expires}\t{clean_name}\t{clean_val}")
    fd, path = tempfile.mkstemp(prefix="idm_cookies_", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def _parse_attrs(raw: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(raw):
        key = m.group(1).strip().upper()
        val = m.group(3) if m.group(3) is not None else m.group(2).strip()
        attrs[key] = val
    return attrs


def parse_hls_playlist(
    url: str,
    settings: AppSettings,
    *,
    referer: str = "",
    user_agent: str = "",
    cookies: str = "",
    custom_headers: dict[str, str] | None = None,
) -> tuple[MediaResolveResult, list[dict[str, Any]]]:
    """Fetch and parse an HLS master or media playlist into formats and segment descriptors."""
    from .engine import build_requests_session

    session = build_requests_session(
        settings,
        referer=referer,
        user_agent=user_agent,
        cookies=cookies,
        custom_headers=custom_headers,
    )
    timeout = (settings.connect_timeout, settings.read_timeout)
    try:
        resp = session.get(url, allow_redirects=True, timeout=timeout)
        if resp.status_code >= 400:
            return (
                MediaResolveResult(
                    page_url=url,
                    error=f"HTTP {resp.status_code} {resp.reason or ''}".strip(),
                ),
                [],
            )
        base_url = resp.url or url
        text = resp.text
        resp.close()
    except requests.RequestException as exc:
        return MediaResolveResult(page_url=url, error=str(exc)), []
    finally:
        session.close()

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    base_name = unquote(posixpath.basename(urlsplit(base_url).path))
    stem = os.path.splitext(base_name)[0] or "video_stream"
    title = sanitize_filename(stem)

    # Check if Master Playlist
    if any(ln.startswith("#EXT-X-STREAM-INF") for ln in lines):
        variants: list[tuple[int, int, str]] = []
        pending_inf: dict[str, str] | None = None
        for ln in lines:
            if ln.startswith("#EXT-X-STREAM-INF:"):
                pending_inf = _parse_attrs(ln.split(":", 1)[1])
            elif not ln.startswith("#") and pending_inf is not None:
                variant_url = urljoin(base_url, ln)
                bw = 0
                try:
                    bw = int(pending_inf.get("BANDWIDTH", "0"))
                except ValueError:
                    bw = 0
                height = 0
                res = pending_inf.get("RESOLUTION", "")
                if "x" in res.lower():
                    try:
                        height = int(res.lower().split("x", 1)[1])
                    except ValueError:
                        height = 0
                variants.append((height, bw, variant_url))
                pending_inf = None

        variants.sort(key=lambda t: (t[0], t[1]), reverse=True)
        seen_urls: set[str] = set()
        formats: list[MediaFormat] = []
        for idx, (height, bw, v_url) in enumerate(variants, start=1):
            if v_url in seen_urls:
                continue
            seen_urls.add(v_url)
            if height > 0:
                label = f"{height}p MP4 (HLS)"
            elif bw > 0:
                label = f"{bw // 1000} kbps (HLS)"
            else:
                label = f"Stream #{idx} (HLS)"
            formats.append(
                MediaFormat(
                    format_id=f"hls_{idx}",
                    label=label,
                    ext="mp4",
                    height=height,
                    filesize=-1,
                    media_mode="hls",
                    target_url=v_url,
                )
            )
        return MediaResolveResult(title=title, page_url=base_url, formats=formats), []

    # Media Playlist
    media_seq = 0
    cur_key_method = "NONE"
    cur_key_uri = ""
    cur_iv_hex = ""
    cur_init_url = ""
    cur_dur = 0.0
    total_dur = 0.0
    segments: list[dict[str, Any]] = []

    for ln in lines:
        if ln.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                media_seq = int(ln.split(":", 1)[1].strip())
            except ValueError:
                media_seq = 0
        elif ln.startswith("#EXT-X-KEY:"):
            attrs = _parse_attrs(ln.split(":", 1)[1])
            cur_key_method = attrs.get("METHOD", "NONE").upper()
            raw_uri = attrs.get("URI", "")
            cur_key_uri = urljoin(base_url, raw_uri) if raw_uri else ""
            cur_iv_hex = attrs.get("IV", "")
        elif ln.startswith("#EXT-X-MAP:"):
            attrs = _parse_attrs(ln.split(":", 1)[1])
            raw_uri = attrs.get("URI", "")
            if raw_uri:
                cur_init_url = urljoin(base_url, raw_uri)
        elif ln.startswith("#EXTINF:"):
            dur_part = ln.split(":", 1)[1].split(",", 1)[0].strip()
            try:
                cur_dur = float(dur_part)
            except ValueError:
                cur_dur = 0.0
        elif not ln.startswith("#"):
            seg_url = urljoin(base_url, ln)
            idx = len(segments)
            segments.append(
                {
                    "index": idx,
                    "seq": media_seq + idx,
                    "url": seg_url,
                    "duration": cur_dur,
                    "key_method": cur_key_method,
                    "key_uri": cur_key_uri,
                    "iv_hex": cur_iv_hex,
                    "init_url": cur_init_url if idx == 0 else "",
                }
            )
            total_dur += cur_dur
            cur_dur = 0.0

    formats = [
        MediaFormat(
            format_id="hls_best",
            label="HLS Video Stream (MP4)",
            ext="mp4",
            height=0,
            filesize=-1,
            media_mode="hls",
            target_url=base_url,
        )
    ]
    return (
        MediaResolveResult(title=title, page_url=base_url, duration=total_dur, formats=formats),
        segments,
    )


def _proxy_url_from_settings(settings: AppSettings) -> str:
    if settings.proxy_mode == "manual" and settings.proxy_host.strip():
        scheme = "socks5" if settings.proxy_type == "socks5" else "http"
        creds = ""
        if settings.proxy_user:
            creds = f"{quote(settings.proxy_user, safe='')}:{quote(settings.proxy_pass, safe='')}@"
        return f"{scheme}://{creds}{settings.proxy_host.strip()}:{int(settings.proxy_port)}"
    return ""


def _build_ytdlp_formats(info: dict[str, Any], target_url: str) -> list[MediaFormat]:
    raw_formats = info.get("formats") or []
    best_audio_size = -1
    for f in raw_formats:
        if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none"):
            sz = f.get("filesize") or f.get("filesize_approx") or -1
            if sz and sz > best_audio_size:
                best_audio_size = int(sz)

    by_height: dict[int, dict[str, Any]] = {}
    for f in raw_formats:
        vcodec = f.get("vcodec")
        if not vcodec or vcodec == "none":
            continue
        h = int(f.get("height") or 0)
        if h <= 0:
            continue
        sz = int(f.get("filesize") or f.get("filesize_approx") or -1)
        prev = by_height.get(h)
        is_mp4 = (f.get("ext") == "mp4")
        prev_is_mp4 = (prev.get("ext") == "mp4") if prev else False
        score = (1 if is_mp4 else 0, sz, float(f.get("tbr") or 0))
        prev_score = (1 if prev_is_mp4 else 0, int(prev.get("filesize") or prev.get("filesize_approx") or -1), float(prev.get("tbr") or 0)) if prev else (-1, -2, -1.0)
        if prev is None or score > prev_score:
            by_height[h] = f

    results: list[MediaFormat] = []
    for h in sorted(by_height.keys(), reverse=True):
        vf = by_height[h]
        v_sz = int(vf.get("filesize") or vf.get("filesize_approx") or -1)
        has_audio = vf.get("acodec") not in (None, "none")
        est_size = v_sz
        if v_sz > 0 and not has_audio and best_audio_size > 0:
            est_size = v_sz + best_audio_size
        tag = f"{h}p MP4"
        if h >= 2160:
            tag = f"{h}p 4K MP4"
        elif h >= 1440:
            tag = f"{h}p 2K MP4"
        elif h >= 720:
            tag = f"{h}p HD MP4"
        fmt_sel = (
            f"bv*[height={h}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height={h}]+ba/b[height={h}]/"
            f"bv*[height<={h}]+ba/bv*+ba/b/best"
        )
        results.append(
            MediaFormat(
                format_id=fmt_sel,
                label=tag,
                ext="mp4",
                height=h,
                filesize=est_size,
                media_mode="ytdlp",
                target_url=target_url,
            )
        )

    if not results:
        ext = str(info.get("ext") or "mp4")
        sz = int(info.get("filesize") or info.get("filesize_approx") or -1)
        results.append(
            MediaFormat(
                format_id="bv*+ba/b/best",
                label=f"Best Quality ({ext.upper()})",
                ext=ext,
                height=int(info.get("height") or 0),
                filesize=sz,
                media_mode="ytdlp",
                target_url=target_url,
            )
        )

    results.append(
        MediaFormat(
            format_id="bestaudio_m4a",
            label="Audio M4A",
            ext="m4a",
            height=0,
            filesize=best_audio_size,
            media_mode="ytdlp",
            target_url=target_url,
            audio_only=True,
        )
    )
    results.append(
        MediaFormat(
            format_id="bestaudio_mp3",
            label="Audio MP3",
            ext="mp3",
            height=0,
            filesize=best_audio_size,
            media_mode="ytdlp",
            target_url=target_url,
            audio_only=True,
        )
    )
    return results


def _build_ydl_base_opts(
    settings: AppSettings,
    *,
    referer: str = "",
    user_agent: str = "",
    cookie_file: str = "",
) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": max(8, int(settings.connect_timeout)),
        "http_headers": {
            "User-Agent": user_agent.strip() or settings.user_agent,
        },
    }
    if referer.strip():
        opts["http_headers"]["Referer"] = referer.strip()
    proxy_url = _proxy_url_from_settings(settings)
    if proxy_url:
        opts["proxy"] = proxy_url
    if cookie_file:
        opts["cookiefile"] = cookie_file

    ffmpeg_exe = get_ffmpeg_path()
    if ffmpeg_exe:
        opts["ffmpeg_location"] = ffmpeg_exe

    deno_exe = get_deno_path()
    if deno_exe:
        opts["js_runtimes"] = {"deno": {"path": deno_exe}}
        deno_dir = str(Path(deno_exe).parent)
        cur_path = os.environ.get("PATH", "")
        if deno_dir not in cur_path:
            os.environ["PATH"] = f"{deno_dir}{os.pathsep}{cur_path}" if cur_path else deno_dir
    return opts


def resolve_media(
    url: str,
    settings: AppSettings,
    *,
    cookies: str = "",
    referer: str = "",
    user_agent: str = "",
    use_cache: bool = True,
) -> MediaResolveResult:
    """Resolve available streaming resolutions & formats for HLS or yt-dlp supported sites."""
    eff_url = canonicalize_video_url(url)
    expected_id = extract_video_id_from_url(eff_url)
    cache_key = (eff_url, bool(cookies.strip()))
    if use_cache:
        with _MEDIA_CACHE_LOCK:
            cached = _MEDIA_CACHE.get(cache_key)
            if cached and (time.monotonic() - cached[0]) < _CACHE_TTL_SEC:
                return cached[1]

    if is_hls_url(eff_url):
        res, _ = parse_hls_playlist(
            eff_url,
            settings,
            referer=referer,
            user_agent=user_agent,
            cookies=cookies,
        )
        if not res.error and use_cache:
            with _MEDIA_CACHE_LOCK:
                _MEDIA_CACHE[cache_key] = (time.monotonic(), res)
        return res

    cookie_file = ""
    try:
        import yt_dlp

        if cookies.strip():
            cookie_file = cookies_header_to_netscape_file(cookies, eff_url)

        def attempt_extract(use_cookie: bool) -> dict[str, Any]:
            ydl_opts = _build_ydl_base_opts(
                settings,
                referer=referer,
                user_agent=user_agent,
                cookie_file=cookie_file if use_cookie else "",
            )
            ydl_opts["skip_download"] = True
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(eff_url, download=False)
                if not isinstance(info, dict):
                    raise ValueError("No media found on page")
                return info

        try:
            info = attempt_extract(use_cookie=bool(cookie_file))
        except Exception:
            if not cookie_file:
                raise
            info = attempt_extract(use_cookie=False)

        if "entries" in info and info.get("entries"):
            entries = [e for e in info["entries"] if isinstance(e, dict)]
            if entries:
                matched = None
                if expected_id:
                    matched = next(
                        (e for e in entries if str(e.get("id") or "") == expected_id),
                        None,
                    )
                info = matched or entries[0]
        candidate_page = str(info.get("webpage_url") or info.get("original_url") or "").strip()
        resolved_url = (
            canonicalize_video_url(candidate_page)
            if candidate_page.startswith(("http://", "https://"))
            else eff_url
        )
        title = sanitize_filename(str(info.get("title") or "video"))
        duration = float(info.get("duration") or 0.0)
        formats = _build_ytdlp_formats(info, resolved_url)
        res = MediaResolveResult(
            title=title,
            page_url=resolved_url,
            duration=duration,
            formats=formats,
        )
        if use_cache:
            with _MEDIA_CACHE_LOCK:
                _MEDIA_CACHE[cache_key] = (time.monotonic(), res)
        return res
    except Exception as exc:
        return MediaResolveResult(page_url=eff_url, error=str(exc))
    finally:
        if cookie_file and os.path.exists(cookie_file):
            try:
                os.remove(cookie_file)
            except OSError:
                pass


class HlsDownloadTask:
    """Multi-threaded HLS (.m3u8) segment downloader with AES-128 decryption & pause/resume."""

    def __init__(
        self,
        item: DownloadItem,
        manager: DownloadManager,
        global_limiter: TokenBucketLimiter,
        site_login: Any = None,
        prev_task: Any = None,
    ) -> None:
        self.item = item
        self.manager = manager
        self.global_limiter = global_limiter
        self.site_login = site_login
        self._prev_task = prev_task
        self.item_limiter = TokenBucketLimiter(item.speed_limit_kbps, item.speed_limit_enabled)

        self._stop_event = threading.Event()
        self._pause_requested = False
        self._desired_stop_status = DownloadStatus.PAUSED
        self._seg_lock = threading.RLock()
        self._resp_lock = threading.Lock()
        self._active_responses: set[requests.Response] = set()
        self._active_curl_workers: set[NativeCurlWorker] = set()
        self._host_ips_cache: dict[str, list[str]] = {}
        self._key_cache: dict[str, bytes] = {}
        self._key_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._worker_errors: list[str] = []

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._pause_requested = False
        self._thread = threading.Thread(
            target=self._run,
            name=f"IDMHlsTask-{self.item.id}",
            daemon=True,
        )
        self._thread.start()

    def pause(self, status: DownloadStatus = DownloadStatus.PAUSED) -> None:
        from .engine import force_close_response

        self._pause_requested = True
        self._desired_stop_status = status
        self._stop_event.set()
        with self._resp_lock:
            resps = list(self._active_responses)
            curl_workers = list(self._active_curl_workers)
        for cw in curl_workers:
            try:
                cw.abort()
            except Exception:
                pass
        for r in resps:
            force_close_response(r)

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)

    def update_speed_limit(self, enabled: bool, kbps: int) -> None:
        self.item.speed_limit_enabled = bool(enabled)
        self.item.speed_limit_kbps = int(kbps)
        self.item_limiter.set_limit(kbps, enabled)

    def _consume_limiters(self, num_bytes: int) -> bool:
        if not self.global_limiter.consume(num_bytes, self._stop_event):
            return False
        if self.item.speed_limit_enabled:
            if not self.item_limiter.consume(num_bytes, self._stop_event):
                return False
        return True

    def _get_host_ips(self, url: str) -> list[str]:
        if self.manager.settings.proxy_mode == "manual":
            return []
        host = (urlsplit(url).hostname or "").strip().lower()
        if not host:
            return []
        with self._key_lock:
            cached = self._host_ips_cache.get(host)
        if cached is not None:
            return cached
        ips = resolve_all_ips(host)
        with self._key_lock:
            self._host_ips_cache[host] = ips
        return ips

    def _fetch_bytes(
        self,
        session: requests.Session | None,
        url: str,
        curl_worker: NativeCurlWorker | None = None,
        worker_idx: int = 0,
    ) -> bytes:
        if curl_worker is not None:
            chunks: list[bytes] = []
            ips = self._get_host_ips(url)
            resolved_ip = ips[worker_idx % len(ips)] if ips else ""

            def _on_chunk(chunk: bytes) -> bool:
                if self._stop_event.is_set():
                    return False
                if not self._consume_limiters(len(chunk)):
                    return False
                chunks.append(chunk)
                return True

            try:
                curl_worker.stream_request(
                    url,
                    referer=self.item.referer,
                    user_agent=self.item.user_agent,
                    cookies=self.item.cookies,
                    custom_headers=self.item.custom_headers,
                    resolved_ip=resolved_ip,
                    accept_encoding="",
                    stop_event=self._stop_event,
                    on_chunk=_on_chunk,
                )
            except NativeTransferAborted:
                return b""
            return b"".join(chunks)

        assert session is not None
        timeout = (self.manager.settings.connect_timeout, self.manager.settings.read_timeout)
        resp = session.get(url, stream=True, allow_redirects=True, timeout=timeout)
        with self._resp_lock:
            self._active_responses.add(resp)
        chunks = []
        try:
            if resp.status_code >= 400:
                raise requests.HTTPError(f"HTTP {resp.status_code}", response=resp)
            for chunk in resp.iter_content(chunk_size=131072):
                if self._stop_event.is_set():
                    return b""
                if not chunk:
                    continue
                if not self._consume_limiters(len(chunk)):
                    return b""
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            with self._resp_lock:
                self._active_responses.discard(resp)
            try:
                resp.close()
            except Exception:
                pass

    def _get_aes_key(
        self,
        session: requests.Session | None,
        key_uri: str,
        curl_worker: NativeCurlWorker | None = None,
        worker_idx: int = 0,
    ) -> bytes:
        with self._key_lock:
            if key_uri in self._key_cache:
                return self._key_cache[key_uri]
        raw = self._fetch_bytes(session, key_uri, curl_worker=curl_worker, worker_idx=worker_idx)
        if len(raw) != 16:
            raise ValueError(f"Invalid AES-128 key length ({len(raw)} bytes)")
        with self._key_lock:
            self._key_cache[key_uri] = raw
        return raw

    @staticmethod
    def _decrypt_aes128(payload: bytes, key: bytes, seq: int, iv_hex: str) -> bytes:
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import unpad

        if iv_hex:
            clean = iv_hex.lower().removeprefix("0x").rjust(32, "0")
            iv = bytes.fromhex(clean[:32])
        else:
            iv = seq.to_bytes(16, "big")
        cipher = AES.new(key, AES.MODE_CBC, iv=iv)
        decrypted = cipher.decrypt(payload)
        try:
            return unpad(decrypted, 16)
        except ValueError:
            return decrypted

    def _run(self) -> None:
        from .engine import _SpeedTracker, build_requests_session

        if self._prev_task is not None:
            self._prev_task.wait(timeout=5.0)
            self._prev_task = None
            if self._stop_event.is_set() or not self.manager.is_current_task(self.item.id, self):
                return

        self.item.last_try_at = time.time()
        self.item.error_message = ""
        self.item.status = DownloadStatus.CONNECTING
        self.manager._notify_status(self.item, task=self)

        settings = self.manager.settings
        target_url = self.item.final_url or self.item.url
        res, seg_defs = parse_hls_playlist(
            target_url,
            settings,
            referer=self.item.referer,
            user_agent=self.item.user_agent,
            cookies=self.item.cookies,
            custom_headers=self.item.custom_headers,
        )
        if not res.error and not seg_defs and res.formats:
            # Master playlist returned variants: pick first (highest resolution)
            chosen_url = res.formats[0].target_url
            res, seg_defs = parse_hls_playlist(
                chosen_url,
                settings,
                referer=self.item.referer,
                user_agent=self.item.user_agent,
                cookies=self.item.cookies,
                custom_headers=self.item.custom_headers,
            )

        if self._stop_event.is_set():
            self.item.status = self._desired_stop_status
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
            self.manager._on_task_finished(self.item, task=self)
            return

        if res.error or not seg_defs:
            self.item.status = DownloadStatus.ERROR
            self.item.error_message = res.error or "No HLS segments found in playlist"
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
            self.manager._on_task_finished(self.item, task=self)
            return

        hls_dir = Path(settings.temp_dir) / f"{self.item.id}_hls"
        hls_dir.mkdir(parents=True, exist_ok=True)
        total_segs = len(seg_defs)
        n_workers = max(1, min(self.item.max_connections, total_segs, 16))
        per_worker = max(1, (total_segs + n_workers - 1) // n_workers)

        with self._seg_lock:
            self.item.resume_capable = True
            self.item.segments = []
            for w_idx in range(n_workers):
                s_idx = w_idx * per_worker
                if s_idx >= total_segs:
                    break
                e_idx = min(total_segs - 1, s_idx + per_worker - 1)
                done_in_slice = sum(
                    1
                    for i in range(s_idx, e_idx + 1)
                    if (hls_dir / f"seg_{i:06d}.part").exists()
                )
                self.item.segments.append(
                    SegmentState(
                        seg_id=w_idx + 1,
                        start=s_idx,
                        current=s_idx + done_in_slice,
                        end=e_idx,
                        status="Complete" if done_in_slice > (e_idx - s_idx) else "Connecting...",
                    )
                )

        self.item.status = DownloadStatus.DOWNLOADING
        self.manager._notify_status(self.item, task=self)

        tracker = _SpeedTracker()
        seg_trackers = {s.seg_id: _SpeedTracker() for s in self.item.segments}
        completed_bytes_map: dict[int, int] = {}
        for i in range(total_segs):
            p = hls_dir / f"seg_{i:06d}.part"
            if p.exists():
                completed_bytes_map[i] = p.stat().st_size

        def worker(seg_state: SegmentState, worker_idx: int) -> None:
            use_curl = is_native_curl_available()
            curl_worker: NativeCurlWorker | None = NativeCurlWorker(settings) if use_curl else None
            session: requests.Session | None = None
            if curl_worker is not None:
                with self._resp_lock:
                    self._active_curl_workers.add(curl_worker)
            else:
                session = build_requests_session(
                    settings,
                    referer=self.item.referer,
                    user_agent=self.item.user_agent,
                    cookies=self.item.cookies,
                    custom_headers=self.item.custom_headers,
                )
            max_retries = max(0, int(settings.max_retries))
            retry_delay = max(0.2, float(settings.retry_delay))
            try:
                for idx in range(seg_state.start, seg_state.end + 1):
                    if self._stop_event.is_set():
                        return
                    part_path = hls_dir / f"seg_{idx:06d}.part"
                    if part_path.exists() and part_path.stat().st_size > 0:
                        with self._seg_lock:
                            seg_state.current = max(seg_state.current, idx + 1)
                            seg_state.status = "Complete" if seg_state.is_done else "Receiving data..."
                        continue

                    sd = seg_defs[idx]
                    attempt = 0
                    while not self._stop_event.is_set():
                        try:
                            with self._seg_lock:
                                seg_state.status = "Receiving data..."
                            init_data = b""
                            if sd.get("init_url"):
                                init_data = self._fetch_bytes(
                                    session,
                                    sd["init_url"],
                                    curl_worker=curl_worker,
                                    worker_idx=worker_idx + attempt,
                                )
                                if self._stop_event.is_set():
                                    return
                            raw_data = self._fetch_bytes(
                                session,
                                sd["url"],
                                curl_worker=curl_worker,
                                worker_idx=worker_idx + attempt,
                            )
                            if self._stop_event.is_set():
                                return
                            if sd.get("key_method") == "AES-128" and sd.get("key_uri"):
                                aes_key = self._get_aes_key(
                                    session,
                                    sd["key_uri"],
                                    curl_worker=curl_worker,
                                    worker_idx=worker_idx + attempt,
                                )
                                raw_data = self._decrypt_aes128(
                                    raw_data, aes_key, sd["seq"], sd.get("iv_hex", "")
                                )
                            full_seg = init_data + raw_data
                            tmp_part = hls_dir / f"seg_{idx:06d}.tmp"
                            tmp_part.write_bytes(full_seg)
                            os.replace(str(tmp_part), str(part_path))
                            sz = len(full_seg)
                            tracker.record(sz)
                            seg_trackers[seg_state.seg_id].record(sz)
                            with self._seg_lock:
                                completed_bytes_map[idx] = sz
                                seg_state.current = idx + 1
                                seg_state.status = "Complete" if seg_state.is_done else "Receiving data..."
                            break
                        except Exception as exc:
                            if self._stop_event.is_set():
                                return
                            attempt += 1
                            if attempt > max_retries:
                                msg = str(exc)
                                with self._seg_lock:
                                    seg_state.status = "Error"
                                    seg_state.error = msg
                                self._worker_errors.append(msg)
                                return
                            with self._seg_lock:
                                seg_state.status = f"Retrying ({attempt}/{max_retries})..."
                            if self._stop_event.wait(min(10.0, retry_delay * (2 ** min(attempt - 1, 3)))):
                                return
            finally:
                if curl_worker is not None:
                    with self._resp_lock:
                        self._active_curl_workers.discard(curl_worker)
                    curl_worker.close()
                if session is not None:
                    session.close()

        threads: list[threading.Thread] = []
        for w_idx, s_state in enumerate(self.item.segments):
            if not s_state.is_done:
                t = threading.Thread(target=worker, args=(s_state, w_idx), daemon=True)
                threads.append(t)
                t.start()

        last_ui = time.monotonic()
        last_persist = time.monotonic()
        while any(t.is_alive() for t in threads):
            if self._stop_event.wait(0.1):
                break
            with self._seg_lock:
                done_cnt = len(completed_bytes_map)
                done_bytes = sum(completed_bytes_map.values())
                self.item.downloaded_size = done_bytes
                if done_cnt > 0:
                    avg = done_bytes / done_cnt
                    self.item.total_size = max(done_bytes, int(avg * total_segs))
                spd = tracker.speed_bps()
                self.item.speed_bps = spd
                if self.item.total_size > 0 and spd > 0:
                    self.item.eta_seconds = max(0.0, (self.item.total_size - done_bytes) / spd)
                else:
                    self.item.eta_seconds = None
                for st in self.item.segments:
                    st.speed_bps = seg_trackers[st.seg_id].speed_bps() if not st.is_done else 0.0

            now = time.monotonic()
            if now - last_ui >= 0.2:
                self.manager._notify_updated(self.item, task=self)
                last_ui = now
            if now - last_persist >= 5.0:
                self.manager.persist_item(self.item)
                last_persist = now

        for t in threads:
            t.join()

        with self._seg_lock:
            done_bytes = sum(completed_bytes_map.values())
            self.item.downloaded_size = done_bytes

        if self._pause_requested or self._stop_event.is_set():
            with self._seg_lock:
                for st in self.item.segments:
                    if not st.is_done:
                        st.status = "Paused"
                    st.speed_bps = 0.0
            self.item.status = self._desired_stop_status
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
            self.manager._on_task_finished(self.item, task=self)
            return

        if self._worker_errors or len(completed_bytes_map) < total_segs:
            self.item.status = DownloadStatus.ERROR
            self.item.error_message = self._worker_errors[0] if self._worker_errors else "HLS segment incomplete"
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
            self.manager._on_task_finished(self.item, task=self)
            return

        # Assemble segments and optionally stream-remux directly to dest_dir with low I/O
        remux_out: Path | None = None
        raw_joined: Path | None = None
        try:
            dest_dir = Path(self.item.save_dir or settings.default_save_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_path = Path(self.item.save_path) if self.item.save_path else dest_dir / (self.item.filename or "video.mp4")
            if dest_path.exists():
                dest_path = unique_filepath(
                    dest_path.parent,
                    dest_path.name,
                    self.manager.reserved_save_paths(exclude_id=self.item.id),
                )
                self.item.save_path = str(dest_path)
                self.item.save_dir = str(dest_path.parent)
                self.item.filename = dest_path.name

            part_paths = [hls_dir / f"seg_{i:06d}.part" for i in range(total_segs)]
            total_raw_bytes = sum(p.stat().st_size for p in part_paths if p.exists())
            with self._seg_lock:
                if self.item.segments:
                    self.item.segments[0].status = "Merging segments..."
                self.item.speed_bps = 0.0
            self.manager._notify_updated(self.item, task=self)

            ffmpeg_exe = get_ffmpeg_path()
            suffix_l = dest_path.suffix.lower()
            want_remux = bool(ffmpeg_exe and suffix_l in (".mp4", ".mkv", ".mov"))
            use_faststart = bool(suffix_l in (".mp4", ".mov") and total_raw_bytes <= HEAVY_FILE_IO_THRESHOLD)
            paced = total_raw_bytes > HEAVY_FILE_IO_THRESHOLD

            try:
                can_direct_dest = os.access(str(dest_dir), os.W_OK)
            except OSError:
                can_direct_dest = False
            remux_out = (
                dest_dir / f".{self.item.id}.merging{dest_path.suffix}"
                if can_direct_dest
                else (hls_dir / f"remuxed{dest_path.suffix}")
            )

            final_source: Path | None = None
            buf = bytearray(2 * 1024 * 1024)
            mv = memoryview(buf)

            # Pass 1 (zero joined.ts): stream segments directly into ffmpeg pipe at VeryLow I/O priority
            if want_remux:
                pipe_cmd = [ffmpeg_exe, "-y", "-i", "pipe:0", "-c", "copy"]
                if use_faststart:
                    pipe_cmd.extend(["-movflags", "+faststart"])
                pipe_cmd.append(str(remux_out))
                proc = subprocess.Popen(
                    low_io_command_prefix(pipe_cmd),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **low_io_subprocess_kwargs(),
                )
                set_process_low_io_priority(proc)
                fed_bytes = 0
                start_ts = time.monotonic()
                pipe_broken = False
                try:
                    with windows_background_io_mode():
                        assert proc.stdin is not None
                        for p in part_paths:
                            if self._stop_event.is_set() or pipe_broken:
                                break
                            with p.open("rb", buffering=0) as in_fh:
                                while True:
                                    if self._stop_event.is_set():
                                        break
                                    n = in_fh.readinto(buf)
                                    if not n:
                                        break
                                    try:
                                        proc.stdin.write(mv[:n])
                                    except (BrokenPipeError, OSError):
                                        pipe_broken = True
                                        break
                                    fed_bytes += n
                                    if paced:
                                        delay = (fed_bytes / LOW_IO_COPY_RATE_BPS) - (time.monotonic() - start_ts)
                                        if delay > 0.002:
                                            if self._stop_event.wait(delay):
                                                break
                finally:
                    if proc.stdin is not None:
                        try:
                            proc.stdin.close()
                        except OSError:
                            pass

                wait_deadline = time.monotonic() + 600.0
                while proc.poll() is None:
                    if self._stop_event.is_set() or time.monotonic() > wait_deadline:
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.0)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=1.0)
                            except Exception:
                                pass
                        break
                    self._stop_event.wait(0.05)

                if not self._stop_event.is_set() and proc.returncode == 0 and remux_out.exists() and remux_out.stat().st_size > 0:
                    final_source = remux_out
                else:
                    try:
                        if remux_out.exists():
                            remux_out.unlink()
                    except OSError:
                        pass

            # Fallback: paced chunked join into joined.ts (+ optional seekable remux if ffmpeg needed seek)
            if final_source is None and not self._stop_event.is_set():
                raw_joined = hls_dir / "joined.ts"
                copied_bytes = 0
                start_ts = time.monotonic()
                with windows_background_io_mode():
                    with raw_joined.open("wb", buffering=0) as out_fh:
                        for p in part_paths:
                            if self._stop_event.is_set():
                                break
                            with p.open("rb", buffering=0) as in_fh:
                                while True:
                                    if self._stop_event.is_set():
                                        break
                                    n = in_fh.readinto(buf)
                                    if not n:
                                        break
                                    written = 0
                                    while written < n:
                                        w = out_fh.write(mv[written:n])
                                        if not w:
                                            raise OSError("Short unbuffered write during HLS join")
                                        written += w
                                    copied_bytes += n
                                    if paced:
                                        delay = (copied_bytes / LOW_IO_COPY_RATE_BPS) - (time.monotonic() - start_ts)
                                        if delay > 0.002:
                                            if self._stop_event.wait(delay):
                                                break

                if not self._stop_event.is_set():
                    final_source = raw_joined
                    if want_remux:
                        fb_cmd = [ffmpeg_exe, "-y", "-i", str(raw_joined), "-c", "copy"]
                        if use_faststart:
                            fb_cmd.extend(["-movflags", "+faststart"])
                        fb_cmd.append(str(remux_out))
                        rc = run_low_io_subprocess(
                            fb_cmd,
                            timeout=600.0,
                            stop_event=self._stop_event,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        if not self._stop_event.is_set() and rc == 0 and remux_out.exists() and remux_out.stat().st_size > 0:
                            final_source = remux_out
                        else:
                            try:
                                if remux_out.exists():
                                    remux_out.unlink()
                            except OSError:
                                pass

            if self._stop_event.is_set() or self._pause_requested:
                for p_clean in (remux_out, raw_joined):
                    if p_clean is not None:
                        try:
                            if p_clean.exists():
                                p_clean.unlink()
                        except OSError:
                            pass
                with self._seg_lock:
                    for st in self.item.segments:
                        if not st.is_done:
                            st.status = "Paused"
                        st.speed_bps = 0.0
                self.item.status = self._desired_stop_status
                self.item.speed_bps = 0.0
                self.item.eta_seconds = None
                self.manager._on_task_finished(self.item, task=self)
                return

            assert final_source is not None
            move_file_low_io(final_source, dest_path, stop_event=self._stop_event)

            final_sz = dest_path.stat().st_size
            self.item.total_size = final_sz
            self.item.downloaded_size = final_sz
            self.item.status = DownloadStatus.COMPLETE
            self.item.completed_at = time.time()
            self.item.speed_bps = 0.0
            self.item.eta_seconds = 0.0
            self.item.error_message = ""
            shutil.rmtree(hls_dir, ignore_errors=True)
        except InterruptedError:
            for p_clean in (remux_out, raw_joined):
                if p_clean is not None:
                    try:
                        if p_clean.exists():
                            p_clean.unlink()
                    except OSError:
                        pass
            self.item.status = self._desired_stop_status
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
        except Exception as exc:
            if remux_out is not None:
                try:
                    if remux_out.exists():
                        remux_out.unlink()
                except OSError:
                    pass
            self.item.status = DownloadStatus.ERROR
            self.item.error_message = str(exc)
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None

        self.manager._on_task_finished(self.item, task=self)


class _YtdlpPauseAbort(Exception):
    """Internal signal raised from yt-dlp progress hook on pause/stop."""


def _is_direct_http_fmt(fmt_info: dict[str, Any]) -> bool:
    """Return True if a yt-dlp format points directly to a plain HTTP(S) media stream."""
    url = str(fmt_info.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return False
    proto = str(fmt_info.get("protocol") or "").lower()
    if proto and proto not in ("http", "https"):
        return False
    if is_hls_url(url) or is_dash_url(url):
        return False
    return True


def _load_fast_state(path: Path) -> dict[str, Any]:
    """Load persisted multi-segment checkpoint metadata for a yt-dlp task."""
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_fast_state(path: Path, state: dict[str, Any]) -> None:
    """Atomically write multi-segment checkpoint metadata to disk."""
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        pass


def _cleanup_merging_files(dest_dir: Path, item_id: str) -> None:
    """Remove any leftover partial direct-mux temp files in destination directory."""
    try:
        if not dest_dir.exists():
            return
        prefix = f".{item_id}.merging."
        for child in dest_dir.iterdir():
            if child.is_file() and child.name.startswith(prefix):
                try:
                    child.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _download_url_multisegment(
    url: str,
    dest_path: Path,
    *,
    headers: dict[str, str] | None,
    cookies: str,
    max_connections: int,
    seg_id_offset: int,
    segments_ref: list[SegmentState],
    seg_lock: threading.RLock,
    total_tracker: Any,
    seg_trackers: dict[int, Any],
    stop_event: threading.Event,
    active_workers: set[NativeCurlWorker],
    active_resps: set[requests.Response],
    resp_lock: threading.Lock,
    settings: AppSettings,
    global_limiter: TokenBucketLimiter,
    item_limiter: TokenBucketLimiter,
    item_speed_limit_enabled: bool = False,
    expected_size: int = -1,
    saved_stream_state: dict[str, Any] | None = None,
    on_state_update: Callable[[dict[str, Any]], None] | None = None,
) -> int:
    """Download a direct HTTP(S) media URL into dest_path using multi-segment libcurl workers."""
    from .engine import (
        _SpeedTracker,
        build_requests_session,
        force_close_response,
        probe_url,
    )

    hdrs = dict(headers or {})
    ua = str(hdrs.pop("User-Agent", hdrs.pop("user-agent", "")) or settings.user_agent)
    ref = str(hdrs.pop("Referer", hdrs.pop("referer", "")) or "")
    ck = cookies or str(hdrs.pop("Cookie", hdrs.pop("cookie", "")) or "")

    probe = probe_url(
        url,
        settings,
        referer=ref,
        user_agent=ua,
        cookies=ck,
        custom_headers=hdrs,
    )
    if stop_event.is_set():
        raise _YtdlpPauseAbort()
    if probe.error:
        raise RuntimeError(probe.error)

    eff_url = probe.final_url or url
    total_size = probe.total_size if probe.total_size >= 0 else int(expected_size or -1)
    resume_capable = bool(probe.resume_capable and total_size > 0)

    saved_complete = bool(saved_stream_state and saved_stream_state.get("complete"))
    saved_size = int(saved_stream_state.get("total_size", -1)) if saved_stream_state else -1
    saved_segs_raw = saved_stream_state.get("segments") if saved_stream_state else None

    if (
        saved_complete
        and total_size > 0
        and saved_size == total_size
        and dest_path.exists()
        and dest_path.stat().st_size == total_size
        and isinstance(saved_segs_raw, list)
        and len(saved_segs_raw) > 0
    ):
        done_segs = [SegmentState.from_dict(s) for s in saved_segs_raw]
        with seg_lock:
            for s in done_segs:
                s.status = "Complete"
                s.speed_bps = 0.0
                segments_ref.append(s)
                seg_trackers[s.seg_id] = _SpeedTracker()
        return total_size

    host = (urlsplit(eff_url).hostname or "").lower()
    cap = min(max(1, int(max_connections)), 8 if "googlevideo.com" in host else 16)
    min_seg_bytes = 65536
    if resume_capable and total_size > 0:
        n_segs = max(1, min(cap, total_size // min_seg_bytes))
    else:
        n_segs = 1

    can_resume_partial = bool(
        resume_capable
        and total_size > 0
        and dest_path.exists()
        and saved_size == total_size
        and isinstance(saved_segs_raw, list)
        and len(saved_segs_raw) > 0
    )

    my_segs: list[SegmentState] = []
    if can_resume_partial:
        assert isinstance(saved_segs_raw, list)
        for raw_s in saved_segs_raw:
            s_obj = SegmentState.from_dict(raw_s)
            s_obj.status = "Complete" if s_obj.is_done else "Queued..."
            s_obj.error = ""
            s_obj.speed_bps = 0.0
            my_segs.append(s_obj)
        next_seg_id = [max((s.seg_id for s in my_segs), default=seg_id_offset) + 1]
    elif resume_capable and total_size > 0:
        part = total_size // n_segs
        offset = 0
        for idx in range(n_segs):
            end = (total_size - 1) if idx == (n_segs - 1) else (offset + part - 1)
            my_segs.append(
                SegmentState(
                    seg_id=seg_id_offset + idx,
                    start=offset,
                    current=offset,
                    end=end,
                    status="Connecting...",
                )
            )
            offset = end + 1
        next_seg_id = [seg_id_offset + len(my_segs)]
    else:
        my_segs.append(
            SegmentState(
                seg_id=seg_id_offset,
                start=0,
                current=0,
                end=(total_size - 1) if total_size > 0 else -1,
                status="Connecting...",
            )
        )
        next_seg_id = [seg_id_offset + len(my_segs)]

    with seg_lock:
        for s in my_segs:
            segments_ref.append(s)
            seg_trackers[s.seg_id] = _SpeedTracker()

    ips = resolve_all_ips(host) if (settings.proxy_mode != "manual" and host) else []
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    file_lock = threading.Lock()
    fh = open_sparse_random_file(dest_path, "r+b" if can_resume_partial else "w+b")

    fallback_claimed = False
    fallback_single = False
    worker_errors: list[str] = []
    last_state_save = [time.monotonic()]

    def emit_state(complete: bool = False) -> None:
        if on_state_update is None:
            return
        with seg_lock:
            snap = {
                "filename": dest_path.name,
                "total_size": total_size,
                "resume_capable": resume_capable,
                "complete": bool(complete),
                "segments": [s.to_dict() for s in my_segs],
            }
        on_state_update(snap)

    emit_state(False)

    def consume_lim(n: int) -> bool:
        if not global_limiter.consume(n, stop_event):
            return False
        if item_speed_limit_enabled and not item_limiter.consume(n, stop_event):
            return False
        return True

    def write_buf(seg: SegmentState, buf: bytearray) -> tuple[int, bool]:
        if not buf:
            with seg_lock:
                return 0, seg.is_done
        with seg_lock:
            if seg.end >= 0:
                room = max(0, seg.end - seg.current + 1)
                if room <= 0:
                    seg.status = "Complete"
                    buf.clear()
                    return 0, True
                payload = bytes(memoryview(buf)[:room])
            else:
                payload = bytes(buf)
            off = seg.current
            seg.current += len(payload)
            seg.status = "Complete" if seg.is_done else "Receiving data..."
            finished = seg.is_done
            buf.clear()
        with file_lock:
            write_all_at(fh, off, payload)
        return len(payload), finished

    flush_cap = 65536 if (global_limiter.enabled or item_speed_limit_enabled) else 4 * 1024 * 1024

    def append_chunk(seg_obj: SegmentState, chunk_bytes: bytes, buf_obj: bytearray, last_flush_ref: list[float]) -> bool:
        total_tracker.record(len(chunk_bytes))
        tr = seg_trackers.get(seg_obj.seg_id)
        if tr:
            tr.record(len(chunk_bytes))
        buf_obj.extend(chunk_bytes)
        now = time.monotonic()
        initial_kick = seg_obj.downloaded == 0 and len(buf_obj) >= 65536
        near_end = seg_obj.end >= 0 and (seg_obj.current + len(buf_obj)) > seg_obj.end
        if initial_kick or near_end or len(buf_obj) >= flush_cap or (now - last_flush_ref[0]) >= 1.5:
            _, done = write_buf(seg_obj, buf_obj)
            last_flush_ref[0] = now
            if now - last_state_save[0] >= 2.0:
                last_state_save[0] = now
                emit_state(False)
            if done or (fallback_single and seg_obj.seg_id != my_segs[0].seg_id):
                return False
        return True

    def steal_seg() -> SegmentState | None:
        if not settings.dynamic_segmentation or not resume_capable or fallback_single or stop_event.is_set():
            return None
        with seg_lock:
            best: SegmentState | None = None
            best_rem = 0
            best_eta = -1.0
            for cand in my_segs:
                if cand.end < 0 or cand.is_done:
                    continue
                rem = cand.end - cand.current + 1
                if rem < 262144:
                    continue
                tr = seg_trackers.get(cand.seg_id)
                spd = tr.speed_bps() if tr else 0.0
                eta = rem / max(spd, 16384.0)
                if (eta, rem) > (best_eta, best_rem):
                    best_eta = eta
                    best_rem = rem
                    best = cand
            if best is None:
                return None
            mid = best.current + (best_rem // 2) - 1
            if mid < best.current or mid + 1 > best.end:
                return None
            new_s = SegmentState(
                seg_id=next_seg_id[0],
                start=mid + 1,
                current=mid + 1,
                end=best.end,
                status="Connecting...",
            )
            next_seg_id[0] += 1
            best.end = mid
            my_segs.append(new_s)
            segments_ref.append(new_s)
            seg_trackers[new_s.seg_id] = _SpeedTracker()
            return new_s

    def run_worker(initial_seg: SegmentState, worker_idx: int) -> None:
        nonlocal fallback_claimed, fallback_single
        use_curl = is_native_curl_available()
        cw = NativeCurlWorker(settings) if use_curl else None
        sess = None if cw else build_requests_session(
            settings, referer=ref, user_agent=ua, cookies=ck, custom_headers=hdrs
        )
        if cw is not None:
            with resp_lock:
                active_workers.add(cw)

        seg: SegmentState | None = initial_seg
        max_retries = max(0, int(settings.max_retries))
        retry_delay = max(0.2, float(settings.retry_delay))

        try:
            while seg is not None and not stop_event.is_set():
                if fallback_single and seg.seg_id != my_segs[0].seg_id:
                    return
                if seg.is_done:
                    seg = steal_seg()
                    continue

                attempt = 0
                while not stop_event.is_set():
                    with seg_lock:
                        start_pos = seg.current
                        end_pos = seg.end
                        use_range = resume_capable and end_pos >= start_pos
                        seg.status = "Connecting..."
                    r_start = start_pos if (use_range or start_pos > 0) else None
                    r_end = end_pos if use_range else None
                    resolved_ip = ips[(worker_idx + attempt) % len(ips)] if ips else ""
                    buf = bytearray()
                    last_flush = [time.monotonic()]
                    lost_fb = False

                    if cw is not None:
                        def _on_hdr(sc: int, _r: str, resp_h: dict[str, str]) -> bool:
                            nonlocal seg, fallback_claimed, fallback_single, lost_fb
                            if use_range and sc == 200:
                                with seg_lock:
                                    if fallback_claimed:
                                        lost_fb = True
                                        return False
                                    fallback_claimed = True
                                    fallback_single = True
                                    cl_str = resp_h.get("content-length")
                                    cl = int(cl_str) if (cl_str and cl_str.isdigit()) else -1
                                    first = my_segs[0]
                                    first.start = 0
                                    first.current = 0
                                    first.end = cl - 1 if cl > 0 else -1
                                    first.status = "Receiving data..."
                                    for other in my_segs[1:]:
                                        other.end = other.start - 1
                                        other.status = "Complete"
                                    seg = first
                                with file_lock:
                                    fh.seek(0)
                                    fh.truncate(0)
                            else:
                                with seg_lock:
                                    assert seg is not None
                                    seg.status = "Receiving data..."
                            return True

                        def _on_chk(chunk: bytes) -> bool:
                            assert seg is not None
                            if stop_event.is_set() or not consume_lim(len(chunk)):
                                return False
                            return append_chunk(seg, chunk, buf, last_flush)

                        try:
                            cw.stream_request(
                                eff_url,
                                range_start=r_start,
                                range_end=r_end,
                                referer=ref,
                                user_agent=ua,
                                cookies=ck,
                                custom_headers=hdrs,
                                resolved_ip=resolved_ip,
                                accept_encoding="identity",
                                stop_event=stop_event,
                                on_headers=_on_hdr,
                                on_chunk=_on_chk,
                            )
                            if buf:
                                write_buf(seg, buf)
                            if stop_event.is_set() or lost_fb:
                                return
                            with seg_lock:
                                if seg.end < 0:
                                    seg.status = "Complete"
                                    return
                                if seg.is_done:
                                    seg.status = "Complete"
                                    break
                            raise NativeNetworkError("Stream ended before segment end", 18)
                        except NativeTransferAborted:
                            if buf:
                                write_buf(seg, buf)
                            return
                        except (NativeHttpError, NativeNetworkError) as exc:
                            if buf:
                                write_buf(seg, buf)
                            if stop_event.is_set():
                                return
                            retryable = isinstance(exc, NativeNetworkError) or exc.status_code in (429, 500, 502, 503, 504)
                            attempt += 1
                            if not retryable or attempt > max_retries:
                                worker_errors.append(str(exc))
                                return
                            if stop_event.wait(min(10.0, retry_delay * (2 ** min(attempt - 1, 3)))):
                                return
                    else:
                        assert sess is not None
                        req_h = dict(hdrs)
                        if r_start is not None:
                            req_h["Range"] = f"bytes={r_start}-{r_end}" if r_end is not None else f"bytes={r_start}-"
                        resp_obj = None
                        try:
                            resp_obj = sess.get(
                                eff_url,
                                headers=req_h,
                                stream=True,
                                allow_redirects=True,
                                timeout=(settings.connect_timeout, settings.read_timeout),
                            )
                            with resp_lock:
                                active_resps.add(resp_obj)
                            if resp_obj.status_code >= 400:
                                raise requests.HTTPError(f"HTTP {resp_obj.status_code}", response=resp_obj)
                            if use_range and resp_obj.status_code == 200:
                                with seg_lock:
                                    if fallback_claimed:
                                        return
                                    fallback_claimed = True
                                    fallback_single = True
                                    cl_h = resp_obj.headers.get("Content-Length")
                                    cl = int(cl_h) if (cl_h and cl_h.isdigit()) else -1
                                    first = my_segs[0]
                                    first.start = 0
                                    first.current = 0
                                    first.end = cl - 1 if cl > 0 else -1
                                    for other in my_segs[1:]:
                                        other.end = other.start - 1
                                        other.status = "Complete"
                                    seg = first
                                with file_lock:
                                    fh.seek(0)
                                    fh.truncate(0)
                            with seg_lock:
                                seg.status = "Receiving data..."
                            for chunk in resp_obj.iter_content(chunk_size=262144):
                                if stop_event.is_set() or not chunk:
                                    if stop_event.is_set():
                                        return
                                    continue
                                if not consume_lim(len(chunk)):
                                    return
                                if not append_chunk(seg, chunk, buf, last_flush):
                                    break
                            if buf:
                                write_buf(seg, buf)
                            with seg_lock:
                                if seg.end < 0:
                                    seg.status = "Complete"
                                    return
                                if seg.is_done:
                                    seg.status = "Complete"
                                    break
                            raise requests.ConnectionError("Stream ended early")
                        except Exception as exc:
                            if buf:
                                write_buf(seg, buf)
                            if stop_event.is_set():
                                return
                            attempt += 1
                            if attempt > max_retries:
                                worker_errors.append(str(exc))
                                return
                            if stop_event.wait(min(10.0, retry_delay * (2 ** min(attempt - 1, 3)))):
                                return
                        finally:
                            if resp_obj is not None:
                                with resp_lock:
                                    active_resps.discard(resp_obj)
                                force_close_response(resp_obj)

                seg = steal_seg()
        finally:
            if cw is not None:
                with resp_lock:
                    active_workers.discard(cw)
                cw.close()
            if sess is not None:
                sess.close()

    try:
        threads: list[threading.Thread] = []
        active_segs = [s for s in my_segs if not s.is_done]
        for idx, s in enumerate(active_segs):
            t = threading.Thread(target=run_worker, args=(s, idx), daemon=True)
            threads.append(t)
            t.start()
        for t in threads:
            t.join()
    finally:
        with file_lock:
            is_complete = bool(
                not stop_event.is_set()
                and not worker_errors
                and my_segs
                and all(s.is_done for s in my_segs)
            )
            wrote_all = total_size <= 0 or sum(s.downloaded for s in my_segs) >= total_size
            if is_complete and wrote_all:
                clear_sparse_attribute(fh)
            fh.flush()
            fh.close()
        emit_state(is_complete)

    if stop_event.is_set():
        raise _YtdlpPauseAbort()
    if worker_errors:
        raise RuntimeError(worker_errors[0])
    return dest_path.stat().st_size if dest_path.exists() else 0


class YtDlpDownloadTask:
    """Video-site & DASH downloader accelerated with multi-segment libcurl + yt-dlp fallback."""

    def __init__(
        self,
        item: DownloadItem,
        manager: DownloadManager,
        global_limiter: TokenBucketLimiter,
        site_login: Any = None,
        prev_task: Any = None,
    ) -> None:
        self.item = item
        self.manager = manager
        self.global_limiter = global_limiter
        self.site_login = site_login
        self._prev_task = prev_task
        self.item_limiter = TokenBucketLimiter(item.speed_limit_kbps, item.speed_limit_enabled)

        self._stop_event = threading.Event()
        self._pause_requested = False
        self._desired_stop_status = DownloadStatus.PAUSED
        self._seg_lock = threading.RLock()
        self._resp_lock = threading.Lock()
        self._active_curl_workers: set[NativeCurlWorker] = set()
        self._active_responses: set[requests.Response] = set()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._pause_requested = False
        self._thread = threading.Thread(
            target=self._run,
            name=f"IDMYtDlpTask-{self.item.id}",
            daemon=True,
        )
        self._thread.start()

    def pause(self, status: DownloadStatus = DownloadStatus.PAUSED) -> None:
        from .engine import force_close_response

        self._pause_requested = True
        self._desired_stop_status = status
        self._stop_event.set()
        with self._resp_lock:
            curl_workers = list(self._active_curl_workers)
            resps = list(self._active_responses)
        for cw in curl_workers:
            try:
                cw.abort()
            except Exception:
                pass
        for r in resps:
            force_close_response(r)

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)

    def update_speed_limit(self, enabled: bool, kbps: int) -> None:
        self.item.speed_limit_enabled = bool(enabled)
        self.item.speed_limit_kbps = int(kbps)
        self.item_limiter.set_limit(kbps, enabled)

    def _run(self) -> None:
        import yt_dlp

        if self._prev_task is not None:
            self._prev_task.wait(timeout=5.0)
            self._prev_task = None
            if self._stop_event.is_set() or not self.manager.is_current_task(self.item.id, self):
                return

        self.item.last_try_at = time.time()
        self.item.error_message = ""
        self.item.status = DownloadStatus.CONNECTING
        self.item.resume_capable = True
        self.manager._notify_status(self.item, task=self)

        settings = self.manager.settings
        work_dir = Path(settings.temp_dir) / f"{self.item.id}_ytdlp"
        work_dir.mkdir(parents=True, exist_ok=True)
        cookie_file = ""
        final_files: list[Path] = []
        last_ui = 0.0

        def on_progress(d: dict[str, Any]) -> None:
            nonlocal last_ui
            if self._stop_event.is_set():
                raise _YtdlpPauseAbort()
            st = d.get("status")
            if st == "downloading":
                dl = int(d.get("downloaded_bytes") or 0)
                total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or -1)
                spd = float(d.get("speed") or 0.0)
                eta = d.get("eta")
                with self._seg_lock:
                    self.item.status = DownloadStatus.DOWNLOADING
                    self.item.downloaded_size = dl
                    if total > 0:
                        self.item.total_size = total
                    self.item.speed_bps = spd
                    self.item.eta_seconds = float(eta) if eta is not None else None
                    self.item.segments = [
                        SegmentState(
                            seg_id=1,
                            start=0,
                            current=dl,
                            end=(total - 1) if total > 0 else -1,
                            status="Receiving data...",
                            speed_bps=spd,
                        )
                    ]
                now = time.monotonic()
                if now - last_ui >= 0.2:
                    self.manager._notify_updated(self.item, task=self)
                    last_ui = now
            elif st == "finished":
                fn = d.get("filename")
                if fn:
                    final_files.append(Path(fn))

        def on_pp(d: dict[str, Any]) -> None:
            st = d.get("status")
            if st == "started":
                with self._seg_lock:
                    if self.item.segments:
                        self.item.segments[0].status = "Merging video & audio (FFmpeg)..."
                    self.item.speed_bps = 0.0
                self.manager._notify_updated(self.item, task=self)
            elif st == "finished":
                fp = (d.get("info_dict") or {}).get("filepath")
                if fp:
                    final_files.append(Path(fp))

        try:
            fmt_sel = self.item.media_format.strip() or "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b/best"
            postprocessors: list[dict[str, Any]] = []
            out_ext = "mp4"
            if fmt_sel == "bestaudio_mp3":
                fmt_sel = "bestaudio/best"
                out_ext = "mp3"
                postprocessors.append(
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                )
            elif fmt_sel == "bestaudio_m4a":
                fmt_sel = "ba[ext=m4a]/bestaudio/best"
                out_ext = "m4a"
                postprocessors.append(
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "m4a",
                    }
                )

            raw_target = self.item.final_url or self.item.url
            target_url = canonicalize_video_url(raw_target)
            if self.item.cookies.strip():
                cookie_file = cookies_header_to_netscape_file(self.item.cookies, target_url)

            limit_kbps = 0
            if self.item.speed_limit_enabled and self.item.speed_limit_kbps > 0:
                limit_kbps = self.item.speed_limit_kbps
            elif self.global_limiter.enabled and self.global_limiter.kbps > 0:
                limit_kbps = self.global_limiter.kbps

            def check_abort(_info: dict[str, Any], *, incomplete: bool = False) -> str | None:
                if self._stop_event.is_set():
                    raise _YtdlpPauseAbort()
                return None

            def run_ydl(use_cookie: bool) -> None:
                ydl_opts = _build_ydl_base_opts(
                    settings,
                    referer=self.item.referer,
                    user_agent=self.item.user_agent,
                    cookie_file=cookie_file if use_cookie else "",
                )
                ydl_opts.update(
                    {
                        "format": fmt_sel,
                        "outtmpl": str(work_dir / "media.%(ext)s"),
                        "continuedl": True,
                        "concurrent_fragment_downloads": max(1, min(16, int(self.item.max_connections))),
                        "retries": max(1, int(settings.max_retries)),
                        "match_filter": check_abort,
                        "progress_hooks": [on_progress],
                        "postprocessor_hooks": [on_pp],
                    }
                )
                if ydl_opts.get("ffmpeg_location") and not postprocessors:
                    ydl_opts["merge_output_format"] = "mp4"
                if postprocessors:
                    ydl_opts["postprocessors"] = postprocessors
                if limit_kbps > 0:
                    ydl_opts["ratelimit"] = limit_kbps * 1024

                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(target_url, download=True)
                    if isinstance(info, dict):
                        req_dl = info.get("requested_downloads") or []
                        for rd in req_dl:
                            fp = rd.get("filepath")
                            if fp:
                                final_files.append(Path(fp))
                        prep = ydl.prepare_filename(info)
                        if prep:
                            final_files.append(Path(prep))

            def try_fast_direct() -> Path | None:
                from .engine import _SpeedTracker

                if postprocessors or self._stop_event.is_set():
                    return None

                def extract_meta(use_cookie: bool) -> dict[str, Any]:
                    opts = _build_ydl_base_opts(
                        settings,
                        referer=self.item.referer,
                        user_agent=self.item.user_agent,
                        cookie_file=cookie_file if use_cookie else "",
                    )
                    opts["format"] = fmt_sel
                    opts["skip_download"] = True
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        meta = ydl.extract_info(target_url, download=False)
                        if not isinstance(meta, dict):
                            raise ValueError("No metadata extracted")
                        return meta

                try:
                    info = extract_meta(use_cookie=bool(cookie_file))
                except Exception:
                    if not cookie_file or self._stop_event.is_set():
                        raise
                    info = extract_meta(use_cookie=False)

                if self._stop_event.is_set():
                    raise _YtdlpPauseAbort()

                if "entries" in info and info.get("entries"):
                    exp_id = extract_video_id_from_url(target_url)
                    entries = [e for e in info["entries"] if isinstance(e, dict)]
                    if entries:
                        matched = next((e for e in entries if exp_id and str(e.get("id") or "") == exp_id), None)
                        info = matched or entries[0]

                base_hdrs = dict(info.get("http_headers") or {})
                req_fmts = info.get("requested_formats") or []
                ffmpeg_exe = get_ffmpeg_path()

                streams: list[tuple[str, str, Path, dict[str, str], str, int]] = []
                is_dual = False
                if len(req_fmts) == 2 and all(_is_direct_http_fmt(f) for f in req_fmts) and ffmpeg_exe:
                    is_dual = True
                    for idx, rf in enumerate(req_fmts):
                        hdrs = {**base_hdrs, **(rf.get("http_headers") or {})}
                        r_ext = str(rf.get("ext") or "mp4")
                        s_key = "video" if idx == 0 else "audio"
                        part_file = work_dir / f"fast_{s_key}.{r_ext}"
                        exp_sz = int(rf.get("filesize") or rf.get("filesize_approx") or -1)
                        streams.append((s_key, str(rf["url"]), part_file, hdrs, r_ext, exp_sz))
                elif not req_fmts and _is_direct_http_fmt(info):
                    hdrs = dict(info.get("http_headers") or {})
                    p_ext = str(info.get("ext") or "mp4")
                    out_file = work_dir / f"fast_single.{p_ext}"
                    exp_sz = int(info.get("filesize") or info.get("filesize_approx") or -1)
                    streams.append(("single", str(info["url"]), out_file, hdrs, p_ext, exp_sz))
                else:
                    return None

                if self._stop_event.is_set():
                    raise _YtdlpPauseAbort()

                state_path = work_dir / "fast_state.json"
                saved_state = _load_fast_state(state_path)
                saved_streams = saved_state.get("streams") if isinstance(saved_state.get("streams"), dict) else {}
                state_lock = threading.Lock()
                live_state: dict[str, Any] = {
                    "mode": "dual" if is_dual else "single",
                    "streams": dict(saved_streams),
                }

                def update_stream_state(s_key: str, st_dict: dict[str, Any]) -> None:
                    with state_lock:
                        live_state["streams"][s_key] = st_dict
                        _save_fast_state(state_path, live_state)

                total_tracker = _SpeedTracker()
                seg_trackers: dict[int, _SpeedTracker] = {}
                with self._seg_lock:
                    self.item.segments = []
                    self.item.status = DownloadStatus.DOWNLOADING
                self.manager._notify_status(self.item, task=self)

                stream_errors: list[Exception] = []

                def run_stream_task(
                    s_key: str,
                    st_url: str,
                    st_path: Path,
                    st_hdrs: dict[str, str],
                    offset_id: int,
                    exp_sz: int,
                ) -> None:
                    try:
                        _download_url_multisegment(
                            st_url,
                            st_path,
                            headers=st_hdrs,
                            cookies=self.item.cookies,
                            max_connections=int(self.item.max_connections),
                            seg_id_offset=offset_id,
                            segments_ref=self.item.segments,
                            seg_lock=self._seg_lock,
                            total_tracker=total_tracker,
                            seg_trackers=seg_trackers,
                            stop_event=self._stop_event,
                            active_workers=self._active_curl_workers,
                            active_resps=self._active_responses,
                            resp_lock=self._resp_lock,
                            settings=settings,
                            global_limiter=self.global_limiter,
                            item_limiter=self.item_limiter,
                            item_speed_limit_enabled=bool(self.item.speed_limit_enabled),
                            expected_size=exp_sz,
                            saved_stream_state=saved_streams.get(s_key) if isinstance(saved_streams.get(s_key), dict) else None,
                            on_state_update=lambda st_d, k=s_key: update_stream_state(k, st_d),
                        )
                    except Exception as exc:
                        stream_errors.append(exc)

                workers: list[threading.Thread] = []
                for idx, (s_key, st_u, st_p, st_h, _ext, st_sz) in enumerate(streams):
                    t = threading.Thread(
                        target=run_stream_task,
                        args=(s_key, st_u, st_p, st_h, 1 + idx * 100, st_sz),
                        daemon=True,
                    )
                    workers.append(t)
                    t.start()

                last_tick = time.monotonic()
                while any(t.is_alive() for t in workers):
                    if self._stop_event.wait(0.1):
                        break
                    with self._seg_lock:
                        dl = sum(s.downloaded for s in self.item.segments)
                        tot = sum(s.total for s in self.item.segments if s.end >= 0)
                        spd = total_tracker.speed_bps()
                        if dl > 0 or not self.item.segments:
                            self.item.downloaded_size = dl
                        if tot > 0:
                            self.item.total_size = tot
                        self.item.speed_bps = spd
                        self.item.eta_seconds = max(0.0, (tot - dl) / spd) if (tot > 0 and spd > 0) else None
                        for s in self.item.segments:
                            tr = seg_trackers.get(s.seg_id)
                            s.speed_bps = tr.speed_bps() if (tr and not s.is_done and s.status == "Receiving data...") else 0.0
                    now = time.monotonic()
                    if now - last_tick >= 0.2:
                        self.manager._notify_updated(self.item, task=self)
                        last_tick = now

                for t in workers:
                    t.join()

                with self._seg_lock:
                    if self.item.segments:
                        self.item.downloaded_size = sum(s.downloaded for s in self.item.segments)
                        tot = sum(s.total for s in self.item.segments if s.end >= 0)
                        if tot > 0:
                            self.item.total_size = tot

                if self._stop_event.is_set():
                    raise _YtdlpPauseAbort()
                if stream_errors:
                    raise stream_errors[0]

                if not is_dual:
                    out_p = streams[0][2]
                    return out_p if (out_p.exists() and out_p.stat().st_size > 0) else None

                v_path, a_path = streams[0][2], streams[1][2]
                v_ext, a_ext = streams[0][4].lower(), streams[1][4].lower()
                with self._seg_lock:
                    if self.item.segments:
                        self.item.segments[0].status = "Merging video & audio (FFmpeg)..."
                    self.item.speed_bps = 0.0
                self.manager._notify_updated(self.item, task=self)

                dest_dir_mux = Path(self.item.save_dir or settings.default_save_dir)
                dest_dir_mux.mkdir(parents=True, exist_ok=True)
                v_sz = v_path.stat().st_size if v_path.exists() else 0
                a_sz = a_path.stat().st_size if a_path.exists() else 0
                use_faststart = (v_sz + a_sz) <= HEAVY_FILE_IO_THRESHOLD
                try:
                    can_direct_dest = os.access(str(dest_dir_mux), os.W_OK)
                except OSError:
                    can_direct_dest = False
                out_parent = dest_dir_mux if can_direct_dest else work_dir

                mux_exts = ("mp4", "mkv") if (v_ext in ("mp4", "mov", "m4v") and a_ext in ("m4a", "mp4", "aac")) else ("mkv", "mp4")
                for m_ext in mux_exts:
                    if self._stop_event.is_set():
                        raise _YtdlpPauseAbort()
                    merged = (
                        out_parent / f".{self.item.id}.merging.{m_ext}"
                        if out_parent == dest_dir_mux
                        else (work_dir / f"media.{m_ext}")
                    )
                    cmd = [ffmpeg_exe, "-y", "-i", str(v_path), "-i", str(a_path), "-c", "copy"]
                    if m_ext == "mp4" and use_faststart:
                        cmd.extend(["-movflags", "+faststart"])
                    cmd.append(str(merged))
                    rc = run_low_io_subprocess(
                        cmd,
                        stop_event=self._stop_event,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if self._stop_event.is_set():
                        try:
                            if merged.exists():
                                merged.unlink()
                        except OSError:
                            pass
                        raise _YtdlpPauseAbort()
                    if rc == 0 and merged.exists() and merged.stat().st_size > 0:
                        return merged
                    try:
                        if merged.exists():
                            merged.unlink()
                    except OSError:
                        pass
                return None

            fast_out: Path | None = None
            state_path = work_dir / "fast_state.json"
            try:
                fast_out = try_fast_direct()
            except _YtdlpPauseAbort:
                raise
            except Exception:
                with self._seg_lock:
                    has_saved_fast = state_path.exists() and any(s.downloaded > 0 for s in self.item.segments)
                if has_saved_fast:
                    raise
                fast_out = None
                for p in list(work_dir.iterdir()):
                    if p.is_file() and (
                        p.name.startswith("fast_video.")
                        or p.name.startswith("fast_audio.")
                        or p.name.startswith("fast_single.")
                        or p.name == "fast_state.json"
                        or p.name == "fast_state.json.tmp"
                    ):
                        try:
                            p.unlink()
                        except OSError:
                            pass
                with self._seg_lock:
                    self.item.segments = []

            if fast_out is not None and fast_out.exists() and fast_out.stat().st_size > 0:
                final_files.append(fast_out)
            else:
                try:
                    run_ydl(use_cookie=bool(cookie_file))
                except _YtdlpPauseAbort:
                    raise
                except Exception:
                    if not cookie_file or self._stop_event.is_set():
                        raise
                    final_files.clear()
                    run_ydl(use_cookie=False)

            # Pick actual downloaded/muxed file
            candidates = [p for p in reversed(final_files) if p.exists() and p.stat().st_size > 0]
            if not candidates:
                candidates = sorted(
                    [p for p in work_dir.iterdir() if p.is_file() and not p.name.endswith(".part")],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
            if not candidates:
                raise RuntimeError("No output file produced by yt-dlp")

            src_file = candidates[0]
            actual_ext = src_file.suffix or f".{out_ext}"
            dest_dir = Path(self.item.save_dir or settings.default_save_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            base_stem = Path(self.item.filename or "video").stem or "video"
            desired_dest = unique_filepath(
                dest_dir,
                f"{base_stem}{actual_ext}",
                self.manager.reserved_save_paths(exclude_id=self.item.id),
            )
            move_file_low_io(src_file, desired_dest, stop_event=self._stop_event)

            final_sz = desired_dest.stat().st_size
            self.item.save_path = str(desired_dest)
            self.item.save_dir = str(desired_dest.parent)
            self.item.filename = desired_dest.name
            self.item.total_size = final_sz
            self.item.downloaded_size = final_sz
            if len(self.item.segments) > 1:
                for s in self.item.segments:
                    s.status = "Complete"
                    s.speed_bps = 0.0
            else:
                self.item.segments = [
                    SegmentState(seg_id=1, start=0, current=final_sz, end=final_sz - 1, status="Complete")
                ]
            self.item.status = DownloadStatus.COMPLETE
            self.item.completed_at = time.time()
            self.item.speed_bps = 0.0
            self.item.eta_seconds = 0.0
            self.item.error_message = ""
            shutil.rmtree(work_dir, ignore_errors=True)
        except (_YtdlpPauseAbort, InterruptedError):
            _cleanup_merging_files(Path(self.item.save_dir or settings.default_save_dir), self.item.id)
            with self._seg_lock:
                for s in self.item.segments:
                    if not s.is_done:
                        s.status = "Paused"
                    s.speed_bps = 0.0
                if self.item.segments:
                    dl = sum(s.downloaded for s in self.item.segments)
                    if dl > 0:
                        self.item.downloaded_size = dl
            if not self.manager.is_current_task(self.item.id, self):
                return
            self.item.status = self._desired_stop_status
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
        except Exception as exc:
            _cleanup_merging_files(Path(self.item.save_dir or settings.default_save_dir), self.item.id)
            if not self.manager.is_current_task(self.item.id, self):
                return
            if self._pause_requested or self._stop_event.is_set():
                self.item.status = self._desired_stop_status
            else:
                self.item.status = DownloadStatus.ERROR
                self.item.error_message = str(exc)
            self.item.speed_bps = 0.0
            self.item.eta_seconds = None
        finally:
            if cookie_file and os.path.exists(cookie_file):
                try:
                    os.remove(cookie_file)
                except OSError:
                    pass

        self.manager._on_task_finished(self.item, task=self)

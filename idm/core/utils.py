"""Utility helpers for formatting, filenames, URLs, hashing, and OS actions."""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import unquote, urlsplit

_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_RFC5987_RE = re.compile(
    r"""filename\*\s*=\s*([^';\s]+)?'[^']*'([^;\r\n]+)""",
    re.IGNORECASE,
)
_FILENAME_QUOTED_RE = re.compile(
    r"""filename\s*=\s*"([^"\r\n]+)" """,
    re.IGNORECASE | re.VERBOSE,
)
_FILENAME_UNQUOTED_RE = re.compile(
    r"""filename\s*=\s*([^;\r\n]+)""",
    re.IGNORECASE,
)

# Supplement common mimetypes on Windows where registry overrides can vary
_MIME_FALLBACKS = {
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/vnd.rar": ".rar",
    "application/x-7z-compressed": ".7z",
    "application/gzip": ".gz",
    "application/x-tar": ".tar",
    "application/pdf": ".pdf",
    "application/octet-stream": ".bin",
    "application/x-msdownload": ".exe",
    "application/vnd.microsoft.portable-executable": ".exe",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/flac": ".flac",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "text/html": ".html",
    "text/plain": ".txt",
    "application/json": ".json",
}


def format_size(num_bytes: int | float | None, unknown_label: str = "Unknown") -> str:
    """Format byte count into human-readable IDM-style units."""
    if num_bytes is None or num_bytes < 0:
        return unknown_label
    value = float(num_bytes)
    if value < 1024:
        return f"{int(value)} Bytes"
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            return f"{value:.2f} {unit}"
    return f"{value:.2f} TB"


def format_speed(bps: float | int, zero_empty: bool = False) -> str:
    """Format transfer rate in bytes/sec into IDM-style speed string."""
    if bps <= 0:
        return "" if zero_empty else "0 Bytes/sec"
    value = float(bps)
    if value < 1024:
        return f"{int(value)} Bytes/sec"
    for unit in ("KB/sec", "MB/sec", "GB/sec"):
        value /= 1024.0
        if value < 1024.0 or unit == "GB/sec":
            return f"{value:.2f} {unit}" if value < 100 else f"{value:.1f} {unit}"
    return f"{value:.2f} GB/sec"


def format_eta(seconds: float | int | None) -> str:
    """Format estimated time remaining into readable string."""
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return ""
    total = int(round(seconds))
    if total < 60:
        return f"{total} sec"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} min {sec:02d} sec"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} hr {minutes:02d} min"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} hr"


def format_timestamp(ts: float | int | None) -> str:
    """Format Unix timestamp into IDM-style date/time string."""
    if ts is None or ts <= 0:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%b %d %Y %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return ""


def sanitize_filename(name: str, default: str = "download") -> str:
    """Sanitize a filename so it is valid on Windows and POSIX filesystems."""
    cleaned = name.strip().strip("\x00")
    cleaned = _INVALID_WIN_CHARS_RE.sub("_", cleaned)
    cleaned = cleaned.rstrip(" .")
    if not cleaned:
        cleaned = default

    stem, ext = os.path.splitext(cleaned)
    stem = stem.rstrip(" .")
    if not stem:
        stem = default
    if stem.upper() in _RESERVED_WIN_NAMES:
        stem = f"_{stem}"

    # Keep total length within safe 200-char filename budget while preserving extension
    max_stem_len = max(16, 200 - len(ext))
    if len(stem) > max_stem_len:
        stem = stem[:max_stem_len].rstrip(" .")
    return f"{stem}{ext}"


def _header_get_ci(headers: Mapping[str, str], target: str) -> str:
    target_lower = target.lower()
    for key, val in headers.items():
        if key.lower() == target_lower:
            return val
    return ""


def extract_filename_from_headers_or_url(
    headers: Mapping[str, str] | None,
    url: str,
    content_type: str = "",
) -> str:
    """Determine best filename from Content-Disposition, URL path, or Content-Type."""
    hdrs = headers or {}
    cd = _header_get_ci(hdrs, "Content-Disposition")
    if cd:
        m_ext = _RFC5987_RE.search(cd)
        if m_ext:
            charset = (m_ext.group(1) or "utf-8").strip().strip('"')
            raw_name = m_ext.group(2).strip().strip('"')
            try:
                decoded = unquote(raw_name, encoding=charset, errors="replace")
            except LookupError:
                decoded = unquote(raw_name, encoding="utf-8", errors="replace")
            if decoded.strip():
                return sanitize_filename(posixpath.basename(decoded))

        m_q = _FILENAME_QUOTED_RE.search(cd)
        if m_q:
            raw_q = unquote(m_q.group(1).strip())
            if raw_q:
                return sanitize_filename(posixpath.basename(raw_q))

        m_u = _FILENAME_UNQUOTED_RE.search(cd)
        if m_u:
            raw_u = unquote(m_u.group(1).strip().strip('"'))
            if raw_u:
                return sanitize_filename(posixpath.basename(raw_u))

    parsed = urlsplit(url)
    base = unquote(posixpath.basename(parsed.path)).strip()
    if base and base not in (".", "..", "/"):
        return sanitize_filename(base)

    ctype = (content_type or _header_get_ci(hdrs, "Content-Type")).split(";", 1)[0].strip().lower()
    ext = _MIME_FALLBACKS.get(ctype) or (mimetypes.guess_extension(ctype) if ctype else None) or ".bin"
    return sanitize_filename(f"download{ext}")


def unique_filepath(
    directory: str | Path,
    filename: str,
    reserved_paths: set[str] | None = None,
) -> Path:
    """Return a non-colliding file path in directory using `name (N).ext`."""
    target_dir = Path(directory)
    safe_name = sanitize_filename(filename)
    stem, ext = os.path.splitext(safe_name)
    reserved_norm = {os.path.normcase(os.path.abspath(p)) for p in (reserved_paths or set())}

    candidate = target_dir / safe_name
    counter = 1
    while candidate.exists() or os.path.normcase(os.path.abspath(str(candidate))) in reserved_norm:
        candidate = target_dir / f"{stem} ({counter}){ext}"
        counter += 1
    return candidate


def is_valid_http_url(text: str) -> bool:
    """Return True if text is a single valid http:// or https:// URL."""
    if not text:
        return False
    stripped = text.strip()
    if any(ch.isspace() for ch in stripped):
        return False
    if not stripped.lower().startswith(("http://", "https://")):
        return False
    parsed = urlsplit(stripped)
    host = parsed.hostname or ""
    if not host:
        return False
    return "." in host or host == "localhost" or ":" in host


def extract_urls_from_text(text: str) -> list[str]:
    """Extract unique HTTP(S) URLs from arbitrary multiline text."""
    if not text:
        return []
    seen: set[str] = set()
    urls: list[str] = []
    for raw in _URL_IN_TEXT_RE.findall(text):
        cleaned = raw.rstrip(".,;!?)]}'\"")
        if is_valid_http_url(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


def compute_file_hash(
    filepath: str | Path,
    algorithm: str = "sha256",
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Compute hex digest (md5, sha1, sha256) of a file in chunks."""
    algo = algorithm.lower().strip()
    if algo not in ("md5", "sha1", "sha256"):
        raise ValueError(f"Unsupported hash algorithm: {algorithm}")

    path = Path(filepath)
    total = path.stat().st_size
    hasher = hashlib.new(algo)
    read_so_far = 0
    chunk_size = 1024 * 1024

    with path.open("rb") as fh:
        while True:
            if cancel_event and cancel_event.is_set():
                return ""
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
            read_so_far += len(chunk)
            if progress_cb:
                progress_cb(read_so_far, total)
    return hasher.hexdigest()


def open_file_in_os(path: str | Path) -> bool:
    """Open file with default OS application."""
    raw = str(path or "").strip()
    if not raw:
        return False
    target = os.path.abspath(os.path.normpath(raw))
    if not os.path.exists(target):
        return False
    try:
        if sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(
                ["xdg-open", target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        return True
    except OSError:
        return False


def _win_select_file_in_explorer(target: str) -> bool:
    """Open containing folder and highlight file via native Win32 Shell API (immune to commas/spaces)."""
    if sys.platform != "win32":
        return False
    ole32 = None
    should_uninit = False
    try:
        shell32 = ctypes.WinDLL("shell32")
        ole32 = ctypes.WinDLL("ole32")

        shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        shell32.ILFree.restype = None
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_ulong,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None

        hr_com = int(ole32.CoInitializeEx(None, 0x2))  # COINIT_APARTMENTTHREADED
        should_uninit = hr_com in (0, 1)  # S_OK or S_FALSE

        pidl = shell32.ILCreateFromPathW(target)
        if not pidl:
            return False
        try:
            hr = int(shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0))
            return hr == 0
        finally:
            shell32.ILFree(pidl)
    except Exception:
        return False
    finally:
        if should_uninit and ole32 is not None:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def _linux_select_file_in_file_manager(target: str) -> bool:
    """Open containing folder and select file via Freedesktop FileManager1 D-Bus API."""
    gdbus = shutil.which("gdbus")
    if not gdbus:
        return False
    try:
        uri = Path(target).as_uri()
        proc = subprocess.run(
            [
                gdbus,
                "call",
                "--session",
                "--dest",
                "org.freedesktop.FileManager1",
                "--object-path",
                "/org/freedesktop/FileManager1",
                "--method",
                "org.freedesktop.FileManager1.ShowItems",
                f"['{uri}']",
                "",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
        )
        return proc.returncode == 0
    except Exception:
        return False


def open_folder_select_file(path: str | Path) -> bool:
    """Open parent folder and highlight file in OS file manager (Windows Explorer / Freedesktop / Finder)."""
    raw = str(path or "").strip()
    if not raw:
        return False
    target = os.path.abspath(os.path.normpath(raw))
    try:
        if sys.platform == "win32":
            if os.path.isdir(target):
                os.startfile(target)  # type: ignore[attr-defined]
                return True
            if os.path.isfile(target):
                if _win_select_file_in_explorer(target):
                    return True
                # Raw commandline keeps /select, outside quotes so Explorer never opens Documents
                subprocess.Popen(f'explorer.exe /select,"{target}"')
                return True
            parent = os.path.dirname(target)
            if parent and os.path.isdir(parent):
                os.startfile(parent)  # type: ignore[attr-defined]
                return True
            return False
        if sys.platform == "darwin":
            if os.path.isdir(target):
                subprocess.Popen(["open", target])
            else:
                subprocess.Popen(["open", "-R", target])
            return True
        if os.path.isdir(target):
            subprocess.Popen(
                ["xdg-open", target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        if os.path.isfile(target) and _linux_select_file_in_file_manager(target):
            return True
        parent = os.path.dirname(target)
        if not parent or not os.path.isdir(parent):
            return False
        subprocess.Popen(
            ["xdg-open", parent],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False


def open_with_dialog(path: str | Path) -> bool:
    """Invoke Windows 'Open with' shell dialog for a downloaded file."""
    raw = str(path or "").strip()
    if not raw:
        return False
    target = os.path.abspath(os.path.normpath(raw))
    if not os.path.exists(target):
        return False
    try:
        if sys.platform == "win32":
            subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", target])
            return True
        return open_file_in_os(target)
    except OSError:
        return False


def set_windows_autostart(enabled: bool, command: str) -> tuple[bool, str]:
    """Register or remove IDM Copy in Windows HKCU Run registry key."""
    if sys.platform != "win32":
        return False, "Autostart registry integration is only available on Windows."
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, "IDMCopy", 0, winreg.REG_SZ, command)
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, "IDMCopy")
            except FileNotFoundError:
                pass
        return True, ""
    except OSError as exc:
        return False, str(exc)


def set_linux_autostart(
    enabled: bool, command: str, icon_path: str = "", *, working_dir: str = ""
) -> tuple[bool, str]:
    """Create or remove XDG autostart .desktop entry for IDM Copy on Linux."""
    if sys.platform == "win32":
        return False, "Linux XDG autostart is only used on non-Windows systems."
    try:
        xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        cfg_root = Path(xdg_cfg) if xdg_cfg else (Path.home() / ".config")
        autostart_dir = cfg_root / "autostart"
        desktop_file = autostart_dir / "idm-copy.desktop"
        if enabled:
            autostart_dir.mkdir(parents=True, exist_ok=True)
            working_dir_entry = f"Path={working_dir}\n" if working_dir else ""
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Version=1.0\n"
                "Name=Internet Download Manager\n"
                "Comment=Multi-threaded Download Manager\n"
                f"Exec={command}\n"
                f"{working_dir_entry}"
                f"Icon={icon_path or 'idm-copy'}\n"
                "Terminal=false\n"
                "Categories=Network;FileTransfer;\n"
                "X-GNOME-Autostart-enabled=true\n"
            )
            desktop_file.write_text(content, encoding="utf-8", newline="\n")
        else:
            if desktop_file.exists():
                desktop_file.unlink()
        return True, ""
    except OSError as exc:
        return False, str(exc)


def set_system_autostart(
    enabled: bool, command: str, icon_path: str = "", *, working_dir: str = ""
) -> tuple[bool, str]:
    """Configure startup autostart cleanly on Windows (Registry) or Linux (XDG .desktop)."""
    if sys.platform == "win32":
        return set_windows_autostart(enabled, command)
    if sys.platform.startswith("linux"):
        return set_linux_autostart(enabled, command, icon_path=icon_path, working_dir=working_dir)
    return False, f"Autostart is not supported on platform '{sys.platform}'."


def configure_idm_autostart(enabled: bool) -> tuple[bool, str]:
    if not enabled:
        return set_system_autostart(False, "")

    project_root = Path(__file__).resolve().parents[2]
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return set_system_autostart(True, f'"{executable}"')

    if sys.platform == "win32":
        pythonw = executable.with_name("pythonw.exe")
        if not pythonw.is_file():
            return False, f"Python GUI launcher not found: {pythonw}"

        script = project_root / "run_idm.vbs"
        if script.is_file():
            windows_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
            wscript = windows_dir / "System32" / "wscript.exe"
            command = subprocess.list2cmdline([str(wscript), str(script), str(pythonw)])
        else:
            command = subprocess.list2cmdline([str(pythonw), "-m", "idm"])
        return set_system_autostart(True, command)

    launcher = os.environ.get("IDM_LAUNCHER_BIN", "").strip()
    if not (os.path.isfile(launcher) and os.access(launcher, os.X_OK)):
        launcher = ""
    icon = project_root / "assets" / "idm.png"
    command = f'"{launcher}"' if launcher else f'"{executable}" -m idm'
    return set_system_autostart(
        True, command, icon_path=str(icon) if icon.is_file() else "", working_dir=str(project_root)
    )


def play_system_sound(kind: str = "complete") -> None:
    """Play a subtle non-blocking OS notification sound on Windows or Linux."""
    if sys.platform == "win32":
        try:
            import winsound

            flag = winsound.MB_ICONASTERISK if kind == "complete" else winsound.MB_ICONHAND
            winsound.MessageBeep(flag)
        except Exception:
            pass
        return
    if sys.platform.startswith("linux"):
        event_id = "complete" if kind == "complete" else "dialog-error"
        try:
            canberra = shutil.which("canberra-gtk-play")
            if canberra:
                subprocess.Popen(
                    [canberra, "-i", event_id],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
            paplay = shutil.which("paplay")
            sound_file = f"/usr/share/sounds/freedesktop/stereo/{event_id}.oga"
            if paplay and os.path.isfile(sound_file):
                subprocess.Popen(
                    [paplay, sound_file],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        except Exception:
            pass


_SILENT_SUBPROCESS_LOCK = threading.Lock()
_SILENT_SUBPROCESS_INSTALLED = False

HEAVY_FILE_IO_THRESHOLD = 32 * 1024 * 1024
LOW_IO_COPY_RATE_BPS = 48 * 1024 * 1024


def _is_ffmpeg_command(args: Any, executable: Any = None) -> bool:
    """Return True if the target executable name starts with 'ffmpeg'."""
    target = executable
    if target is None:
        if isinstance(args, (list, tuple)):
            target = args[0] if args else ""
        elif isinstance(args, os.PathLike):
            target = os.fspath(args)
        elif isinstance(args, str):
            stripped = args.lstrip()
            if stripped.startswith(('"', "'")):
                q = stripped[0]
                end = stripped.find(q, 1)
                target = stripped[1:end] if end > 1 else stripped[1:]
            else:
                target = stripped.split(None, 1)[0] if stripped else ""
    base = os.path.basename(str(target or "").strip("\"'")).lower()
    return base.startswith("ffmpeg")


def hidden_subprocess_kwargs() -> dict[str, Any]:
    """Return Windows subprocess keyword arguments that hide console windows completely."""
    if sys.platform != "win32":
        return {}
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0
    return {"creationflags": no_win, "startupinfo": si}


def low_io_subprocess_kwargs() -> dict[str, Any]:
    """Return hidden Windows subprocess kwargs lowered to BELOW_NORMAL CPU priority."""
    kw = hidden_subprocess_kwargs()
    if sys.platform == "win32":
        below_normal = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
        kw["creationflags"] = int(kw.get("creationflags", 0)) | below_normal
    return kw


def set_process_low_io_priority(proc_or_handle: Any) -> bool:
    """Lower Windows ProcessIoPriority (VeryLow/Low) and PagePriority on a running child process."""
    if sys.platform != "win32" or proc_or_handle is None:
        return False
    try:
        raw = getattr(proc_or_handle, "_handle", proc_or_handle)
        if raw is None:
            return False
        h_proc = ctypes.c_void_p(int(raw))
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtSetInformationProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        ntdll.NtSetInformationProcess.restype = ctypes.c_long

        io_prio = ctypes.c_uint32(0)  # IoPriorityVeryLow
        status = int(ntdll.NtSetInformationProcess(h_proc, 33, ctypes.byref(io_prio), 4))
        if status != 0:
            io_prio = ctypes.c_uint32(1)  # IoPriorityLow
            status = int(ntdll.NtSetInformationProcess(h_proc, 33, ctypes.byref(io_prio), 4))

        mem_prio = ctypes.c_uint32(1)  # MEMORY_PRIORITY_VERY_LOW
        ntdll.NtSetInformationProcess(h_proc, 39, ctypes.byref(mem_prio), 4)
        return status == 0
    except Exception:
        return False


@contextlib.contextmanager
def windows_background_io_mode() -> Iterator[None]:
    """Enter Windows THREAD_MODE_BACKGROUND_BEGIN for low disk & cache impact on current thread."""
    if sys.platform != "win32":
        yield
        return
    entered = False
    h_thread: Any = None
    kernel32: Any = None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThread.argtypes = []
        kernel32.GetCurrentThread.restype = ctypes.c_void_p
        kernel32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        kernel32.SetThreadPriority.restype = ctypes.c_int
        h_thread = kernel32.GetCurrentThread()
        if h_thread:
            entered = bool(kernel32.SetThreadPriority(h_thread, 0x00010000))
    except Exception:
        entered = False
    try:
        yield
    finally:
        if entered and kernel32 is not None and h_thread:
            try:
                kernel32.SetThreadPriority(h_thread, 0x00020000)
            except Exception:
                pass


def install_silent_subprocess() -> None:
    """Wrap subprocess.Popen.__init__ idempotently on Windows to enforce hidden & low-I/O FFmpeg."""
    global _SILENT_SUBPROCESS_INSTALLED
    if sys.platform != "win32":
        return
    with _SILENT_SUBPROCESS_LOCK:
        if _SILENT_SUBPROCESS_INSTALLED:
            return
        orig_init = subprocess.Popen.__init__
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        below_normal = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
        prio_mask = 0x0000C1E0  # NORMAL/IDLE/HIGH/REALTIME/BELOW_NORMAL/ABOVE_NORMAL

        def _silent_popen_init(self: Any, *pargs: Any, **kwargs: Any) -> None:
            cmd_args = pargs[0] if len(pargs) > 0 else kwargs.get("args")
            exec_arg = pargs[2] if len(pargs) > 2 else kwargs.get("executable")
            is_ffmpeg = _is_ffmpeg_command(cmd_args, exec_arg)

            if len(pargs) > 13:
                flags = int(pargs[13] or 0)
                if not (flags & (new_console | detached)):
                    flags |= no_win
                if is_ffmpeg and not (flags & prio_mask):
                    flags |= below_normal
                pargs_list = list(pargs)
                pargs_list[13] = flags
                pargs = tuple(pargs_list)
            else:
                flags = int(kwargs.get("creationflags") or 0)
                if not (flags & (new_console | detached)):
                    flags |= no_win
                if is_ffmpeg and not (flags & prio_mask):
                    flags |= below_normal
                kwargs["creationflags"] = flags

            orig_init(self, *pargs, **kwargs)
            if is_ffmpeg:
                set_process_low_io_priority(self)

        subprocess.Popen.__init__ = _silent_popen_init  # type: ignore[method-assign]
        _SILENT_SUBPROCESS_INSTALLED = True


def low_io_command_prefix(cmd: list[str]) -> list[str]:
    """Prepend Linux ionice/nice wrappers on Linux; return cmd unchanged on other OSes."""
    cmd_list = list(cmd)
    if not sys.platform.startswith("linux"):
        return cmd_list
    prefix: list[str] = []
    ionice_bin = shutil.which("ionice")
    if ionice_bin:
        prefix.extend([ionice_bin, "-c", "2", "-n", "7"])
    nice_bin = shutil.which("nice")
    if nice_bin:
        prefix.extend([nice_bin, "-n", "10"])
    return prefix + cmd_list


def run_low_io_subprocess(
    cmd: list[str],
    *,
    timeout: float | None = None,
    stop_event: threading.Event | None = None,
    stdout: Any = subprocess.DEVNULL,
    stderr: Any = subprocess.DEVNULL,
) -> int:
    """Run a child command hidden at BELOW_NORMAL/nice CPU & VeryLow/ionice I/O priority."""
    eff_cmd = low_io_command_prefix(cmd)
    proc = subprocess.Popen(
        eff_cmd,
        stdout=stdout,
        stderr=stderr,
        **low_io_subprocess_kwargs(),
    )
    set_process_low_io_priority(proc)
    deadline = (time.monotonic() + timeout) if (timeout is not None and timeout > 0) else None

    while True:
        rc = proc.poll()
        if rc is not None:
            return int(rc)
        if stop_event is not None and stop_event.is_set():
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            return -1
        if deadline is not None and time.monotonic() > deadline:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            raise subprocess.TimeoutExpired(cmd, timeout or 0.0)
        if stop_event is not None:
            stop_event.wait(0.08)
        else:
            time.sleep(0.05)


def execute_power_action(action: str) -> tuple[bool, str]:
    """Execute OS power management action (shutdown, sleep, hibernate) on Windows or Linux."""
    action_l = (action or "").lower().strip()
    if sys.platform == "win32":
        hidden_kw = hidden_subprocess_kwargs()
        try:
            if action_l == "shutdown":
                subprocess.Popen(["shutdown", "/s", "/t", "0"], **hidden_kw)
                return True, ""
            if action_l == "hibernate":
                subprocess.Popen(["shutdown", "/h"], **hidden_kw)
                return True, ""
            if action_l == "sleep":
                subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], **hidden_kw)
                return True, ""
            return False, f"Unknown power action: {action}"
        except OSError as exc:
            return False, str(exc)

    if sys.platform.startswith("linux"):
        verb_map = {
            "shutdown": "poweroff",
            "sleep": "suspend",
            "hibernate": "hibernate",
        }
        verb = verb_map.get(action_l)
        if not verb:
            return False, f"Unknown power action: {action}"
        tool = shutil.which("systemctl") or shutil.which("loginctl")
        if not tool:
            return False, "Neither systemctl nor loginctl is available for Linux power management."
        try:
            subprocess.Popen(
                [tool, verb],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, ""
        except OSError as exc:
            return False, str(exc)

    return False, f"Power action '{action}' is not supported on platform '{sys.platform}'."


_FSCTL_SET_SPARSE = 0x000900C4


def open_sparse_random_file(path: str | Path, mode: str = "w+b") -> Any:
    """Open an unbuffered file handle and enable Windows NTFS sparse mode to avoid zero-fill."""
    fh = Path(path).open(mode, buffering=0)
    if os.name == "nt":
        try:
            import msvcrt

            handle = msvcrt.get_osfhandle(fh.fileno())
            bytes_ret = ctypes.c_ulong(0)
            ctypes.windll.kernel32.DeviceIoControl(
                handle, _FSCTL_SET_SPARSE, None, 0, None, 0, ctypes.byref(bytes_ret), None
            )
        except Exception:
            pass
    return fh


def clear_sparse_attribute(fh: Any) -> None:
    """Clear Windows NTFS sparse flag on an open handle once all byte ranges are written."""
    if fh is None or os.name != "nt":
        return
    try:
        import msvcrt

        handle = msvcrt.get_osfhandle(fh.fileno())
        flag = ctypes.c_ubyte(0)
        bytes_ret = ctypes.c_ulong(0)
        ctypes.windll.kernel32.DeviceIoControl(
            handle,
            _FSCTL_SET_SPARSE,
            ctypes.byref(flag),
            ctypes.sizeof(flag),
            None,
            0,
            ctypes.byref(bytes_ret),
            None,
        )
    except Exception:
        pass


def write_all_at(fh: Any, offset: int, data: bytes | bytearray | memoryview) -> None:
    """Seek to offset and write the entire buffer using an unbuffered FileIO handle."""
    view = memoryview(data)
    total = len(view)
    if total == 0:
        return
    fh.seek(offset)
    written = 0
    while written < total:
        n = fh.write(view[written:])
        if not n:
            raise OSError("Short unbuffered file write")
        written += n


def _nearest_existing_parent(path: Path) -> Path:
    cur = path
    while not cur.exists():
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return cur


def same_drive(path_a: str | Path, path_b: str | Path) -> bool:
    """Return True if two filesystem paths reside on the same volume/drive."""
    if os.name == "nt":
        da = os.path.splitdrive(os.path.abspath(str(path_a)))[0].lower()
        db = os.path.splitdrive(os.path.abspath(str(path_b)))[0].lower()
        if da and db:
            return da == db
    try:
        st_a = os.stat(_nearest_existing_parent(Path(path_a)))
        st_b = os.stat(_nearest_existing_parent(Path(path_b)))
        return st_a.st_dev == st_b.st_dev
    except OSError:
        return False


def choose_same_drive_temp_path(item_id: str, temp_dir: str | Path, save_dir: str | Path) -> Path:
    """Place .idm.part on the destination volume when possible so finalization is O(1) rename."""
    temp_dir_p = Path(temp_dir)
    save_dir_str = str(save_dir or "").strip()
    if save_dir_str and not same_drive(temp_dir_p, save_dir_str):
        save_dir_p = Path(save_dir_str)
        try:
            save_dir_p.mkdir(parents=True, exist_ok=True)
            if os.access(str(save_dir_p), os.W_OK):
                return save_dir_p / f".{item_id}.idm.part"
        except OSError:
            pass
    return temp_dir_p / f"{item_id}.idm.part"


def move_file_low_io(
    src: str | Path,
    dst: str | Path,
    *,
    stop_event: threading.Event | None = None,
    chunk_bytes: int = 2 * 1024 * 1024,
    max_bytes_per_sec: float = LOW_IO_COPY_RATE_BPS,
    pace_threshold: int = HEAVY_FILE_IO_THRESHOLD,
    on_progress: Callable[[int, int], None] | None = None,
) -> None:
    """Move a file via O(1) atomic replace when possible, else paced low-I/O background copy."""
    src_p = Path(src)
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(str(src_p), str(dst_p))
        return
    except OSError:
        pass

    total_sz = src_p.stat().st_size
    paced = bool(max_bytes_per_sec > 0 and total_sz > pace_threshold)
    buf = bytearray(max(65536, int(chunk_bytes)))
    mv = memoryview(buf)
    tmp_dst = dst_p.parent / f".{dst_p.name}.{os.getpid()}.moving.tmp"

    try:
        copied = 0
        start_ts = time.monotonic()
        with windows_background_io_mode():
            with src_p.open("rb", buffering=0) as src_fh, tmp_dst.open("wb", buffering=0) as dst_fh:
                while True:
                    if stop_event is not None and stop_event.is_set():
                        raise InterruptedError("Move aborted")
                    n = src_fh.readinto(buf)
                    if not n:
                        break
                    written = 0
                    while written < n:
                        w = dst_fh.write(mv[written:n])
                        if not w:
                            raise OSError("Short unbuffered copy write")
                        written += w
                    copied += n
                    if on_progress is not None:
                        on_progress(copied, total_sz)
                    if paced:
                        expected = copied / max_bytes_per_sec
                        elapsed = time.monotonic() - start_ts
                        delay = expected - elapsed
                        if delay > 0.002:
                            if stop_event is not None:
                                if stop_event.wait(delay):
                                    raise InterruptedError("Move aborted")
                            else:
                                time.sleep(delay)
                if paced and hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED"):
                    try:
                        os.posix_fadvise(src_fh.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                        os.posix_fadvise(dst_fh.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                    except OSError:
                        pass
        os.replace(str(tmp_dst), str(dst_p))
        try:
            src_p.unlink()
        except OSError:
            pass
    except Exception:
        try:
            tmp_dst.unlink()
        except OSError:
            pass
        raise

"""Tests for native C libcurl transport, 2MB buffered writes, ETA dynamic split, Multi-IP DNS, and yt-dlp acceleration."""

from __future__ import annotations

import ctypes
import hashlib
import inspect
import io
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from idm.core import dns_fallback
from idm.core import media as media_mod
from idm.core import utils as utils_mod
from idm.core.fast_http import is_native_curl_available
from idm.core.models import DownloadStatus
from idm.core.utils import (
    choose_same_drive_temp_path,
    clear_sparse_attribute,
    hidden_subprocess_kwargs,
    install_silent_subprocess,
    low_io_subprocess_kwargs,
    move_file_low_io,
    open_sparse_random_file,
    same_drive,
    set_process_low_io_priority,
    write_all_at,
)
from tests.conftest import deterministic_payload


def _wait_status(manager, item_id: str, targets: set[DownloadStatus], timeout: float = 25.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = manager.get_snapshot(item_id)
        if snap and snap.status in targets:
            return snap
        time.sleep(0.05)
    return manager.get_snapshot(item_id)


def _sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_native_curl_available_and_large_multisegment_sha256(http_server, temp_env) -> None:
    assert is_native_curl_available() is True
    tmp_path, _db, manager = temp_env
    size = 16 * 1024 * 1024  # 16 MiB
    url = f"{http_server.base_url}/file/{size}"

    snap = manager.add_download(
        url,
        filename="large_16mb.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=8,
        start_immediately=True,
    )
    done = _wait_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR}, timeout=25.0)
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert len(done.segments) >= 8
    assert Path(done.save_path).exists()
    assert _sha256(done.save_path) == http_server.sha256(size)


def test_eta_aware_dynamic_segmentation_splits_slow_donor(http_server, temp_env) -> None:
    tmp_path, _db, manager = temp_env
    size = 4 * 1024 * 1024
    url = f"{http_server.base_url}/file/{size}?asymmetric=1"

    snap = manager.add_download(
        url,
        filename="asymmetric_eta.bin",
        save_dir=str(tmp_path / "out"),
        max_connections=2,
        start_immediately=True,
    )
    done = _wait_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR}, timeout=25.0)
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert len(done.segments) > 2
    assert _sha256(done.save_path) == http_server.sha256(size)


def test_resolve_all_ips_caches_and_doh_fallback(monkeypatch) -> None:
    dns_fallback._RESOLVED_IPS_CACHE.clear()
    os_calls = 0

    def fake_getaddrinfo(host, port, family=0, socktype=0):
        nonlocal os_calls
        os_calls += 1
        if host == "multi.cdn.idm.local":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("2.2.2.2", 0)),
            ]
        raise socket.gaierror("OS DNS blocked")

    monkeypatch.setattr(dns_fallback, "_ORIG_GETADDRINFO", fake_getaddrinfo)

    ips1 = dns_fallback.resolve_all_ips("multi.cdn.idm.local")
    ips2 = dns_fallback.resolve_all_ips("multi.cdn.idm.local")
    assert ips1 == ["1.1.1.1", "2.2.2.2"]
    assert ips2 == ["1.1.1.1", "2.2.2.2"]
    assert os_calls == 1

    monkeypatch.setattr(
        dns_fallback,
        "resolve_via_doh",
        lambda host, ipv6=False, timeout=4.0: ["9.9.9.9", "8.8.8.8"] if not ipv6 else [],
    )
    doh_ips = dns_fallback.resolve_all_ips("doh.only.idm.local")
    assert doh_ips == ["9.9.9.9", "8.8.8.8"]


def test_ytdlp_direct_multisegment_video_and_audio_mux_and_fallback(
    http_server, temp_env, monkeypatch
) -> None:
    tmp_path, _db, manager = temp_env

    # Part A: direct progressive HTTP stream accelerated via multi-segment downloader without ydl download=True
    extract_calls: list[bool] = []
    size_a = 262144
    url_a = f"{http_server.base_url}/file/{size_a}"

    class FakeYdlDirect:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, url, download=False):
            extract_calls.append(bool(download))
            if download:
                raise AssertionError("yt-dlp download=True must NOT be called when direct HTTP acceleration succeeds")
            return {
                "title": "Accelerated Video",
                "url": url_a,
                "protocol": "https",
                "ext": "mp4",
                "filesize": size_a,
                "http_headers": {"User-Agent": "IDMTest/1.0"},
            }

        def prepare_filename(self, info):
            return ""

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FakeYdlDirect))

    s_fast = manager.add_download(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        filename="fast_vid.mp4",
        save_dir=str(tmp_path / "out"),
        max_connections=8,
        media_mode="ytdlp",
        media_format="best",
        start_immediately=True,
    )
    done_a = _wait_status(manager, s_fast.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR}, timeout=20.0)
    assert done_a is not None
    assert done_a.status == DownloadStatus.COMPLETE, done_a.error_message
    assert extract_calls == [False]
    assert len(done_a.segments) >= 2
    assert _sha256(done_a.save_path) == http_server.sha256(size_a)

    # Part B: direct HTTP fails (404) -> cleanly falls back to yt-dlp download=True
    fallback_payload = deterministic_payload(65536)
    calls_b: list[bool] = []

    class FakeYdlFallback:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, url, download=False):
            calls_b.append(bool(download))
            if not download:
                return {
                    "title": "Fallback Video",
                    "url": f"{http_server.base_url}/file/not-found-404",
                    "protocol": "https",
                    "ext": "mp4",
                }
            out_tmpl = str(self.opts["outtmpl"]).replace("%(ext)s", "mp4")
            Path(out_tmpl).parent.mkdir(parents=True, exist_ok=True)
            Path(out_tmpl).write_bytes(fallback_payload)
            return {
                "title": "Fallback Video",
                "ext": "mp4",
                "requested_downloads": [{"filepath": out_tmpl}],
            }

        def prepare_filename(self, info):
            return str(self.opts["outtmpl"]).replace("%(ext)s", "mp4")

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FakeYdlFallback))

    s_fb = manager.add_download(
        "https://www.youtube.com/watch?v=abcdefghijk",
        filename="fallback_vid.mp4",
        save_dir=str(tmp_path / "out"),
        max_connections=4,
        media_mode="ytdlp",
        media_format="best",
        start_immediately=True,
    )
    done_b = _wait_status(manager, s_fb.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR}, timeout=20.0)
    assert done_b is not None
    assert done_b.status == DownloadStatus.COMPLETE, done_b.error_message
    assert calls_b == [False, True]
    assert _sha256(done_b.save_path) == hashlib.sha256(fallback_payload).hexdigest()


def test_sparse_file_avoids_ntfs_zero_fill_and_clears_on_complete(tmp_path) -> None:
    p = tmp_path / "sparse_256mb.part"
    chunk = b"Z" * 65536
    t0 = time.perf_counter()
    fh = open_sparse_random_file(p, "w+b")
    try:
        assert isinstance(fh, io.FileIO)
        write_all_at(fh, 256 * 1024 * 1024, chunk)
    finally:
        fh.close()
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25, f"High-offset sparse write took {elapsed:.3f}s"

    if os.name == "nt":
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
        assert attrs != 0xFFFFFFFF
        assert attrs & 0x200  # FILE_ATTRIBUTE_SPARSE_FILE
        high = ctypes.c_ulong(0)
        low = ctypes.windll.kernel32.GetCompressedFileSizeW(str(p), ctypes.byref(high))
        alloc_bytes = (high.value << 32) | low
        assert alloc_bytes < 2 * 1024 * 1024, f"Unexpected NTFS zero-fill allocation: {alloc_bytes}"

    p2 = tmp_path / "complete_1mb.bin"
    payload = deterministic_payload(1024 * 1024)
    fh2 = open_sparse_random_file(p2, "w+b")
    try:
        write_all_at(fh2, 512 * 1024, payload[512 * 1024 :])
        write_all_at(fh2, 0, payload[: 512 * 1024])
        clear_sparse_attribute(fh2)
    finally:
        fh2.close()

    if os.name == "nt":
        attrs2 = ctypes.windll.kernel32.GetFileAttributesW(str(p2))
        assert attrs2 != 0xFFFFFFFF
        assert (attrs2 & 0x200) == 0
    assert hashlib.sha256(p2.read_bytes()).hexdigest() == hashlib.sha256(payload).hexdigest()


def test_ytdlp_fast_direct_pause_and_resume_preserves_progress_and_sha256(
    http_server, temp_env, monkeypatch
) -> None:
    tmp_path, _db, manager = temp_env
    size = 1024 * 1024  # 1 MiB
    url_direct = f"{http_server.base_url}/file/{size}?delay_ms=40"

    class FakeYdlPauseResume:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, url, download=False):
            if download:
                raise AssertionError("yt-dlp download=True must NOT be called")
            return {
                "title": "Resumable Video",
                "url": url_direct,
                "protocol": "https",
                "ext": "mp4",
                "filesize": size,
            }

        def prepare_filename(self, info):
            return ""

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FakeYdlPauseResume))

    snap = manager.add_download(
        "https://www.youtube.com/watch?v=resumable11",
        filename="resumable_vid.mp4",
        save_dir=str(tmp_path / "out"),
        max_connections=4,
        media_mode="ytdlp",
        media_format="best",
        start_immediately=True,
    )

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        cur = manager.get_snapshot(snap.id)
        if cur and cur.downloaded_size >= 131072 and cur.segments and cur.segments[0].current > 0:
            break
        time.sleep(0.02)

    manager.pause_download(snap.id, wait=True)
    paused = manager.get_snapshot(snap.id)
    assert paused is not None
    assert paused.status == DownloadStatus.PAUSED
    assert 0 < paused.downloaded_size < size

    work_dir = Path(manager.settings.temp_dir) / f"{snap.id}_ytdlp"
    state_file = work_dir / "fast_state.json"
    assert state_file.exists()

    incomplete_before = [s for s in paused.segments if not s.is_done and s.current > s.start]
    assert incomplete_before or any(s.is_done for s in paused.segments)

    http_server.request_log.clear()
    assert manager.start_download(snap.id) is True

    done = _wait_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR}, timeout=25.0)
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert _sha256(done.save_path) == http_server.sha256(size)
    assert not work_dir.exists()

    resumed_ranges = [rng for (_m, _p, rng) in http_server.request_log if rng and rng != "bytes=0-0"]
    first_seg_end = (size // 4) - 1
    assert f"bytes=0-{first_seg_end}" not in resumed_ranges, f"Segment 1 restarted from 0: {resumed_ranges}"
    if incomplete_before:
        assert any(
            f"bytes={s.current}-{s.end}" in resumed_ranges for s in incomplete_before
        ), f"Expected resume Range from paused offset, got {resumed_ranges}"


def test_silent_subprocess_forces_create_no_window_for_all_calls(monkeypatch) -> None:
    install_silent_subprocess()
    install_silent_subprocess()  # idempotent

    if sys.platform != "win32":
        assert hidden_subprocess_kwargs() == {}
        return

    kw = hidden_subprocess_kwargs()
    assert kw["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert kw["startupinfo"].wShowWindow == 0
    assert kw["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW

    import yt_dlp.utils as ytdlp_utils

    seen_flags: list[int] = []
    orig_exec = subprocess.Popen._execute_child
    sig = inspect.signature(orig_exec)

    def spy_exec(self, *args, **kwargs):
        bound = sig.bind(self, *args, **kwargs)
        seen_flags.append(int(bound.arguments["creationflags"]))
        return orig_exec(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "_execute_child", spy_exec)

    subprocess.run([sys.executable, "-c", "pass"], check=True)
    proc = ytdlp_utils.Popen([sys.executable, "-c", "pass"])
    assert proc.wait() == 0

    assert len(seen_flags) == 2
    assert all(flags & subprocess.CREATE_NO_WINDOW for flags in seen_flags), seen_flags


def test_move_file_low_io_same_drive_and_cross_device_fallback(tmp_path, monkeypatch) -> None:
    payload = deterministic_payload(1536 * 1024)
    expected_hash = hashlib.sha256(payload).hexdigest()

    # 1. Same-drive atomic replace
    src1 = tmp_path / "src_same.bin"
    dst1 = tmp_path / "out" / "dst_same.bin"
    src1.write_bytes(payload)
    move_file_low_io(src1, dst1)
    assert not src1.exists()
    assert dst1.exists()
    assert _sha256(dst1) == expected_hash

    # 2. Forced cross-device fallback path with pacing & cleanup check
    src2 = tmp_path / "src_cross.bin"
    dst2 = tmp_path / "out" / "dst_cross.bin"
    src2.write_bytes(payload)
    orig_replace = os.replace

    def fake_replace(a, b):
        if os.fspath(a) == str(src2):
            raise OSError(18, "Invalid cross-device link")
        return orig_replace(a, b)

    monkeypatch.setattr(os, "replace", fake_replace)
    progress_calls: list[tuple[int, int]] = []
    move_file_low_io(
        src2,
        dst2,
        chunk_bytes=262144,
        pace_threshold=1024,
        max_bytes_per_sec=64 * 1024 * 1024,
        on_progress=lambda cur, tot: progress_calls.append((cur, tot)),
    )
    assert not src2.exists()
    assert dst2.exists()
    assert _sha256(dst2) == expected_hash
    assert progress_calls and progress_calls[-1] == (len(payload), len(payload))
    assert not list(dst2.parent.glob("*.moving.tmp"))

    # 3. same_drive & choose_same_drive_temp_path behavior
    t_dir = tmp_path / "temp"
    s_dir = tmp_path / "save"
    assert same_drive(t_dir, s_dir) is True
    assert choose_same_drive_temp_path("item1", t_dir, s_dir) == t_dir / "item1.idm.part"

    monkeypatch.setattr(utils_mod, "same_drive", lambda _a, _b: False)
    assert choose_same_drive_temp_path("item2", t_dir, s_dir) == s_dir / ".item2.idm.part"


def test_low_io_ffmpeg_omits_faststart_on_heavy_video_and_muxes_to_dest_dir(
    http_server, temp_env, monkeypatch
) -> None:
    tmp_path, _db, manager = temp_env
    ffmpeg_exe = media_mod.get_ffmpeg_path()
    assert ffmpeg_exe

    if sys.platform == "win32":
        kw = low_io_subprocess_kwargs()
        assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert kw["creationflags"] & subprocess.BELOW_NORMAL_PRIORITY_CLASS
        p_child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(0.15)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kw,
        )
        assert set_process_low_io_priority(p_child) is True
        assert p_child.wait(timeout=5) == 0

        # Auto-lower priority whenever an ffmpeg binary is invoked via standard subprocess.run
        install_silent_subprocess()
        seen_flags: list[int] = []
        orig_exec = subprocess.Popen._execute_child
        sig = inspect.signature(orig_exec)

        def spy_exec(self, *args, **kwargs):
            bound = sig.bind(self, *args, **kwargs)
            seen_flags.append(int(bound.arguments["creationflags"]))
            return orig_exec(self, *args, **kwargs)

        monkeypatch.setattr(subprocess.Popen, "_execute_child", spy_exec)
        subprocess.run([ffmpeg_exe, "-version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        assert seen_flags
        assert seen_flags[-1] & subprocess.CREATE_NO_WINDOW
        assert seen_flags[-1] & subprocess.BELOW_NORMAL_PRIORITY_CLASS

    # Verify YtDlpDownloadTask omits -movflags +faststart for heavy files and muxes directly to dest_dir
    out_dir = tmp_path / "dest_movies"
    v_sz = 131072
    a_sz = 65536
    v_url = f"{http_server.base_url}/file/{v_sz}"
    a_url = f"{http_server.base_url}/file/{a_sz}"

    class FakeYdlDual:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, url, download=False):
            if download:
                raise AssertionError("yt-dlp download=True must NOT run")
            return {
                "title": "Heavy Dual Stream",
                "ext": "mp4",
                "http_headers": {},
                "requested_formats": [
                    {"url": v_url, "ext": "mp4", "protocol": "https", "filesize": v_sz},
                    {"url": a_url, "ext": "m4a", "protocol": "https", "filesize": a_sz},
                ],
            }

        def prepare_filename(self, info):
            return ""

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FakeYdlDual))
    monkeypatch.setattr(media_mod, "HEAVY_FILE_IO_THRESHOLD", 1024)

    mux_cmds: list[list[str]] = []

    def fake_run_low_io(cmd, **_kwargs):
        mux_cmds.append(list(cmd))
        out_p = Path(cmd[-1])
        out_p.parent.mkdir(parents=True, exist_ok=True)
        # Concatenate both inputs into destination file directly
        v_in = Path(cmd[cmd.index("-i") + 1]).read_bytes()
        second_i = cmd.index("-i", cmd.index("-i") + 1)
        a_in = Path(cmd[second_i + 1]).read_bytes()
        out_p.write_bytes(v_in + a_in)
        return 0

    monkeypatch.setattr(media_mod, "run_low_io_subprocess", fake_run_low_io)

    snap = manager.add_download(
        "https://www.youtube.com/watch?v=heavymux001",
        filename="heavy_movie.mp4",
        save_dir=str(out_dir),
        max_connections=4,
        media_mode="ytdlp",
        media_format="best",
        start_immediately=True,
    )
    done = _wait_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR}, timeout=25.0)
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert len(mux_cmds) == 1
    cmd = mux_cmds[0]
    assert "-movflags" not in cmd
    assert "+faststart" not in cmd
    assert Path(cmd[-1]).parent == out_dir
    assert Path(cmd[-1]).name.startswith(f".{snap.id}.merging.")
    assert Path(done.save_path).exists()
    assert not list(out_dir.glob("*.merging.*"))
    expected_mux = http_server.get_payload(v_sz) + http_server.get_payload(a_sz)
    assert Path(done.save_path).read_bytes() == expected_mux


def test_hls_pipe_remux_direct_to_dest_dir_without_joined_ts(tmp_path, temp_env, monkeypatch) -> None:
    _t, _db, manager = temp_env
    ffmpeg_exe = media_mod.get_ffmpeg_path()
    assert ffmpeg_exe

    # Build two real tiny MPEG-TS segments so ffmpeg pipe:0 succeeds cleanly
    ts_dir = tmp_path / "ts_gen"
    ts_dir.mkdir()
    seg_bytes: list[bytes] = []
    for idx, color in enumerate(("blue", "red")):
        seg_p = ts_dir / f"s{idx}.ts"
        subprocess.run(
            [
                ffmpeg_exe,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=64x64:d=0.5",
                "-f",
                "mpegts",
                str(seg_p),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **hidden_subprocess_kwargs(),
        )
        seg_bytes.append(seg_p.read_bytes())

    seg_defs = [
        {"url": f"https://cdn.example.com/seg_{i}.ts", "seq": i}
        for i in range(len(seg_bytes))
    ]
    fake_res = media_mod.MediaResolveResult(title="Pipe HLS")

    monkeypatch.setattr(media_mod, "parse_hls_playlist", lambda *_a, **_kw: (fake_res, seg_defs))
    monkeypatch.setattr(
        media_mod.HlsDownloadTask,
        "_fetch_bytes",
        lambda self, _sess, url, **_kw: seg_bytes[0] if url.endswith("seg_0.ts") else seg_bytes[1],
    )

    opened_names: list[str] = []
    orig_path_open = Path.open

    def spy_open(self, *args, **kwargs):
        opened_names.append(self.name)
        return orig_path_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy_open)

    out_dir = tmp_path / "hls_pipe_out"
    snap = manager.add_download(
        "https://cdn.example.com/pipe_test.m3u8",
        filename="pipe_stream.mp4",
        save_dir=str(out_dir),
        max_connections=2,
        media_mode="hls",
        start_immediately=True,
    )
    done = _wait_status(manager, snap.id, {DownloadStatus.COMPLETE, DownloadStatus.ERROR}, timeout=25.0)
    assert done is not None
    assert done.status == DownloadStatus.COMPLETE, done.error_message
    assert "joined.ts" not in opened_names
    out_file = Path(done.save_path)
    assert out_file.exists() and out_file.stat().st_size > 100
    assert b"ftyp" in out_file.read_bytes()[:64]
    assert not list(out_dir.glob("*.merging.*"))
    assert not (Path(manager.settings.temp_dir) / f"{snap.id}_hls").exists()


def test_open_folder_select_file_handles_dirs_spaces_commas_and_empty(tmp_path, monkeypatch) -> None:
    if sys.platform != "win32":
        return

    startfile_calls: list[str] = []
    shell_select_calls: list[str] = []
    popen_calls: list[object] = []

    monkeypatch.setattr(os, "startfile", lambda p: startfile_calls.append(str(p)), raising=False)
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, *_a, **_kw: popen_calls.append(cmd),
    )
    monkeypatch.setattr(
        utils_mod,
        "_win_select_file_in_explorer",
        lambda target: shell_select_calls.append(target) or True,
    )

    # 1. Empty or whitespace paths must return False without opening working directory
    assert utils_mod.open_folder_select_file("") is False
    assert utils_mod.open_folder_select_file("   ") is False
    assert utils_mod.open_file_in_os("") is False
    assert not startfile_calls and not shell_select_calls and not popen_calls

    # 2. Existing directory -> opens inside directory directly via os.startfile (never /select,)
    dl_dir = tmp_path / "Thư mục tải về, 2026"
    dl_dir.mkdir(parents=True)
    assert utils_mod.open_folder_select_file(dl_dir) is True
    assert startfile_calls == [os.path.abspath(str(dl_dir))]
    assert not shell_select_calls and not popen_calls
    startfile_calls.clear()

    # 3. Existing file with spaces + comma + Vietnamese -> selects file via Shell API
    dl_file = dl_dir / "tải về, video 1 (1080p).mp4"
    dl_file.write_bytes(b"video-data")
    abs_file = os.path.abspath(str(dl_file))
    assert utils_mod.open_folder_select_file(dl_file) is True
    assert shell_select_calls == [abs_file]
    assert not startfile_calls and not popen_calls

    # Verify PIDL creation via real Win32 shell32 succeeds for spaces+comma+Vietnamese path
    shell32 = ctypes.WinDLL("shell32")
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None
    pidl = shell32.ILCreateFromPathW(abs_file)
    assert pidl, "Expected valid non-null Win32 PIDL for path with spaces, comma, and Unicode"
    shell32.ILFree(pidl)

    # 4. If Shell API fails, fallback must pass unquoted /select, in a raw string (never a list!)
    monkeypatch.setattr(utils_mod, "_win_select_file_in_explorer", lambda _target: False)
    assert utils_mod.open_folder_select_file(dl_file) is True
    assert len(popen_calls) == 1
    assert isinstance(popen_calls[0], str)
    assert popen_calls[0] == f'explorer.exe /select,"{abs_file}"'
    popen_calls.clear()

    # 5. Missing file inside an existing parent directory -> opens parent directory
    missing_file = dl_dir / "deleted_file.mp4"
    assert utils_mod.open_folder_select_file(missing_file) is True
    assert startfile_calls == [os.path.abspath(str(dl_dir))]

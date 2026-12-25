"""Cross-platform builder producing universal standalone Linux x86_64 bundles (.run & .tar.gz)."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import posixpath
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
import urllib.request
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = PROJECT_ROOT / "dist"
CACHE_DIR = PROJECT_ROOT / "build" / "linux_cache"
WHEELS_DIR = CACHE_DIR / "wheels"

PINNED_PBS_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
    "cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
)
PINNED_PBS_FILENAME = "cpython-3.12.16+20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"

LINUX_WHEEL_SPECS = [
    "PySide6-Essentials>=6.6.0",
    "requests>=2.31.0",
    "curl-cffi>=0.10.0",
    "PySocks>=1.7.1",
    "beautifulsoup4>=4.12.0",
    "yt-dlp[default]>=2025.1.0",
    "imageio-ffmpeg>=0.5.0",
    "pycryptodome>=3.20.0",
    "deno>=2.0.0",
]

_PORTABLE_LAUNCHER_SH = """#!/usr/bin/env bash
set -euo pipefail

SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
HERE="$(cd -P "$(dirname "$SOURCE")" && pwd)"

export IDM_LAUNCHER_BIN="$HERE/idm-copy"
export PATH="$HERE/runtime/bin:$PATH"
exec "$HERE/runtime/bin/python3" -s -E -m idm "$@"
"""

_PORTABLE_INSTALL_SH = """#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"

mkdir -p "$BIN_DIR" "$APPS_DIR" "$ICON_DIR"

ICON_DEST="$ICON_DIR/idm-copy.png"
if [ -f "$HERE/app/assets/idm.png" ]; then
  cp -f "$HERE/app/assets/idm.png" "$ICON_DEST"
fi

LAUNCHER_WRAPPER="$BIN_DIR/idm-copy"
cat > "$LAUNCHER_WRAPPER" <<EOF
#!/usr/bin/env bash
exec "$HERE/idm-copy" "\\$@"
EOF
chmod +x "$LAUNCHER_WRAPPER"

DESKTOP_DEST="$APPS_DIR/idm-copy.desktop"
"$HERE/runtime/bin/python3" - "$HERE/app/linux/idm-copy.desktop.in" "$DESKTOP_DEST" "$LAUNCHER_WRAPPER" "$ICON_DEST" <<'PY'
import pathlib, sys
src, dst, exec_bin, icon_path = sys.argv[1:5]
exec_q = f'"{exec_bin}"' if " " in exec_bin else exec_bin
txt = pathlib.Path(src).read_text(encoding="utf-8")
txt = txt.replace("@EXEC_PATH@", exec_q).replace("@ICON_PATH@", icon_path)
pathlib.Path(dst).write_text(txt, encoding="utf-8", newline="\\n")
PY
chmod 644 "$DESKTOP_DEST"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" >/dev/null 2>&1 || true
fi

echo "IDM Copy desktop shortcut installed!"
echo "  - Run from terminal : $LAUNCHER_WRAPPER (or $HERE/idm-copy)"
echo "  - Browser extension : $HERE/app/browser_extension"
"""

_PORTABLE_UNINSTALL_SH = """#!/usr/bin/env bash
set -euo pipefail

APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_PATH="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps/idm-copy.png"
AUTOSTART_PATH="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/idm-copy.desktop"
LAUNCHER_WRAPPER="$HOME/.local/bin/idm-copy"

rm -f "$APPS_DIR/idm-copy.desktop" "$ICON_PATH" "$AUTOSTART_PATH" "$LAUNCHER_WRAPPER"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

echo "Removed IDM Copy Linux desktop shortcuts cleanly."
"""

_README_LINUX_TXT = """IDM Copy — Universal Linux x86_64 Edition
=======================================

Works across Ubuntu, Debian, Mint, Fedora, Arch, openSUSE, and other Linux x86_64 distros.

Quick Run (no installation needed):
  ./idm-copy

Optional: Add App Menu Shortcut & `idm-copy` Command:
  ./install.sh

Optional: Remove Shortcuts Later:
  ./uninstall.sh

Browser Extension Folder (Chrome / Edge / Brave -> Load unpacked):
  ./app/browser_extension

System Qt Libraries (if your distro lacks GUI X11/Wayland libs):
  - Ubuntu / Debian: sudo apt-get install -y libxcb-cursor0 libegl1 libgl1 libxkbcommon-x11-0 libdbus-1-3
  - Fedora:          sudo dnf install -y xcb-util-cursor mesa-libEGL libxkbcommon-x11
  - Arch Linux:      sudo pacman -S --needed xcb-util-cursor libxkbcommon-x11
"""

_RUN_MARKER = "__IDM_ARCHIVE_BELOW__"
_RUN_HEADER_TMPL = """#!/usr/bin/env bash
set -euo pipefail

VERSION="__IDM_VERSION__"
SHORT_SHA="__IDM_SHA__"
DATA_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/idm-copy-portable"
EXTRACT_DIR="$DATA_ROOT/idm-copy-${VERSION}-${SHORT_SHA}"
MARKER="$EXTRACT_DIR/.ready"

payload_line() {
  awk '/^__IDM_ARCHIVE_BELOW__$/{print NR + 1; exit 0;}' "$0"
}

ensure_extracted() {
  if [ -f "$MARKER" ] && [ -x "$EXTRACT_DIR/idm-copy/idm-copy" ]; then
    return 0
  fi
  command -v tar >/dev/null 2>&1 || { echo "Error: 'tar' is required to extract IDM Copy." >&2; exit 1; }
  mkdir -p "$DATA_ROOT"
  local tmp_stage
  tmp_stage="$(mktemp -d "$DATA_ROOT/.extract.XXXXXX")"
  chmod 755 "$tmp_stage"
  trap 'rm -rf "$tmp_stage"' EXIT
  local line_no
  line_no="$(payload_line)"
  echo "Extracting IDM Copy (Linux x86_64) first-time runtime..." >&2
  tail -n +"$line_no" "$0" | tar -xzf - -C "$tmp_stage"
  rm -rf "$EXTRACT_DIR"
  mv "$tmp_stage" "$EXTRACT_DIR"
  trap - EXIT
  date -u +%s > "$MARKER"
}

case "${1:-}" in
  --help-runner)
    cat <<'EOF'
IDM Copy — Universal Linux x86_64 Executable
Usage:
  ./IDM-Copy-__IDM_VERSION__-linux-x86_64.run [idm-args...]   Extract once & launch IDM Copy
  ./IDM-Copy-__IDM_VERSION__-linux-x86_64.run --install       Install App Menu shortcut & `idm-copy` command
  ./IDM-Copy-__IDM_VERSION__-linux-x86_64.run --uninstall     Remove App Menu shortcut & `idm-copy` command
  ./IDM-Copy-__IDM_VERSION__-linux-x86_64.run --extract DIR   Extract portable folder into DIR without launching
EOF
    exit 0
    ;;
  --extract)
    TARGET_DIR="${2:-./idm-copy-portable}"
    mkdir -p "$TARGET_DIR"
    LINE_NO="$(payload_line)"
    tail -n +"$LINE_NO" "$0" | tar -xzf - -C "$TARGET_DIR"
    echo "Extracted into $TARGET_DIR/idm-copy"
    exit 0
    ;;
  --install)
    ensure_extracted
    exec "$EXTRACT_DIR/idm-copy/install.sh"
    ;;
  --uninstall)
    if [ -x "$EXTRACT_DIR/idm-copy/uninstall.sh" ]; then
      exec "$EXTRACT_DIR/idm-copy/uninstall.sh"
    fi
    rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/idm-copy.desktop" \\
          "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps/idm-copy.png" \\
          "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/idm-copy.desktop" \\
          "$HOME/.local/bin/idm-copy"
    exit 0
    ;;
esac

ensure_extracted
exec "$EXTRACT_DIR/idm-copy/idm-copy" "$@"

exit 0
__IDM_ARCHIVE_BELOW__
"""


def _read_version() -> str:
    data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _ensure_assets() -> None:
    req = [
        PROJECT_ROOT / "assets" / "idm.png",
        PROJECT_ROOT / "assets" / "idm.ico",
        PROJECT_ROOT / "browser_extension" / "icon16.png",
        PROJECT_ROOT / "browser_extension" / "icon48.png",
        PROJECT_ROOT / "browser_extension" / "icon128.png",
    ]
    if all(p.is_file() for p in req):
        return
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    subprocess.run([sys.executable, "-m", "idm", "--self-test"], cwd=PROJECT_ROOT, env=env, check=True)


def _is_valid_targz(path: Path) -> bool:
    try:
        with tarfile.open(path, "r:gz") as tf:
            for member in tf:
                if member.isreg():
                    fh = tf.extractfile(member)
                    if fh is not None:
                        while fh.read(262144):
                            pass
        return True
    except Exception:
        return False


def download_pbs_runtime(cache_dir: Path = CACHE_DIR) -> Path:
    """Download relocatable Linux x86_64 CPython 3.12 runtime and validate gzip/tar integrity."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    for cand in sorted(cache_dir.glob("cpython-3.12.*-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz")):
        if _is_valid_targz(cand):
            return cand
        try:
            cand.unlink()
        except OSError:
            pass

    url = PINNED_PBS_URL
    filename = PINNED_PBS_FILENAME
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest",
            headers={"User-Agent": "idm-copy-linux-builder"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
        for asset in rel.get("assets", []):
            name = str(asset.get("name") or "")
            if (
                name.startswith("cpython-3.12.")
                and "x86_64-unknown-linux-gnu-install_only_stripped.tar.gz" in name
                and not name.endswith(".sha256")
            ):
                url = str(asset["browser_download_url"])
                filename = name
                break
    except Exception:
        pass

    dest = cache_dir / filename
    tmp = cache_dir / f"{filename}.downloading"
    import requests

    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            print(f"[build] Downloading Linux CPython 3.12 runtime ({attempt}/3): {filename} ...")
            with requests.get(
                url,
                stream=True,
                allow_redirects=True,
                timeout=(15, 60),
                headers={"User-Agent": "idm-copy-linux-builder"},
            ) as resp:
                resp.raise_for_status()
                expected = int(resp.headers.get("Content-Length") or -1)
                written = 0
                with tmp.open("wb") as out:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            out.write(chunk)
                            written += len(chunk)
                if expected > 0 and written != expected:
                    raise IOError(f"Truncated runtime download ({written}/{expected} bytes)")
            if not _is_valid_targz(tmp):
                raise IOError("Downloaded runtime failed tar.gz EOF verification")
            os.replace(tmp, dest)
            return dest
        except Exception as exc:
            last_err = exc
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
    raise RuntimeError(f"Failed to download valid Linux CPython runtime: {last_err}")


def download_linux_wheels(wheels_dir: Path = WHEELS_DIR) -> list[Path]:
    """Download all manylinux_2_28/manylinux2014 x86_64 wheels needed by IDM Copy."""
    wheels_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = wheels_dir.parent / f".{wheels_dir.name}.staging"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--dest",
        str(stage_dir),
        "--platform",
        "manylinux_2_28_x86_64",
        "--platform",
        "manylinux2014_x86_64",
        "--platform",
        "manylinux_2_17_x86_64",
        "--platform",
        "linux_x86_64",
        "--python-version",
        "312",
        "--implementation",
        "cp",
        "--abi",
        "cp312",
        "--only-binary=:all:",
        *LINUX_WHEEL_SPECS,
    ]
    print(f"[build] Ensuring Linux x86_64 wheels in {wheels_dir} ...")
    try:
        subprocess.run(cmd, cwd=PROJECT_ROOT, check=True)
        staged_wheels = sorted(stage_dir.glob("*.whl"))
        if not staged_wheels:
            raise RuntimeError(f"No Linux wheels found in {stage_dir}")
        for old_whl in wheels_dir.glob("*.whl"):
            old_whl.unlink()
        for whl in staged_wheels:
            shutil.move(str(whl), str(wheels_dir / whl.name))
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
    wheels = sorted(wheels_dir.glob("*.whl"))
    if not wheels:
        raise RuntimeError(f"No Linux wheels found in {wheels_dir}")
    return wheels


def _add_bytes(
    tf: tarfile.TarFile,
    seen: set[str],
    arcname: str,
    data: bytes,
    *,
    mode: int = 0o644,
    mtime: int = 0,
) -> int:
    clean = arcname.rstrip("/")
    if clean in seen:
        return 0
    seen.add(clean)
    ti = tarfile.TarInfo(name=clean)
    ti.size = len(data)
    ti.mode = mode
    ti.mtime = mtime
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    tf.addfile(ti, io.BytesIO(data))
    return len(data)


def _add_dir(
    tf: tarfile.TarFile,
    seen: set[str],
    arcname: str,
    *,
    mode: int = 0o755,
    mtime: int = 0,
) -> None:
    clean = arcname.rstrip("/")
    if not clean or clean in seen:
        return
    seen.add(clean)
    ti = tarfile.TarInfo(name=clean)
    ti.type = tarfile.DIRTYPE
    ti.mode = mode
    ti.mtime = mtime
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    tf.addfile(ti)


def _remap_runtime_member(raw_name: str, runtime_prefix: str) -> str:
    clean = raw_name.lstrip("./").rstrip("/")
    if clean == "python":
        return runtime_prefix
    if clean.startswith("python/"):
        return f"{runtime_prefix}/{clean[7:]}"
    return f"{runtime_prefix}/{clean}"


def _wheel_member_target(raw_name: str, runtime_prefix: str, site_packages: str) -> tuple[str, bool]:
    clean = raw_name.lstrip("./").replace("\\", "/")
    parts = clean.split("/")
    is_script = False
    if parts and parts[0].endswith(".data") and len(parts) >= 3:
        section = parts[1]
        rest = "/".join(parts[2:])
        if section == "scripts":
            is_script = True
            return f"{runtime_prefix}/bin/{rest}", is_script
        if section in ("purelib", "platlib"):
            return f"{site_packages}/{rest}", is_script
        if section == "data":
            return f"{runtime_prefix}/{rest}", is_script
        if section == "headers":
            return f"{runtime_prefix}/include/{rest}", is_script
    return f"{site_packages}/{clean}", is_script


def _should_be_executable(arcname: str, data: bytes, orig_mode: int, is_script: bool) -> bool:
    if is_script or data[:4] == b"\x7fELF":
        return True
    base = posixpath.basename(arcname)
    if base.endswith(".so") or ".so." in base or base.startswith("ffmpeg") or base == "deno" or base.endswith(".sh"):
        return True
    return bool(orig_mode & 0o111)


def populate_bundle_tar(
    tf: tarfile.TarFile,
    *,
    root_prefix: str,
    pbs_tar: Path,
    wheels: list[Path],
    mtime: int,
) -> int:
    """Stream runtime, Linux wheels, .pth, app code, and launchers directly into a TarFile."""
    seen: set[str] = set()
    total_bytes = 0
    runtime_prefix = f"{root_prefix}/runtime"
    site_packages = f"{runtime_prefix}/lib/python3.12/site-packages"
    app_prefix = f"{root_prefix}/app"

    parts_walk: list[str] = []
    for seg in root_prefix.split("/"):
        if not seg or seg == ".":
            continue
        parts_walk.append(seg)
        prefix_part = "/".join(parts_walk)
        if root_prefix.startswith("./"):
            _add_dir(tf, seen, f"./{prefix_part}", mtime=mtime)
        else:
            _add_dir(tf, seen, prefix_part, mtime=mtime)
    _add_dir(tf, seen, runtime_prefix, mtime=mtime)
    _add_dir(tf, seen, app_prefix, mtime=mtime)

    # 1. Stream python-build-standalone preserving symlinks & hardlinks
    _SKIP_RUNTIME_PREFIXES = (
        "python/bin/pip",
        "python/lib/python3.12/site-packages/pip",
        "python/lib/python3.12/ensurepip",
        "python/lib/python3.12/idlelib",
        "python/lib/python3.12/tkinter",
        "python/lib/python3.12/test",
    )
    with tarfile.open(pbs_tar, "r:gz") as src_tf:
        for member in src_tf:
            raw = member.name.lstrip("./").rstrip("/")
            if not raw or raw == "python" or any(raw == p or raw.startswith(p + "/") for p in _SKIP_RUNTIME_PREFIXES):
                continue
            mapped = _remap_runtime_member(member.name, runtime_prefix)
            if mapped in seen:
                continue
            seen.add(mapped)

            out_ti = tarfile.TarInfo(name=mapped)
            out_ti.type = member.type
            out_ti.mode = member.mode or (0o755 if member.isdir() else 0o644)
            out_ti.size = member.size if member.isreg() else 0
            out_ti.mtime = int(member.mtime or mtime)
            out_ti.uid = 0
            out_ti.gid = 0
            out_ti.uname = "root"
            out_ti.gname = "root"
            if member.issym():
                out_ti.linkname = member.linkname
                out_ti.mode = 0o777
            elif member.islnk():
                out_ti.linkname = _remap_runtime_member(member.linkname, runtime_prefix)

            if member.isreg():
                src_fh = src_tf.extractfile(member)
                assert src_fh is not None
                tf.addfile(out_ti, src_fh)
                total_bytes += member.size
            else:
                tf.addfile(out_ti)

    # 2. Unpack Linux wheels directly into runtime/lib/python3.12/site-packages & runtime/bin
    for whl in wheels:
        with zipfile.ZipFile(whl, "r") as zf:
            for zinfo in zf.infolist():
                if zinfo.is_dir():
                    continue
                target, is_script = _wheel_member_target(zinfo.filename, runtime_prefix, site_packages)
                if target in seen:
                    continue
                data = zf.read(zinfo.filename)
                if is_script and not data.startswith(b"\x7fELF") and data.startswith(b"#!"):
                    nl = data.find(b"\n")
                    first_line = data[:nl] if nl >= 0 else data
                    if b"python" in first_line.lower():
                        rest_data = data[nl + 1 :] if nl >= 0 else b""
                        data = b"#!/usr/bin/env python3\n" + rest_data

                orig_mode = (zinfo.external_attr >> 16) & 0o777
                if _should_be_executable(target, data, orig_mode, is_script):
                    mode = (orig_mode or 0o644) | 0o755
                else:
                    mode = orig_mode or 0o644
                total_bytes += _add_bytes(tf, seen, target, data, mode=mode, mtime=mtime)

    # 3. .pth pointing 4 levels up from runtime/lib/python3.12/site-packages -> app
    pth_rel = posixpath.relpath(app_prefix, site_packages)
    total_bytes += _add_bytes(
        tf,
        seen,
        f"{site_packages}/idm_copy.pth",
        f"{pth_rel}\n".encode("utf-8"),
        mode=0o644,
        mtime=mtime,
    )

    # 4. Copy application source, assets, browser extension, desktop template
    for folder_name in ("idm", "assets", "browser_extension"):
        base_dir = PROJECT_ROOT / folder_name
        for root, dirs, files in os.walk(base_dir):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not d.endswith(".egg-info"))
            rel_dir = Path(root).relative_to(PROJECT_ROOT).as_posix()
            _add_dir(tf, seen, f"{app_prefix}/{rel_dir}", mtime=mtime)
            for fname in sorted(files):
                if fname.endswith((".pyc", ".pyo")):
                    continue
                fpath = Path(root) / fname
                total_bytes += _add_bytes(
                    tf,
                    seen,
                    f"{app_prefix}/{rel_dir}/{fname}",
                    fpath.read_bytes(),
                    mode=0o644,
                    mtime=mtime,
                )

    _add_dir(tf, seen, f"{app_prefix}/linux", mtime=mtime)
    desktop_in_bytes = (PROJECT_ROOT / "linux" / "idm-copy.desktop.in").read_bytes().replace(b"\r\n", b"\n")
    total_bytes += _add_bytes(
        tf,
        seen,
        f"{app_prefix}/linux/idm-copy.desktop.in",
        desktop_in_bytes,
        mode=0o644,
        mtime=mtime,
    )

    # 5. Bundle top-level Linux launcher & shortcut scripts
    total_bytes += _add_bytes(
        tf,
        seen,
        f"{root_prefix}/idm-copy",
        _PORTABLE_LAUNCHER_SH.encode("utf-8"),
        mode=0o755,
        mtime=mtime,
    )
    total_bytes += _add_bytes(
        tf,
        seen,
        f"{root_prefix}/install.sh",
        _PORTABLE_INSTALL_SH.encode("utf-8"),
        mode=0o755,
        mtime=mtime,
    )
    total_bytes += _add_bytes(
        tf,
        seen,
        f"{root_prefix}/uninstall.sh",
        _PORTABLE_UNINSTALL_SH.encode("utf-8"),
        mode=0o755,
        mtime=mtime,
    )
    total_bytes += _add_bytes(
        tf,
        seen,
        f"{root_prefix}/README_LINUX.txt",
        _README_LINUX_TXT.encode("utf-8"),
        mode=0o644,
        mtime=mtime,
    )
    return total_bytes


def build_tarball(pbs_tar: Path, wheels: list[Path], out_tar: Path, mtime: int) -> None:
    tmp = out_tar.with_suffix(".gz.tmp")
    with tarfile.open(tmp, "w:gz", compresslevel=6) as tf:
        populate_bundle_tar(tf, root_prefix="idm-copy", pbs_tar=pbs_tar, wheels=wheels, mtime=mtime)
    os.replace(tmp, out_tar)


def build_run_bundle(tar_path: Path, out_run: Path, version: str) -> None:
    """Create a distro-agnostic single-file self-extracting .run executable for Linux x86_64."""
    hasher = hashlib.sha256()
    with tar_path.open("rb") as tfh:
        while True:
            chunk = tfh.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    short_sha = hasher.hexdigest()[:12]

    header_txt = (
        _RUN_HEADER_TMPL.replace("__IDM_VERSION__", version)
        .replace("__IDM_SHA__", short_sha)
        .replace("\r\n", "\n")
    )
    header_bytes = header_txt.encode("utf-8")

    tmp = out_run.with_suffix(".run.tmp")
    with tmp.open("wb") as out, tar_path.open("rb") as src:
        out.write(header_bytes)
        shutil.copyfileobj(src, out, length=1024 * 1024)
    os.replace(tmp, out_run)


def _assert_linux_x86_64_elf(data: bytes, label: str) -> None:
    if len(data) < 20 or data[:6] != b"\x7fELF\x02\x01":
        raise AssertionError(f"{label} is not a 64-bit little-endian Linux ELF binary")
    e_machine = int.from_bytes(data[18:20], "little")
    if e_machine != 62:
        raise AssertionError(f"{label} has unexpected e_machine={e_machine} (expected 62 for x86-64)")


def _verify_bundle_tarfile(tf: tarfile.TarFile, root_prefix: str) -> None:
    by_name: dict[str, tarfile.TarInfo] = {}
    for m in tf.getmembers():
        by_name[m.name] = m

    win_artifacts = [n for n in by_name if n.lower().endswith((".exe", ".dll", ".pyd"))]
    if win_artifacts:
        raise AssertionError(f"Found unexpected Windows binaries inside Linux bundle: {win_artifacts[:5]}")

    for lf_script in (f"{root_prefix}/idm-copy", f"{root_prefix}/install.sh", f"{root_prefix}/uninstall.sh"):
        ti = by_name.get(lf_script)
        if ti is None:
            raise AssertionError(f"Missing script {lf_script}")
        if (ti.mode & 0o111) == 0:
            raise AssertionError(f"Script {lf_script} is not executable (mode={oct(ti.mode)})")
        raw = tf.extractfile(ti).read()  # type: ignore[union-attr]
        if b"\r" in raw:
            raise AssertionError(f"CRLF found in {lf_script}")

    for req_file in (
        f"{root_prefix}/app/idm/__main__.py",
        f"{root_prefix}/app/browser_extension/manifest.json",
        f"{root_prefix}/app/assets/idm.png",
        f"{root_prefix}/app/linux/idm-copy.desktop.in",
    ):
        if req_file not in by_name:
            raise AssertionError(f"Missing app file: {req_file}")

    site_pkg = f"{root_prefix}/runtime/lib/python3.12/site-packages"
    pth_name = f"{site_pkg}/idm_copy.pth"
    pth_ti = by_name.get(pth_name)
    if pth_ti is None:
        raise AssertionError(f"Missing {pth_name}")
    pth_val = tf.extractfile(pth_ti).read().decode("utf-8").strip()  # type: ignore[union-attr]
    resolved_app = posixpath.normpath(f"{site_pkg}/{pth_val}")
    if root_prefix.startswith("./") and not resolved_app.startswith("./"):
        resolved_app = f"./{resolved_app}"
    if f"{resolved_app}/idm/__main__.py" not in by_name:
        raise AssertionError(f".pth target mismatch: {pth_val} -> {resolved_app}")

    curl_so_cands = [
        n for n in by_name
        if n.startswith(f"{site_pkg}/curl_cffi/_wrapper") and n.endswith(".so") and by_name[n].isreg()
    ]
    if not curl_so_cands:
        raise AssertionError("Missing curl_cffi Linux _wrapper*.so module")

    ffmpeg_cands = [
        n for n in by_name
        if n.startswith(f"{site_pkg}/imageio_ffmpeg/binaries/ffmpeg-linux") and by_name[n].isreg()
    ]
    if not ffmpeg_cands:
        raise AssertionError("Missing Linux ffmpeg binary in imageio_ffmpeg/binaries")

    if f"{site_pkg}/certifi/cacert.pem" not in by_name:
        raise AssertionError("Missing certifi/cacert.pem CA bundle")

    if not any(n.startswith(f"{site_pkg}/yt_dlp_ejs/") and by_name[n].isreg() for n in by_name):
        raise AssertionError("Missing yt_dlp_ejs JS challenge solver package")

    elf_exact = [
        f"{root_prefix}/runtime/bin/python3.12",
        f"{root_prefix}/runtime/bin/deno",
        f"{site_pkg}/PySide6/QtWidgets.abi3.so",
        f"{site_pkg}/PySide6/Qt/plugins/platforms/libqxcb.so",
        curl_so_cands[0],
        ffmpeg_cands[0],
    ]

    for ep in elf_exact:
        ti = by_name.get(ep)
        if ti is None:
            raise AssertionError(f"Missing ELF component: {ep}")
        if (ti.mode & 0o111) == 0:
            raise AssertionError(f"ELF component not executable: {ep} (mode={oct(ti.mode)})")
        data = tf.extractfile(ti).read(64)  # type: ignore[union-attr]
        _assert_linux_x86_64_elf(data, ep)


def verify_artifacts(tar_path: Path, run_path: Path) -> None:
    """Verify ELF x86-64 headers, permissions, .pth import path, zero Windows binaries, and .run payload."""
    tar_bytes = tar_path.read_bytes()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        _verify_bundle_tarfile(tf, "idm-copy")

    raw_run = run_path.read_bytes()
    marker = f"\n{_RUN_MARKER}\n".encode("ascii")
    idx = raw_run.find(marker)
    if idx < 0:
        raise AssertionError(f"Missing {_RUN_MARKER} marker in {run_path}")
    header_bytes = raw_run[: idx + len(marker)]
    payload_bytes = raw_run[idx + len(marker) :]

    if not header_bytes.startswith(b"#!/usr/bin/env bash\n"):
        raise AssertionError(f"Bad shebang in {run_path}")
    if b"\r" in header_bytes:
        raise AssertionError(f"CRLF byte found in {run_path} shell header")
    expected_sha = hashlib.sha256(tar_bytes).hexdigest()[:12].encode("ascii")
    if expected_sha not in header_bytes:
        raise AssertionError(f"Expected short SHA {expected_sha!r} not found in {run_path} header")
    if payload_bytes != tar_bytes:
        raise AssertionError(f"Embedded .tar.gz payload mismatch in {run_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build universal standalone Linux x86_64 bundles (.run & .tar.gz)."
    )
    parser.add_argument("--verify-only", action="store_true", help="Verify existing dist artifacts without rebuilding.")
    args = parser.parse_args(argv)

    version = _read_version()
    out_tar = DIST_DIR / "idm-copy-linux-x86_64.tar.gz"
    out_run = DIST_DIR / f"IDM-Copy-{version}-linux-x86_64.run"

    # Never keep .deb packages
    if DIST_DIR.exists():
        for deb in DIST_DIR.glob("*.deb"):
            try:
                deb.unlink()
            except OSError:
                pass

    if args.verify_only:
        verify_artifacts(out_tar, out_run)
        print(f"VERIFIED OK: {out_run.name} & {out_tar.name}")
        return 0

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    _ensure_assets()
    pbs_tar = download_pbs_runtime(CACHE_DIR)
    wheels = download_linux_wheels(WHEELS_DIR)
    mtime = int(time.time())

    print(f"[build] Packing universal portable tarball -> {out_tar} ...")
    build_tarball(pbs_tar, wheels, out_tar, mtime)
    print(f"[build] Packing universal self-extracting .run -> {out_run} ...")
    build_run_bundle(out_tar, out_run, version)

    print("[build] Verifying ELF64 x86-64 binaries, permissions, .pth import path, and .run payload ...")
    verify_artifacts(out_tar, out_run)
    print(
        f"BUILD COMPLETE:\n"
        f"  run    : {out_run} ({out_run.stat().st_size / (1024 * 1024):.1f} MB)\n"
        f"  tar.gz : {out_tar} ({out_tar.stat().st_size / (1024 * 1024):.1f} MB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

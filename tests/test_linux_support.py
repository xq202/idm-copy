"""Cross-platform tests verifying Linux XDG paths, D-Bus selection, autostart, scripts, and assets."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from idm.core import models, utils
from idm.ui.icons import generate_asset_files


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-linux"])
    return app  # type: ignore[return-value]


def test_xdg_default_dirs_on_linux(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    cfg_dir = tmp_path / "xdg_cfg"
    dl_dir = tmp_path / "xdg_dl"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_dir))
    monkeypatch.setenv("XDG_DOWNLOAD_DIR", str(dl_dir))

    assert models.default_data_dir() == cfg_dir / "IDMCopy"
    assert models.default_downloads_dir() == dl_dir / "IDM"

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DOWNLOAD_DIR", raising=False)
    assert models.default_data_dir() == Path.home() / ".config" / "IDMCopy"
    assert models.default_downloads_dir() == Path.home() / "Downloads" / "IDM"


def test_linux_autostart_creates_and_removes_desktop_entry(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    xdg_cfg = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_cfg))

    ok, err = utils.set_system_autostart(
        True,
        '"/opt/idm/.venv/bin/python" -m idm',
        icon_path="/home/user/.local/share/icons/idm-copy.png",
        working_dir="/opt/IDM Copy",
    )
    assert ok is True and err == ""

    desktop_file = xdg_cfg / "autostart" / "idm-copy.desktop"
    assert desktop_file.is_file()
    raw = desktop_file.read_bytes()
    assert b"\r" not in raw
    txt = raw.decode("utf-8")
    assert "[Desktop Entry]" in txt
    assert 'Exec="/opt/idm/.venv/bin/python" -m idm' in txt
    assert "Path=/opt/IDM Copy\n" in txt
    assert "Icon=/home/user/.local/share/icons/idm-copy.png" in txt
    assert "X-GNOME-Autostart-enabled=true" in txt

    ok_rm, err_rm = utils.set_system_autostart(False, "")
    assert ok_rm is True and err_rm == ""
    assert not desktop_file.exists()


def test_linux_open_folder_select_file_dbus_and_xdg_fallback(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    dl_dir = tmp_path / "Thư mục tải, 2026"
    dl_dir.mkdir(parents=True)
    dl_file = dl_dir / "tải về, video (1080p).mp4"
    dl_file.write_bytes(b"mp4")

    run_calls: list[list[str]] = []
    popen_calls: list[tuple[list[str], dict]] = []

    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("gdbus", "xdg-open") else None,
    )

    def fake_run(cmd, **_kw):
        run_calls.append(list(cmd))
        return SimpleNamespace(returncode=0)

    def fake_popen(cmd, **kw):
        popen_calls.append((list(cmd), kw))
        return SimpleNamespace(poll=lambda: 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    # 1. Existing file prefers FileManager1 D-Bus ShowItems
    assert utils.open_folder_select_file(dl_file) is True
    assert len(run_calls) == 1
    assert "org.freedesktop.FileManager1.ShowItems" in run_calls[0]
    assert f"['{dl_file.as_uri()}']" in run_calls[0]
    assert not popen_calls
    run_calls.clear()

    # 2. D-Bus failure falls back to xdg-open on parent folder
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_kw: SimpleNamespace(returncode=1))
    assert utils.open_folder_select_file(dl_file) is True
    assert len(popen_calls) == 1
    assert popen_calls[0][0] == ["xdg-open", os.path.abspath(str(dl_dir))]
    assert popen_calls[0][1].get("start_new_session") is True
    popen_calls.clear()

    # 3. Directory opens directly with xdg-open
    assert utils.open_folder_select_file(dl_dir) is True
    assert popen_calls[0][0] == ["xdg-open", os.path.abspath(str(dl_dir))]
    popen_calls.clear()

    # 4. open_file_in_os launches xdg-open detached
    assert utils.open_file_in_os(dl_file) is True
    assert popen_calls[0][0] == ["xdg-open", os.path.abspath(str(dl_file))]
    assert popen_calls[0][1].get("start_new_session") is True


def test_linux_power_actions_and_sound_and_low_io_prefix(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    popen_calls: list[list[str]] = []

    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, **_kw: popen_calls.append(list(cmd)) or SimpleNamespace(poll=lambda: 0),
    )

    tools = {
        "systemctl": "/usr/bin/systemctl",
        "loginctl": "/usr/bin/loginctl",
        "canberra-gtk-play": "/usr/bin/canberra-gtk-play",
        "paplay": "/usr/bin/paplay",
        "ionice": "/usr/bin/ionice",
        "nice": "/usr/bin/nice",
    }
    monkeypatch.setattr(shutil, "which", lambda name: tools.get(name))

    assert utils.execute_power_action("shutdown") == (True, "")
    assert utils.execute_power_action("sleep") == (True, "")
    assert utils.execute_power_action("hibernate") == (True, "")
    assert popen_calls[:3] == [
        ["/usr/bin/systemctl", "poweroff"],
        ["/usr/bin/systemctl", "suspend"],
        ["/usr/bin/systemctl", "hibernate"],
    ]
    popen_calls.clear()

    # Fallback to loginctl if systemctl is absent
    tools.pop("systemctl")
    assert utils.execute_power_action("sleep") == (True, "")
    assert popen_calls == [["/usr/bin/loginctl", "suspend"]]
    ok_bad, err_bad = utils.execute_power_action("bogus")
    assert ok_bad is False and "Unknown power action" in err_bad

    # Sound notification
    popen_calls.clear()
    utils.play_system_sound("complete")
    utils.play_system_sound("error")
    assert popen_calls == [
        ["/usr/bin/canberra-gtk-play", "-i", "complete"],
        ["/usr/bin/canberra-gtk-play", "-i", "dialog-error"],
    ]

    # Low I/O prefix via ionice + nice
    prefixed = utils.low_io_command_prefix(["ffmpeg", "-version"])
    assert prefixed == [
        "/usr/bin/ionice",
        "-c",
        "2",
        "-n",
        "7",
        "/usr/bin/nice",
        "-n",
        "10",
        "ffmpeg",
        "-version",
    ]


def test_generate_asset_files_creates_linux_png_icon(tmp_path) -> None:
    _ensure_qapp()
    assets_dir = tmp_path / "assets"
    ext_dir = tmp_path / "browser_extension"
    generate_asset_files(assets_dir, ext_dir)

    png_app = assets_dir / "idm.png"
    assert png_app.is_file()
    assert png_app.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert (assets_dir / "idm.ico").is_file()
    for sz in (16, 48, 128):
        assert (ext_dir / f"icon{sz}.png").is_file()


def test_linux_shell_scripts_exist_have_lf_and_valid_shebang() -> None:
    root = Path(__file__).resolve().parent.parent
    scripts = ("run_idm.sh", "install_linux.sh", "uninstall_linux.sh", "linux/build_linux.sh")
    for rel in scripts:
        p = root / rel
        assert p.is_file(), f"Missing script {rel}"
        raw = p.read_bytes()
        assert b"\r" not in raw, f"CRLF line ending found in {rel}"
        txt = raw.decode("utf-8")
        assert txt.startswith("#!/usr/bin/env bash\n")
        assert "set -euo pipefail" in txt

    install_txt = (root / "install_linux.sh").read_text(encoding="utf-8")
    assert "--self-test" in install_txt
    assert "idm-copy.desktop.in" in install_txt

    desktop_in = root / "linux" / "idm-copy.desktop.in"
    assert desktop_in.is_file()
    raw_desk = desktop_in.read_bytes()
    assert b"\r" not in raw_desk
    desk_txt = raw_desk.decode("utf-8")
    assert "[Desktop Entry]" in desk_txt
    assert "StartupWMClass=idm-copy" in desk_txt


def test_universal_linux_run_and_tar_bundles() -> None:
    root = Path(__file__).resolve().parent.parent
    build_sh_txt = (root / "linux" / "build_linux.sh").read_text(encoding="utf-8")
    assert "dpkg-deb" not in build_sh_txt
    assert ".deb" not in build_sh_txt

    dist_dir = root / "dist"
    assert not list(dist_dir.glob("*.deb")), "Unexpected .deb package in dist/"

    tar_path = dist_dir / "idm-copy-linux-x86_64.tar.gz"
    run_path = dist_dir / "IDM-Copy-1.0.0-linux-x86_64.run"
    assert tar_path.is_file(), f"Missing {tar_path}"
    assert run_path.is_file(), f"Missing {run_path}"

    spec = importlib.util.spec_from_file_location(
        "build_portable_linux",
        root / "linux" / "build_portable_linux.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.verify_artifacts(tar_path, run_path)

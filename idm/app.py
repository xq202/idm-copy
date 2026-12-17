"""Application bootstrapper for Internet Download Manager Copy."""

from __future__ import annotations

import argparse
import ctypes
import sys
import tempfile
from pathlib import Path

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from idm.core.bridge import LocalBridgeServer
from idm.core.database import Database
from idm.core.dns_fallback import install_doh_fallback
from idm.core.engine import DownloadManager
from idm.core.models import default_data_dir
from idm.core.scheduler import SchedulerManager
from idm.core.utils import install_silent_subprocess
from idm.ui.icons import generate_asset_files
from idm.ui.main_window import MainWindow

_SINGLE_INSTANCE_KEY = "IDMCopy_SingleInstance_Socket_v1"


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("IDMCopy.Desktop.App.1")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Internet Download Manager Copy")
    parser.add_argument("--data-dir", type=str, default="", help="Override persistent data directory")
    parser.add_argument("--add-url", type=str, default="", help="Pre-open Add URL flow for URL")
    parser.add_argument("--self-test", action="store_true", help="Initialize app cleanly, verify UI, and exit")
    args = parser.parse_args(argv)

    _set_windows_app_id()
    install_silent_subprocess()
    install_doh_fallback()
    app = QApplication(sys.argv if argv is None else ["idm", *argv])
    app.setApplicationName("Internet Download Manager")
    if sys.platform.startswith("linux") and hasattr(app, "setDesktopFileName"):
        app.setDesktopFileName("idm-copy")
    app.setQuitOnLastWindowClosed(False)

    project_root = Path(__file__).resolve().parent.parent
    assets_dir = project_root / "assets"
    ext_dir = project_root / "browser_extension"
    try:
        generate_asset_files(assets_dir, ext_dir)
    except OSError:
        pass

    # Single-instance check (skip during --self-test or custom --data-dir)
    local_server: QLocalServer | None = None
    if not args.self_test and not args.data_dir:
        probe_sock = QLocalSocket()
        probe_sock.connectToServer(_SINGLE_INSTANCE_KEY)
        if probe_sock.waitForConnected(250):
            msg = (args.add_url or "RAISE").encode("utf-8")
            probe_sock.write(msg)
            probe_sock.waitForBytesWritten(250)
            probe_sock.disconnectFromServer()
            return 0
        QLocalServer.removeServer(_SINGLE_INSTANCE_KEY)
        local_server = QLocalServer()
        local_server.listen(_SINGLE_INSTANCE_KEY)

    temp_ctx = None
    if args.data_dir:
        data_dir = Path(args.data_dir)
    elif args.self_test:
        temp_ctx = tempfile.TemporaryDirectory(prefix="idm_selftest_")
        data_dir = Path(temp_ctx.name)
    else:
        data_dir = default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(data_dir / "idm.db")
    manager = DownloadManager(db)
    scheduler = SchedulerManager(db, manager)
    bridge = LocalBridgeServer(
        port=manager.settings.bridge_port,
        active_count_fn=manager.active_count,
    )
    if manager.settings.bridge_enabled and not args.self_test:
        bridge.start(manager.settings.bridge_port)

    win = MainWindow(db, manager, scheduler, bridge, ext_dir)

    if local_server is not None:
        def on_new_conn() -> None:
            sock = local_server.nextPendingConnection()
            if not sock:
                return
            sock.waitForReadyRead(200)
            payload = bytes(sock.readAll()).decode("utf-8", errors="ignore").strip()
            sock.close()
            win.bring_to_front()
            if payload and payload != "RAISE":
                win.prompt_add_url(payload)

        local_server.newConnection.connect(on_new_conn)

    if args.self_test:
        win.show()
        app.processEvents()
        win.quit_application()
        app.processEvents()
        if temp_ctx is not None:
            temp_ctx.cleanup()
        print("SELF-TEST OK")
        return 0

    win.show()
    scheduler.startup()
    if args.add_url:
        win.prompt_add_url(args.add_url)

    code = app.exec()
    if local_server is not None:
        local_server.close()
    return code

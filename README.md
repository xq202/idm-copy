# Internet Download Manager Copy

Desktop **Internet Download Manager (IDM)** clone built for **Windows and Linux** in Python 3.12 and PySide6.

## Features
- **Multi-Threaded Dynamic Segmentation**: Splits downloads up to 32 concurrent HTTP/HTTPS connections and dynamically bisects remaining work when fast connections finish early.
- **Pause / Resume Persistence**: Saves segment state in SQLite (`idm.db`) and `.idm.part` temp files so paused or interrupted downloads resume accurately across restarts.
- **Authentic IDM UI**: Menu bar, customizable Classic/Modern toolbar, Category/Queue/Grabber tree, sortable download table, inline status progress bars, **Segmented Progress Bar**, 3-tab Progress Dialog, Download File Info, Download Complete, File Properties with **MD5 / SHA-1 / SHA-256 verification**.
- **Scheduler & Queues**: Multiple queues (`Main Download Queue`, `Synchronization Queue`, plus custom queues), concurrency limits, daily/weekly/once schedules, and post-completion actions.
- **Bandwidth Control**: Global Speed Limiter & per-download live Speed Limiter.
- **Batch Downloader & Site Grabber**: Wildcard patterns (`*`, `[01-20]`, `[a-z]`), `.ef2` / `.txt` import & export, and recursive Site Grabber crawler.
- **Clipboard Monitor, Drop Target, Tray & Browser Extension**: Loopback HTTP bridge (`127.0.0.1:16888`) + Manifest V3 Chrome/Edge/Brave extension in `browser_extension/` with floating **"Download this video"** panel, network stream sniffer (MP4/HLS/DASH), automatic browser Cookie/User-Agent forwarding, `Alt`-key download bypass, and **yt-dlp + ffmpeg** multi-quality video/audio downloading.
- **Themes & Languages**: Classic IDM, Modern Light, Dark Mode; English & Tiếng Việt.

## Quick Launch (Windows)
- Double-click `run_idm.vbs` (windowed, no console) or run `run_idm.bat`.
- Or via terminal:
  ```powershell
  .\.venv\Scripts\python.exe -m idm
  ```
- Try `Help -> Run Local 8-Segment Demo Download` inside the app to watch live 8-segment dynamic splitting offline!

## Linux Installation & Launch (Ubuntu / Debian / Fedora / Arch)
1. **Install system Qt/XCB runtime libraries (if not already installed)**:
   - Ubuntu / Debian:
     ```bash
     sudo apt-get install -y libxcb-cursor0 libegl1 libgl1 libxkbcommon-x11-0 python3-venv
     ```
   - Fedora:
     ```bash
     sudo dnf install -y xcb-util-cursor mesa-libEGL libxkbcommon-x11
     ```
   - Arch Linux:
     ```bash
     sudo pacman -S --needed xcb-util-cursor libxkbcommon-x11
     ```
2. **One-command install** (creates `.venv`, runs `--self-test`, installs desktop launcher & icon):
   ```bash
   chmod +x install_linux.sh run_idm.sh
   ./install_linux.sh
   ```
   *(Or pass `./install_linux.sh --install-sysdeps` to automatically install missing distro dependencies via `sudo`.)*
3. **Launch on Linux**:
   - From terminal: `idm-copy` or `./run_idm.sh`
   - Or open **Internet Download Manager** directly from your desktop application menu.
4. **Ready-to-run universal Linux `x86_64` bundles (no `.deb`/distro lock-in, works on Ubuntu/Debian/Mint/Fedora/Arch/openSUSE)**:
   - **Single-file executable** (`dist/IDM-Copy-1.0.0-linux-x86_64.run`):
     ```bash
     chmod +x IDM-Copy-1.0.0-linux-x86_64.run
     ./IDM-Copy-1.0.0-linux-x86_64.run            # Launch immediately
     ./IDM-Copy-1.0.0-linux-x86_64.run --install  # Optional: add App Menu shortcut & `idm-copy` command
     ```
   - **Portable archive** (`dist/idm-copy-linux-x86_64.tar.gz`):
     ```bash
     tar -xzf idm-copy-linux-x86_64.tar.gz
     ./idm-copy/idm-copy
     ```
   - Rebuild the universal bundles anytime (from Windows or Linux):
     ```bash
     python linux/build_portable_linux.py
     ```
     Or package natively on Linux with PyInstaller: `./linux/build_linux.sh`.
5. **Uninstall Linux shortcuts** (use `--purge` to also delete `~/.config/IDMCopy`, downloaded files stay safe):
   ```bash
   ./uninstall_linux.sh
   ```

## Browser Extension Setup (Chrome / Edge / Brave)
1. Open `chrome://extensions` (or `edge://extensions`).
2. Enable **Developer mode**.
3. Click **Load unpacked** and select the `browser_extension` folder (if already loaded, click the Reload icon on the extension card).
4. Features included:
   - Floating **"Download this video"** panel above web video players with selectable resolutions (1080p / 720p / 480p / Audio MP3 & M4A).
   - Automatic sniffing of streaming `.mp4`, `.m3u8` (HLS), and `.mpd` streams on the current tab.
   - Automatic browser Cookies, Referer, and User-Agent forwarding for authenticated downloads.
   - Auto-capture sends recognizable direct file links and links marked for download to IDM before the browser starts downloading. For downloads identified after a site responds, the extension pauses the browser download and cancels it when IDM accepts it. Use the optional extension filter or **hold `Alt`** while clicking to bypass IDM.

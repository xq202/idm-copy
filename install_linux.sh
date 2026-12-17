#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_SYSDEPS=0

for arg in "$@"; do
  case "$arg" in
    --install-sysdeps)
      INSTALL_SYSDEPS=1
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./install_linux.sh [--install-sysdeps]

Installs IDM Copy into a local .venv, verifies with `idm --self-test`, and installs:
  - Launcher CLI: ~/.local/bin/idm-copy
  - Desktop App : ~/.local/share/applications/idm-copy.desktop
  - App Icon    : ~/.local/share/icons/hicolor/256x256/apps/idm-copy.png

Options:
  --install-sysdeps   Install required PySide6/Qt system libraries via apt/dnf/pacman (uses sudo).
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required (Python 3.10+)." >&2
  exit 1
fi

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "Error: Python 3.10+ is required. Found: $(python3 --version)" >&2
  exit 1
fi

install_or_check_sysdeps() {
  if command -v apt-get >/dev/null 2>&1; then
    local pkgs=(libxcb-cursor0 libegl1 libgl1 libxkbcommon-x11-0 python3-venv)
    if [ "$INSTALL_SYSDEPS" -eq 1 ]; then
      echo "Installing Qt/Python system dependencies with apt-get..."
      sudo apt-get update
      sudo apt-get install -y "${pkgs[@]}"
    else
      local missing=()
      for p in "${pkgs[@]}"; do
        if ! dpkg -s "$p" >/dev/null 2>&1; then
          missing+=("$p")
        fi
      done
      if [ "${#missing[@]}" -gt 0 ]; then
        echo "Warning: Missing recommended Debian/Ubuntu packages: ${missing[*]}"
        echo "If venv creation or Qt GUI fails to start, run:"
        echo "  sudo apt-get install -y ${missing[*]}"
        echo "Or re-run: ./install_linux.sh --install-sysdeps"
      fi
    fi
  elif command -v dnf >/dev/null 2>&1; then
    local pkgs=(xcb-util-cursor mesa-libEGL libxkbcommon-x11)
    if [ "$INSTALL_SYSDEPS" -eq 1 ]; then
      echo "Installing Qt system dependencies with dnf..."
      sudo dnf install -y "${pkgs[@]}"
    elif ! rpm -q xcb-util-cursor >/dev/null 2>&1; then
      echo "Warning: If Qt GUI fails to start on Fedora/RHEL, install: sudo dnf install -y ${pkgs[*]}"
    fi
  elif command -v pacman >/dev/null 2>&1; then
    local pkgs=(xcb-util-cursor libxkbcommon-x11)
    if [ "$INSTALL_SYSDEPS" -eq 1 ]; then
      echo "Installing Qt system dependencies with pacman..."
      sudo pacman -S --needed --noconfirm "${pkgs[@]}"
    elif ! pacman -Qi xcb-util-cursor >/dev/null 2>&1; then
      echo "Warning: If Qt GUI fails to start on Arch Linux, install: sudo pacman -S --needed ${pkgs[*]}"
    fi
  fi
}

install_or_check_sysdeps

VENV_DIR="$SCRIPT_DIR/.venv"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  echo "Creating Python virtual environment at $VENV_DIR ..."
  python3 -m venv "$VENV_DIR"
fi

VENV_PY="$VENV_DIR/bin/python"
"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r "$SCRIPT_DIR/requirements.txt"
"$VENV_PY" -m pip install --no-deps -e "$SCRIPT_DIR"

echo "Running self-test and generating Linux icons..."
QT_QPA_PLATFORM=offscreen "$VENV_PY" -m idm --self-test

chmod +x "$SCRIPT_DIR/run_idm.sh" "$SCRIPT_DIR/uninstall_linux.sh" "$SCRIPT_DIR/linux/build_linux.sh" 2>/dev/null || true

BIN_DIR="$HOME/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
mkdir -p "$BIN_DIR" "$APPS_DIR" "$ICON_DIR"

ICON_DEST="$ICON_DIR/idm-copy.png"
if [ -f "$SCRIPT_DIR/assets/idm.png" ]; then
  cp -f "$SCRIPT_DIR/assets/idm.png" "$ICON_DEST"
fi

LAUNCHER_BIN="$BIN_DIR/idm-copy"
cat > "$LAUNCHER_BIN" <<EOF
#!/usr/bin/env bash
exec "$SCRIPT_DIR/run_idm.sh" "\$@"
EOF
chmod +x "$LAUNCHER_BIN"

DESKTOP_DEST="$APPS_DIR/idm-copy.desktop"
"$VENV_PY" - "$SCRIPT_DIR/linux/idm-copy.desktop.in" "$DESKTOP_DEST" "$LAUNCHER_BIN" "$ICON_DEST" <<'PY'
import pathlib, sys
src, dst, exec_bin, icon_path = sys.argv[1:5]
exec_q = f'"{exec_bin}"' if " " in exec_bin else exec_bin
txt = pathlib.Path(src).read_text(encoding="utf-8")
txt = txt.replace("@EXEC_PATH@", exec_q).replace("@ICON_PATH@", icon_path)
pathlib.Path(dst).write_text(txt, encoding="utf-8", newline="\n")
PY
chmod 644 "$DESKTOP_DEST"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" >/dev/null 2>&1 || true
fi

echo ""
echo "IDM Copy installed successfully on Linux!"
echo "  - Run from terminal : $LAUNCHER_BIN (or ./run_idm.sh)"
echo "  - App menu entry    : $DESKTOP_DEST"
echo "  - Chrome/Brave ext  : $SCRIPT_DIR/browser_extension"

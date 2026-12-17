#!/usr/bin/env bash
set -euo pipefail

PURGE=0
for arg in "$@"; do
  case "$arg" in
    --purge)
      PURGE=1
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./uninstall_linux.sh [--purge]

Removes IDM Copy Linux desktop launcher, autostart entry, icon, and ~/.local/bin/idm-copy.
Downloaded files are never deleted.

Options:
  --purge   Also delete IDM Copy configuration/database at ${XDG_CONFIG_HOME:-$HOME/.config}/IDMCopy
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_PATH="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps/idm-copy.png"
AUTOSTART_PATH="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/idm-copy.desktop"
LAUNCHER_BIN="$HOME/.local/bin/idm-copy"
CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/IDMCopy"

rm -f "$APPS_DIR/idm-copy.desktop" "$ICON_PATH" "$AUTOSTART_PATH" "$LAUNCHER_BIN"

if [ "$PURGE" -eq 1 ] && [ -d "$CFG_DIR" ]; then
  rm -rf "$CFG_DIR"
  echo "Removed IDM Copy config & database at $CFG_DIR"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

echo "IDM Copy desktop shortcuts uninstalled cleanly (downloaded files untouched)."

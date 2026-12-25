#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -P "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

VENV_PY="$PROJECT_ROOT/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is required to build universal Linux bundles." >&2
    exit 1
  fi
  python3 -m venv "$PROJECT_ROOT/.venv"
fi

"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r "$PROJECT_ROOT/requirements.txt" pyinstaller

echo "Generating app assets and validating self-test..."
QT_QPA_PLATFORM=offscreen "$VENV_PY" -m idm --self-test

rm -rf "$PROJECT_ROOT/build" "$PROJECT_ROOT/dist/idm-copy"
EXTRA_BINS=()
if [ -x "$PROJECT_ROOT/.venv/bin/deno" ]; then
  EXTRA_BINS+=(--add-binary "$PROJECT_ROOT/.venv/bin/deno:.")
fi
"$VENV_PY" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --name idm-copy \
  --icon "$PROJECT_ROOT/assets/idm.png" \
  --add-data "$PROJECT_ROOT/browser_extension:browser_extension" \
  --add-data "$PROJECT_ROOT/assets:assets" \
  "${EXTRA_BINS[@]}" \
  --collect-all curl_cffi \
  --collect-all imageio_ffmpeg \
  --collect-all deno \
  --collect-all yt_dlp \
  --collect-all yt_dlp_ejs \
  --collect-all certifi \
  --collect-all Crypto \
  --collect-binaries PySide6 \
  "$PROJECT_ROOT/idm/__main__.py"

ARCH="$(uname -m)"
TAR_OUT="$PROJECT_ROOT/dist/idm-copy-linux-${ARCH}.tar.gz"
tar -czf "$TAR_OUT" -C "$PROJECT_ROOT/dist" idm-copy
echo "Created universal portable Linux tarball: $TAR_OUT"

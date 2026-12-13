#!/usr/bin/env sh
set -eu
BRIDGE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
export PYTHONUTF8=1
export PYTHONDONTWRITEBYTECODE=1

if [ -x "$BRIDGE_DIR/dist/AI-Harness-Mesh" ]; then
    exec "$BRIDGE_DIR/dist/AI-Harness-Mesh" "$@"
fi

if [ -n "${AI_BRIDGE_PYTHON:-}" ] && [ -x "${AI_BRIDGE_PYTHON}" ]; then
    exec "${AI_BRIDGE_PYTHON}" -X utf8 "$BRIDGE_DIR/app_launcher.py" "$@"
fi

if command -v python3 >/dev/null 2>&1; then
    exec python3 -X utf8 "$BRIDGE_DIR/app_launcher.py" "$@"
fi

exec python -X utf8 "$BRIDGE_DIR/app_launcher.py" "$@"

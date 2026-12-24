#!/bin/sh
# Bridger MCP launcher for macOS / Linux (and POSIX shells).
#
#   sh scripts/start.sh --dir /path/to/project
#   sh scripts/start.sh --dir /path/to/project --profile full --tunnel tailscale
#
# Startup behavior:
#   1. Uses repo .venv/bin/python if present (auto-installs requirements.txt if needed).
#   2. Otherwise uses $BRIDGER_PYTHON if it is Python 3.10+ with dependencies already installed.
#   3. Otherwise finds Python 3.10+, creates .venv, installs requirements.txt, and launches Bridger.
#   Set BRIDGER_NO_AUTO_SETUP=1 to disable automatic .venv creation / pip install.
set -eu

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)
VENV_DIR="$REPO_ROOT/.venv"
VENV_PY="$VENV_DIR/bin/python"
REQ_FILE="$REPO_ROOT/requirements.txt"
AUTO_SETUP=1
if [ "${BRIDGER_NO_AUTO_SETUP:-0}" = "1" ]; then
  AUTO_SETUP=0
fi

is_py310() {
  [ -n "${1:-}" ] || return 1
  if command -v "$1" >/dev/null 2>&1 || [ -x "$1" ]; then
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
    return $?
  fi
  return 1
}

has_deps() {
  [ -n "${1:-}" ] || return 1
  if command -v "$1" >/dev/null 2>&1 || [ -x "$1" ]; then
    "$1" -c 'import sys, mcp, uvicorn, pydantic; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
    return $?
  fi
  return 1
}

PY=""

# 1. Existing repo .venv
if [ -x "$VENV_PY" ] && is_py310 "$VENV_PY"; then
  if has_deps "$VENV_PY"; then
    PY="$VENV_PY"
  elif [ "$AUTO_SETUP" = "1" ] && [ -f "$REQ_FILE" ]; then
    echo "[Bridger] Installing dependencies into .venv..."
    "$VENV_PY" -m pip install -r "$REQ_FILE"
    PY="$VENV_PY"
  else
    echo "Bridger: dependencies are missing in .venv. Run: .venv/bin/python -m pip install -r requirements.txt" >&2
    exit 1
  fi
fi

# 2. Explicit $BRIDGER_PYTHON that already has Bridger dependencies installed
if [ -z "$PY" ] && [ -n "${BRIDGER_PYTHON:-}" ] && has_deps "$BRIDGER_PYTHON"; then
  PY="$BRIDGER_PYTHON"
fi

# 3. First-time bootstrap: find Python 3.10+, create .venv, install requirements.txt
if [ -z "$PY" ]; then
  BASE_PY=""
  for c in "${BRIDGER_PYTHON:-}" python3.12 python3.11 python3.13 python3.10 python3 python; do
    if is_py310 "$c"; then
      BASE_PY="$c"
      break
    fi
  done
  if [ -z "$BASE_PY" ] && [ -d "${HOME:-}/.local/share/uv/python" ]; then
    for d in "${HOME}/.local/share/uv/python"/cpython-3.*; do
      if [ -x "$d/bin/python3" ] && is_py310 "$d/bin/python3"; then
        BASE_PY="$d/bin/python3"
        break
      fi
    done
  fi

  if [ -z "$BASE_PY" ]; then
    echo "Bridger: Python 3.10+ not found. Install Python 3.10-3.13 or set BRIDGER_PYTHON." >&2
    exit 1
  fi

  if [ "$AUTO_SETUP" = "0" ]; then
    if has_deps "$BASE_PY"; then
      PY="$BASE_PY"
    else
      echo "Bridger: .venv is not set up and BRIDGER_NO_AUTO_SETUP=1." >&2
      echo "  Run: $BASE_PY -m venv .venv && .venv/bin/python -m pip install -r requirements.txt" >&2
      exit 1
    fi
  else
    echo "[Bridger] First-time setup: creating .venv using $BASE_PY..."
    if ! "$BASE_PY" -m venv "$VENV_DIR"; then
      echo "Bridger: failed to create .venv. On Debian/Ubuntu, install python3-venv and retry." >&2
      exit 1
    fi
    if [ -f "$REQ_FILE" ]; then
      echo "[Bridger] Installing dependencies from requirements.txt..."
      "$VENV_PY" -m pip install -r "$REQ_FILE"
    fi
    PY="$VENV_PY"
  fi
fi

export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m bridger.cli "$@"

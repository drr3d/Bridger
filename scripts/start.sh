#!/bin/sh
# Bridger MCP launcher for macOS / Linux (and Git Bash).
#
#   sh scripts/start.sh --dir /path/to/project
#   sh scripts/start.sh --dir /path/to/project --profile full --tunnel tailscale
#
# Python lookup order: repo .venv, $BRIDGER_PYTHON, python3, python.
set -eu

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)

PY=""
for c in "$REPO_ROOT/.venv/bin/python" "${BRIDGER_PYTHON:-}" python3 python; do
  [ -n "$c" ] || continue
  if command -v "$c" >/dev/null 2>&1 || [ -x "$c" ]; then
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      PY="$c"
      break
    fi
  fi
done

if [ -z "$PY" ]; then
  echo "Bridger: Python 3.10+ not found. Create a .venv or set BRIDGER_PYTHON." >&2
  exit 1
fi

export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m bridger.cli "$@"
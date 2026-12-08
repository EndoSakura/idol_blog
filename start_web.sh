#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

PY_EXE=""
if command -v python3 >/dev/null 2>&1; then
  PY_EXE="python3"
elif command -v python >/dev/null 2>&1; then
  PY_EXE="python"
else
  echo "[Error] Python 3 not found. Please install Python 3.10+ first." >&2
  exit 1
fi

echo "Starting Sakamichi & Bokuao Media Hub (PC + Mobile LAN Web UI)..."
exec "$PY_EXE" blog_tool.py web --open "$@"

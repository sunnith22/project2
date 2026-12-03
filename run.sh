#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/backend"

PORT="${PORT:-8144}"
HOST="${HOST:-0.0.0.0}"

if [ -x "$SCRIPT_DIR/venv/bin/gunicorn" ]; then
  exec "$SCRIPT_DIR/venv/bin/gunicorn" -w 1 --threads 4 -b "${HOST}:${PORT}" app:app
else
  exec gunicorn -w 1 --threads 4 -b "${HOST}:${PORT}" app:app
fi

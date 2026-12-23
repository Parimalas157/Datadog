#!/usr/bin/env sh
set -eu

cd "$(dirname "$0")"

if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "[ERROR] Python 3.10+ not found. Install Python and try again." >&2
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "Creating virtual environment in .venv ..."
  "$PY" -m venv .venv
fi

VENV_PY=".venv/bin/python"
echo "Installing/checking dependencies ..."
"$VENV_PY" -m pip install --disable-pip-version-check -r backend/requirements.txt

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  echo "Tip: copy .env.example to .env to customize port, DB path, or Datadog keys."
fi

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"

echo ""
echo "Starting IncidentOps at http://${HOST}:${PORT}"
echo "Interactive API docs:   http://${HOST}:${PORT}/docs"
echo "Press Ctrl+C to stop."
echo ""
exec "$VENV_PY" -m uvicorn backend.main:app --host "$HOST" --port "$PORT"

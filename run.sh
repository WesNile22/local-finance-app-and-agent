#!/usr/bin/env bash
# Start Household Finance and open it in your browser. Safe to run repeatedly.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "First run: setting up (about a minute)..."
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
.venv/bin/python -c "import paths; print('Your data folder:', paths.ensure_home())"
PORT="${PORT:-8000}"
if curl -s -o /dev/null "http://127.0.0.1:$PORT/api/meta"; then
  echo "Already running."; open "http://127.0.0.1:$PORT" 2>/dev/null || true; exit 0
fi
( sleep 1.5; open "http://127.0.0.1:$PORT" 2>/dev/null || xdg-open "http://127.0.0.1:$PORT" 2>/dev/null || true ) &
exec .venv/bin/python server.py

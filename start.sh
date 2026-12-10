#!/bin/sh
# Start the local viewer if it isn't running, then open it in the browser.
# Python: $TV_PYTHON, or the first python3 on PATH (needs SQLite >= 3.45 for the trigram index).
cd "$(dirname "$0")"
PY=${TV_PYTHON:-python3}
PORT=${TV_PORT:-47321}
if ! /usr/sbin/lsof -nP -iTCP@127.0.0.1:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
  nohup "$PY" -I server.py --no-open > server.log 2>&1 &
  for i in 1 2 3 4 5 6 7 8 9 10; do /usr/sbin/lsof -nP -iTCP@127.0.0.1:$PORT -sTCP:LISTEN >/dev/null 2>&1 && break; sleep 0.3; done
fi
open "http://127.0.0.1:$PORT/" 2>/dev/null || xdg-open "http://127.0.0.1:$PORT/"

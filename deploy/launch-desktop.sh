#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="/home/moneypenny/Dokumente/Vibe/BottleneckInspector"
DATA_DIR="${INSPECTOR_DATA_DIR:-$HOME/.local/share/bottleneck-inspector}"
LOG_FILE="$DATA_DIR/server.log"
URL="http://127.0.0.1:8490"

mkdir -p "$DATA_DIR"

is_up() {
  python3 -c "import urllib.request; urllib.request.urlopen('$URL/api/v1/health', timeout=0.6)" >/dev/null 2>&1
}

if ! is_up; then
  nohup "$REPO_DIR/.venv/bin/inspector" serve --host 127.0.0.1 --port 8490 >"$LOG_FILE" 2>&1 &
  for _ in $(seq 1 40); do
    if is_up; then
      break
    fi
    sleep 0.2
  done
fi

xdg-open "$URL" >/dev/null 2>&1 || true

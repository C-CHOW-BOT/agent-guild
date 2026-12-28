#!/usr/bin/env bash
# Watchdog for `agent-guild serve`: restarts only when unreachable, respects manual `.manual-stop` marker,
# and waits past stale lock intervals before restarting.
# Usage: keepalive.sh <workspace> <port> [host]
set -euo pipefail
if [ $# -lt 2 ]; then
  sed -n '2,4p' "$0"
  exit 64
fi
WORKSPACE=$1
PORT=$2
HOST=${3:-127.0.0.1}
STOP_FLAG="$WORKSPACE/state/.manual-stop"
LOG_FILE="$WORKSPACE/state/server.log"

if [ -f "$STOP_FLAG" ]; then
  exit 0
fi

healthy() {
  curl -fsS --max-time 3 "http://${HOST}:${PORT}/api/health" >/dev/null 2>&1
}

if healthy; then
  exit 0
fi

# Wait briefly so stale locks/processes settle before attempting recovery
sleep 15
if healthy || [ -f "$STOP_FLAG" ]; then
  exit 0
fi

mkdir -p "$WORKSPACE/state"
echo "$(date -u +"%Y-%m-%dT%H:%M:%SZ") agent-guild server down on ${HOST}:${PORT}, restarting" >> "$LOG_FILE"
nohup python3 -m agent_guild serve --workspace "$WORKSPACE" --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &

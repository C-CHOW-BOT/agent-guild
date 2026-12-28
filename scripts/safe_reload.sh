#!/usr/bin/env bash
# Wait until zero tickets are running before restarting the local `agent-guild serve` process.
# Prevents an agent from killing itself mid-ticket.
# Usage: safe_reload.sh <workspace> <port> [host] [max_wait_sec]
set -euo pipefail
if [ $# -lt 2 ]; then
  sed -n '2,4p' "$0"
  exit 64
fi
WORKSPACE=$1
PORT=$2
HOST=${3:-127.0.0.1}
MAX_WAIT=${4:-180}
DEADLINE=$(( $(date +%s) + MAX_WAIT ))

while true; do
  running=$(curl -fsS --max-time 3 "http://${HOST}:${PORT}/api/health" 2>/dev/null \
    | python3 -c "import json,sys; print(json.load(sys.stdin).get('running_tickets', 0))" 2>/dev/null || echo "0")
  if [ "$running" = "0" ]; then
    break
  fi
  if [ "$(date +%s)" -ge "$DEADLINE" ]; then
    echo "Timed out waiting for $running running ticket(s) to finish; reload aborted." >&2
    exit 1
  fi
  sleep 5
done

pkill -f "agent_guild serve --workspace $WORKSPACE" 2>/dev/null || true
sleep 2
mkdir -p "$WORKSPACE/state"
nohup python3 -m agent_guild serve --workspace "$WORKSPACE" --host "$HOST" --port "$PORT" >> "$WORKSPACE/state/server.log" 2>&1 &
echo "Safe reload completed on http://${HOST}:${PORT}/"

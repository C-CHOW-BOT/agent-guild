#!/usr/bin/env bash
# Wait until zero tickets are running before restarting the local `agent-guild serve` process.
# Handles both `agent-guild serve` (pip entry point) and `python3 -m agent_guild serve`.
# Verifies old process exits and new process answers /api/health before reporting success.
# Usage: safe_reload.sh <workspace> <port> [host] [max_wait_sec]
set -euo pipefail
if [ $# -lt 2 ]; then
  sed -n '2,5p' "$0"
  exit 64
fi
WORKSPACE=$1
PORT=$2
HOST=${3:-127.0.0.1}
MAX_WAIT=${4:-180}
DEADLINE=$(( $(date +%s) + MAX_WAIT ))
LOG_FILE="$WORKSPACE/state/server.log"

find_pids() {
  pgrep -f "(agent-guild|agent_guild) serve.*--workspace[= ]${WORKSPACE}([[:space:]]|$)" 2>/dev/null || true
}

healthy() {
  curl -fsS --max-time 3 "http://${HOST}:${PORT}/api/health" >/dev/null 2>&1
}

while true; do
  if ! healthy; then
    break
  fi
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

old_pids=$(find_pids)
if [ -n "$old_pids" ]; then
  for pid in $old_pids; do
    kill "$pid" 2>/dev/null || true
  done
  stopped=0
  for _ in $(seq 1 20); do
    if [ -z "$(find_pids)" ]; then
      stopped=1
      break
    fi
    sleep 0.5
  done
  if [ "$stopped" -ne 1 ]; then
    echo "Old server process(es) did not exit: $(find_pids)" >&2
    exit 1
  fi
fi

mkdir -p "$WORKSPACE/state"
if [ -n "${AGENT_GUILD_CMD:-}" ]; then
  # shellcheck disable=SC2086
  nohup $AGENT_GUILD_CMD serve --workspace "$WORKSPACE" --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &
elif command -v agent-guild >/dev/null 2>&1; then
  nohup agent-guild serve --workspace "$WORKSPACE" --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &
else
  nohup python3 -m agent_guild serve --workspace "$WORKSPACE" --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &
fi
new_pid=$!

for _ in $(seq 1 30); do
  if ! kill -0 "$new_pid" 2>/dev/null; then
    echo "New agent-guild server (pid $new_pid) exited immediately; tail of $LOG_FILE:" >&2
    tail -n 20 "$LOG_FILE" >&2 || true
    exit 1
  fi
  if healthy; then
    echo "Safe reload completed on http://${HOST}:${PORT}/ (pid=$new_pid)"
    exit 0
  fi
  sleep 0.5
done

echo "New server (pid=$new_pid) failed health check on http://${HOST}:${PORT}/api/health" >&2
tail -n 20 "$LOG_FILE" >&2 || true
exit 1

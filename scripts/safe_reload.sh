#!/usr/bin/env bash
# Wait until zero tickets are running before restarting the local `agent-guild serve` process.
# Handles both `agent-guild serve` (pip entry point) and `python3 -m agent_guild serve`,
# including processes started with relative or symlinked `--workspace` paths.
# Verifies old process exits, port is actually free before launch, and the newly launched PID
# owns the listening socket and answers /api/health before reporting success.
# Usage: safe_reload.sh <workspace> <port> [host] [max_wait_sec]
set -euo pipefail
if [ $# -lt 2 ]; then
  sed -n '2,7p' "$0"
  exit 64
fi
WORKSPACE=$1
PORT=$2
HOST=${3:-127.0.0.1}
MAX_WAIT=${4:-180}
DEADLINE=$(( $(date +%s) + MAX_WAIT ))
WORKSPACE_ABS=$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$WORKSPACE")
LOG_FILE="$WORKSPACE_ABS/state/server.log"

find_pids() {
  python3 - "$WORKSPACE_ABS" "$$" <<'PY'
import os, subprocess, sys

target = sys.argv[1]
self_pid = int(sys.argv[2])
found = []

def extract_workspace(argv):
    for i, arg in enumerate(argv):
        if arg == "--workspace" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--workspace="):
            return arg.split("=", 1)[1]
    return None

def is_guild_serve(argv):
    if "serve" not in argv:
        return False
    for a in argv:
        base = os.path.basename(a)
        if base in ("agent-guild", "agent_guild"):
            return True
    return False

if os.path.isdir("/proc"):
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid in (self_pid, os.getpid()):
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
            if not raw:
                continue
            argv = [x.decode("utf-8", "ignore") for x in raw.split(b"\x00") if x]
            if not is_guild_serve(argv):
                continue
            ws = extract_workspace(argv)
            if not ws:
                continue
            if not os.path.isabs(ws):
                cwd = os.readlink(f"/proc/{pid}/cwd")
                ws_abs = os.path.realpath(os.path.join(cwd, ws))
            else:
                ws_abs = os.path.realpath(ws)
            if ws_abs == target:
                found.append(pid)
        except OSError:
            continue
else:
    import shlex
    out = subprocess.check_output(["ps", "-eo", "pid=,args="], text=True)
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid in (self_pid, os.getpid()):
            continue
        try:
            argv = shlex.split(parts[1])
        except ValueError:
            argv = parts[1].split()
        if not is_guild_serve(argv):
            continue
        ws = extract_workspace(argv)
        if ws and os.path.realpath(ws) == target:
            found.append(pid)

for pid in sorted(set(found)):
    print(pid)
PY
}

port_is_free() {
  python3 - "$HOST" "$PORT" <<'PY'
import socket, sys

host = sys.argv[1]
port = int(sys.argv[2])

# 1. If anything accepts a TCP connection on (host, port), the port is occupied.
try:
    with socket.create_connection((host, port), timeout=0.5):
        sys.exit(1)
except OSError:
    pass

# 2. Verify a listening socket can actually be bound on (host, port).
# SO_REUSEADDR allows rebinding past TIME_WAIT, while still failing EADDRINUSE if another LISTEN socket exists.
s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
try:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, port))
except OSError:
    sys.exit(1)
finally:
    s.close()
sys.exit(0)
PY
}

pid_listens_on_port() {
  python3 - "$1" "$PORT" <<'PY'
import os, subprocess, sys

root_pid = int(sys.argv[1])
port = int(sys.argv[2])

def process_tree_linux(root):
    children = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "r", encoding="utf-8", errors="ignore") as f:
                s = f.read()
            rparen = s.rfind(")")
            if rparen == -1:
                continue
            rest = s[rparen + 2:].split()
            ppid = int(rest[1])
            children.setdefault(ppid, []).append(int(name))
        except (OSError, ValueError, IndexError):
            continue
    seen = set()
    stack = [root]
    while stack:
        p = stack.pop()
        if p in seen:
            continue
        seen.add(p)
        stack.extend(children.get(p, []))
    return seen

if os.path.isdir("/proc"):
    target_hex = f"{port:04X}"
    listen_inodes = set()
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                next(f, None)
                for line in f:
                    cols = line.split()
                    if len(cols) < 10:
                        continue
                    local_addr, state, inode = cols[1], cols[3], cols[9]
                    if state == "0A" and local_addr.upper().endswith(":" + target_hex):
                        listen_inodes.add(inode)
        except OSError:
            continue
    if not listen_inodes:
        sys.exit(1)
    for pid in process_tree_linux(root_pid):
        fd_dir = f"/proc/{pid}/fd"
        try:
            for fd in os.listdir(fd_dir):
                try:
                    link = os.readlink(os.path.join(fd_dir, fd))
                except OSError:
                    continue
                if link.startswith("socket:[") and link.endswith("]"):
                    inode = link[8:-1]
                    if inode in listen_inodes:
                        sys.exit(0)
        except OSError:
            continue
    sys.exit(1)
else:
    try:
        out = subprocess.check_output(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"], text=True, stderr=subprocess.DEVNULL)
    except Exception:
        sys.exit(1)
    listening_pids = {int(line[1:]) for line in out.splitlines() if line.startswith("p") and line[1:].isdigit()}
    sys.exit(0 if root_pid in listening_pids else 1)
PY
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

# Confirm port is genuinely released before spawning the new server
port_released=0
for _ in $(seq 1 10); do
  if port_is_free; then
    port_released=1
    break
  fi
  sleep 0.3
done
if [ "$port_released" -ne 1 ]; then
  echo "Port ${HOST}:${PORT} is still occupied before starting new server; reload aborted." >&2
  exit 1
fi

mkdir -p "$WORKSPACE_ABS/state"
if [ -n "${AGENT_GUILD_CMD:-}" ]; then
  # shellcheck disable=SC2086
  nohup $AGENT_GUILD_CMD serve --workspace "$WORKSPACE_ABS" --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &
elif command -v agent-guild >/dev/null 2>&1; then
  nohup agent-guild serve --workspace "$WORKSPACE_ABS" --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &
else
  nohup python3 -m agent_guild serve --workspace "$WORKSPACE_ABS" --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &
fi
new_pid=$!

for _ in $(seq 1 30); do
  if ! kill -0 "$new_pid" 2>/dev/null; then
    echo "New agent-guild server (pid $new_pid) exited immediately; tail of $LOG_FILE:" >&2
    tail -n 20 "$LOG_FILE" >&2 || true
    exit 1
  fi
  if pid_listens_on_port "$new_pid" && healthy && kill -0 "$new_pid" 2>/dev/null; then
    echo "Safe reload completed on http://${HOST}:${PORT}/ (pid=$new_pid)"
    exit 0
  fi
  sleep 0.5
done

kill "$new_pid" 2>/dev/null || true
echo "New server (pid=$new_pid) failed ownership/health check on http://${HOST}:${PORT}/api/health" >&2
tail -n 20 "$LOG_FILE" >&2 || true
exit 1

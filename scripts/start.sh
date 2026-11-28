#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  -h|--help)
    cat <<'HELP'
Usage: scripts/start.sh
Start the installed backend at http://127.0.0.1:8000 and dashboard at
http://127.0.0.1:3100 in the foreground. Both ports must be free.
Stop with Ctrl-C or scripts/stop.sh in another terminal.
Install dependencies first; see README.md. No installs or AI calls are made here.
The session token stays in data/.session_token; paste it manually in Settings.
HELP
    exit 0 ;;
  "") ;;
  *) printf 'Usage: scripts/start.sh [--help]\n' >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || { printf 'Unexpected arguments.\n' >&2; exit 2; }

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
for command in python3 node setsid flock; do
  command -v "$command" >/dev/null || { printf 'Missing command: %s\n' "$command" >&2; exit 1; }
done
[[ -x backend/.venv/bin/internship-agent ]] || { printf 'Run (cd backend && uv sync --locked) first.\n' >&2; exit 1; }
[[ -f frontend/node_modules/next/dist/bin/next ]] || { printf 'Run (cd frontend && npm ci) first.\n' >&2; exit 1; }

umask 077
mkdir -p data
exec 9>data/.launcher.lock
flock -n 9 || { printf 'A launcher is already running for this checkout.\n' >&2; exit 1; }

# Bind without connecting or making HTTP requests. Never take over a listener.
python3 - <<'PY'
import socket
import sys

sockets = []
try:
    for port in (8000, 3100):
        listener = socket.socket()
        sockets.append(listener)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            sys.exit(f"Cannot bind 127.0.0.1:{port}; free the port before starting. No process was stopped.")
finally:
    for listener in sockets:
        listener.close()
PY

children=()
cleanup() {
  local status=$? pid attempt alive
  trap - EXIT
  trap '' INT TERM HUP
  if [[ ${#children[@]} -gt 0 ]]; then
    printf '\nStopping launcher children...\n'
    for pid in "${children[@]}"; do
      kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    done
    for ((attempt=0; attempt<100; attempt++)); do
      alive=0
      for pid in "${children[@]}"; do
        if kill -0 -- "-$pid" 2>/dev/null; then alive=1; fi
      done
      [[ $alive -eq 1 ]] || break
      sleep 0.1
    done
    for pid in "${children[@]}"; do
      kill -KILL -- "-$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    done
  fi
  rm -f -- "$ROOT/data/.launcher.pid"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 0' TERM
trap 'exit 129' HUP

# Record process birth time too, so stop.sh rejects a reused/stale PID.
read -r stat_line < "/proc/$$/stat"
read -r -a fields <<< "${stat_line##*) }"
printf '%s %s\n' "$$" "${fields[19]}" > data/.launcher.pid

# Separate sessions let cleanup reach npm/Next descendants without touching
# the caller's terminal or other agents. Children must not inherit the lock.
set +m
setsid "$ROOT/backend/.venv/bin/internship-agent" 9>&- &
children+=("$!")
(
  cd "$ROOT/frontend"
  exec setsid env NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 \
    node node_modules/next/dist/bin/next dev --hostname 127.0.0.1 --port 3100
) 9>&- &
children+=("$!")

printf 'Backend: http://127.0.0.1:8000\nDashboard: http://127.0.0.1:3100\n'
printf 'Wait for both services to report ready. Use Ctrl-C or scripts/stop.sh to stop.\n'
printf 'Open data/.session_token locally and paste its current contents in Settings.\n'
status=0
wait -n "${children[@]}" || status=$?
printf 'A service exited; stopping the remaining launcher children.\n' >&2
[[ $status -ne 0 ]] || status=1
exit "$status"

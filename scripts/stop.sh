#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  -h|--help)
    cat <<'HELP'
Usage: scripts/stop.sh
Ask this checkout's foreground launcher to shut down its own children.
Stale PID records are rejected; existing listeners are never killed by port.
HELP
    exit 0 ;;
  "") ;;
  *) printf 'Usage: scripts/stop.sh [--help]\n' >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || { printf 'Unexpected arguments.\n' >&2; exit 2; }
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

python3 - "$ROOT/data/.launcher.pid" <<'PY'
import os
from pathlib import Path
import signal
import sys

try:
    record = Path(sys.argv[1]).read_text().split()
except FileNotFoundError:
    print("No launcher PID record for this checkout.")
    sys.exit(0)
if len(record) != 2 or not all(value.isdecimal() for value in record) or int(record[0]) <= 1:
    sys.exit("Invalid launcher PID record; no signal sent.")
pid = int(record[0])
try:
    # A pidfd pins the process identity across validation and signal delivery.
    fd = os.pidfd_open(pid)
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        if fields[19] != record[1]:
            sys.exit("Stale launcher PID record; no signal sent.")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
    finally:
        os.close(fd)
except (ProcessLookupError, FileNotFoundError):
    sys.exit("Launcher has already exited; no signal sent.")
print("Shutdown requested. The launcher waits up to 10 seconds before forcing its children to exit.")
PY

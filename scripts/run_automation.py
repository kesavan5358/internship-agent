#!/usr/bin/env python3
"""Run from repo or invoked by systemd."""
import signal
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = REPO_ROOT / "backend" / "src"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from internship_agent import automation

if __name__ == "__main__":
    signal.signal(signal.SIGTERM, automation.sigterm_handler)
    automation.main()

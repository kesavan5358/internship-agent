"""Isolated backend for the Playwright browser regression suite.

Isolation contract (see e2e/README.md):
- SQLite database and all generated settings/documents live in a fresh
  ``tempfile.mkdtemp()`` directory; data/app.db is never opened.
- Only ``FakeProvider`` is injected. No CLI provider, network discovery,
  employer submission or real token file is ever used.
- The listening port is fixed at 127.0.0.1:18000 and the process refuses to
  start if it is occupied. It never reuses or kills another server.

Run directly (Playwright's webServer does this):
    backend/.venv/bin/python e2e/serve_test_backend.py
"""
import os
from pathlib import Path
import socket
import sys
import tempfile

BACKEND_SRC = Path(__file__).resolve().parents[1] / "backend" / "src"
sys.path.insert(0, str(BACKEND_SRC))

import uvicorn  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from internship_agent import ai  # noqa: E402
from internship_agent.db import init_db, make_engine  # noqa: E402
from internship_agent.main import configure_logging, create_app  # noqa: E402

HOST = "127.0.0.1"
PORT = 18000
# Fixed and explicitly test-only. It grants access to this temporary database
# and nothing else: the real data/.session_token is never read or written.
TEST_TOKEN = os.environ.get("E2E_TEST_TOKEN", "test-only-e2e-token-1117")

# Synthetic CV facts matching backend/tests/fixtures/synthetic_cv.{docx,pdf}.
# The extraction provider is a FakeProvider, so no external model is called.
SYNTHETIC_PROFILE = {
    "name": "Aisha Rahman",
    "location": "Dubai, UAE",
    "education": [{
        "institution": "Example University Dubai",
        "degree": "Bachelor of Computer Science",
        "field": "Cyber Security",
        "location": "Dubai, UAE",
        "start": "2024",
        "end": "2027",
        "details": [],
    }],
    "skills": ["Python", "Bash", "Wireshark", "Nmap", "Splunk", "Linux"],
    "projects": [
        {
            "name": "Home SOC Lab",
            "date": "March 2026",
            "bullets": [
                "Deployed Splunk Free on an Ubuntu VM and forwarded logs from 3 Windows hosts",
                "Wrote 12 detection searches for brute-force and port-scan activity",
            ],
        },
        {
            "name": "Packet Analysis Toolkit",
            "date": "November 2025",
            "bullets": ["Built a Python script that summarises PCAP files with Scapy"],
        },
    ],
    "certifications": [{
        "name": "CompTIA Security+",
        "issuer": "CompTIA",
        "date": "",
        "status": "in progress",
    }],
    "experience": [],
    "achievements": ["Top 10% in the university CTF, 2025"],
}


def port_is_occupied() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((HOST, PORT)) == 0


def main() -> int:
    if port_is_occupied():
        print(
            f"refusing to start: {HOST}:{PORT} is already in use; "
            "the e2e suite never reuses or kills another server",
            file=sys.stderr,
        )
        return 2

    workspace = Path(tempfile.mkdtemp(prefix="internship-e2e-"))
    workspace.chmod(0o700)
    database = workspace / "test.db"
    settings_path = workspace / "settings.json"
    document_root = workspace / "documents"
    document_root.mkdir(mode=0o700)

    engine = make_engine(f"sqlite:///{database}")
    init_db(engine)

    providers = {"fake": ai.FakeProvider([dict(SYNTHETIC_PROFILE) for _ in range(8)])}
    app = create_app(engine, TEST_TOKEN, ai_providers=providers)
    # Override the production defaults installed by create_app(): both are
    # redirected into the disposable workspace before any request is served.
    app.state.settings_path = settings_path
    app.state.document_root = document_root

    # The app only trusts http://127.0.0.1:3000. When that port is held by an
    # unrelated local process, a verification run may point the dashboard at a
    # spare port; E2E_EXTRA_ORIGIN adds exactly that one origin to this
    # disposable test app (never to the real backend).
    extra_origin = os.environ.get("E2E_EXTRA_ORIGIN")
    if extra_origin:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[extra_origin],
            allow_methods=["*"],
            allow_headers=["x-session-token", "content-type"],
        )

    configure_logging()
    print(
        f"e2e test backend: http://{HOST}:{PORT} "
        f"(db={database}, settings={settings_path}, documents={document_root})",
        file=sys.stderr,
        flush=True,
    )
    try:
        uvicorn.run(app, host=HOST, port=PORT, log_config=None)
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

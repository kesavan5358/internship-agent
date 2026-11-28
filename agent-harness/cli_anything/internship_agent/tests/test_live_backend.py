"""Installed CLI against an isolated real server; no provider or personal data access."""

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import textwrap
import time

import httpx
import pytest


REPOSITORY = Path(__file__).resolve().parents[4]
BACKEND_PYTHON = REPOSITORY / "backend/.venv/bin/python"
INSTALLED_CLI = REPOSITORY / "agent-harness/.venv/bin/cli-anything-internship-agent"

# Run this generated file with the backend interpreter, never import backend
# dependencies into the CLI venv or call main.serve() (which uses real data/).
SERVER_SOURCE = textwrap.dedent("""\
    import logging
    from pathlib import Path
    import socket
    import sys

    logging.disable(logging.CRITICAL)
    import uvicorn
    from sqlmodel import Session
    from internship_agent import ai
    from internship_agent.db import init_db, make_engine, utcnow
    from internship_agent.main import create_app, new_session_token
    from internship_agent.matching import Settings as MatchingSettings
    from internship_agent.models import ProfileFact
    from internship_agent.settings import ApplySettings, Settings, save_settings

    root = Path(sys.argv[1])
    engine = make_engine(f"sqlite:///{root / 'app.db'}")
    init_db(engine)
    with Session(engine) as session:
        session.add_all([
            ProfileFact(kind="skill", text="Python", confirmed_at=utcnow()),
            ProfileFact(kind="skill", text="Linux", confirmed_at=utcnow()),
            ProfileFact(kind="skill", text="Wireshark"),
        ])
        session.commit()

    # Catch accidental fallback to config/provider discovery before it can read
    # configuration or invoke an installed AI command.
    def forbidden_providers(*args, **kwargs):
        raise RuntimeError("Provider discovery forbidden in live CLI tests")
    ai.configured_providers = forbidden_providers
    app = create_app(engine, new_session_token(root / '.session_token'), ai_providers={})
    app.state.document_root = root / 'documents'
    app.state.settings_path = root / 'settings.json'
    save_settings(app.state.settings_path, Settings(
        matching=MatchingSettings(paid_only=False),
        application=ApplySettings(mode="review", enabled_adapters=[]),
    ))
    listener = socket.socket(fileno=int(sys.argv[2]))
    try:
        uvicorn.Server(uvicorn.Config(
            app, log_config=None, access_log=False, log_level="critical",
        )).run(sockets=[listener])
    finally:
        listener.close()
        engine.dispose()
""")


@dataclass
class LiveCLI:
    root: Path
    url: str
    env: dict

    def write_json(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def run(self, *args, token_file=None, exit_code=0):
        # Only a temporary filename appears in argv; credentials are never read
        # by this helper, placed in environment variables, or printed.
        result = subprocess.run(
            [str(INSTALLED_CLI), "--url", self.url, "--token-file",
             str(token_file if token_file is not None else self.root / ".session_token"),
             *map(str, args), "--json"],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15,
        )
        assert result.returncode == exit_code
        assert result.stderr == ""
        return json.loads(result.stdout)

    def add_job(self, **overrides):
        job = {
            "company": "Synthetic Phase Six Lab",
            "title": "Cybersecurity Intern",
            "location": "Dubai, UAE",
            "apply_url": "https://synthetic.invalid/internship",
            "description": "Paid internship; visa sponsorship provided.\n"
                           "Required: Python, Linux, Wireshark.\n"
                           "Training and mentorship provided.",
            "source": "synthetic-live-cli",
        }
        job.update(overrides)
        path = self.write_json("job intake with spaces.json", job)
        return self.run("jobs", "add", "--input", path)


@contextmanager
def running_backend(root, env):
    script = root / "temporary_server.py"
    script.write_text(SERVER_SOURCE, encoding="utf-8")
    # Pass a bound socket to uvicorn instead of racing another agent for a port.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        process = subprocess.Popen(
            [str(BACKEND_PYTHON), str(script), str(root), str(listener.fileno())],
            cwd=root,
            env={**env, "PYTHONPATH": str((REPOSITORY / "backend/src").resolve())},
            pass_fds=(listener.fileno(),),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 15
            with httpx.Client(timeout=0.25, trust_env=False) as client:
                while True:
                    if process.poll() is not None:
                        pytest.fail("Temporary backend exited before becoming ready")
                    try:
                        if client.get(url + "/health").json() == {"status": "ok"}:
                            break
                    except (httpx.HTTPError, ValueError):
                        pass
                    if time.monotonic() >= deadline:
                        pytest.fail("Temporary backend did not become ready")
                    time.sleep(0.025)
            yield LiveCLI(root, url, env)
        finally:
            # Also runs when startup, a CLI timeout, or a test assertion fails.
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.fixture
def live_cli(tmp_path):
    for executable in (BACKEND_PYTHON, INSTALLED_CLI):
        assert executable.is_file() and os.access(executable, os.X_OK), (
            f"Required installed executable missing: {executable}"
        )
    with TemporaryDirectory(prefix="live-cli-", dir=tmp_path) as directory:
        root = Path(directory).resolve()
        # Use a fresh HOME and a small environment, with no inherited tokens,
        # API keys, URLs, Python paths, or provider settings.
        env = {
            "HOME": str(root), "TMPDIR": str(root), "LANG": "C.UTF-8",
            "PATH": str(INSTALLED_CLI.parent) + os.pathsep + os.defpath,
            "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
        }
        with running_backend(root, env) as live:
            yield live
        # Inspect only the synthetic DB after the process has released it.
        with sqlite3.connect(root / "app.db") as database:
            assert database.execute("SELECT count(*) FROM ai_call").fetchone()[0] == 0
            assert database.execute(
                "SELECT count(*) FROM ai_task WHERE status != 'pending'"
            ).fetchone()[0] == 0
        assert not list(root.rglob("*.pdf"))
        assert not list(root.rglob("*.docx"))
    assert not root.exists()


def test_live_health_without_token(live_cli):
    missing = live_cli.root / "not-created-token"
    assert live_cli.run("health", token_file=missing) == {"status": "ok"}
    assert not missing.exists()


def test_live_cli_rejects_invalid_and_missing_auth(live_cli):
    wrong = live_cli.root / "wrong-token"
    wrong.write_text("synthetic-invalid-credential", encoding="utf-8")
    wrong.chmod(0o600)
    assert live_cli.run("jobs", "list", token_file=wrong, exit_code=1) == {
        "error": "Backend returned HTTP 403; inspect inputs or backend status."
    }
    error = live_cli.run(
        "tasks", "list", token_file=live_cli.root / "absent-token", exit_code=1,
    )
    assert error == {
        "error": "Cannot read a valid local session token; start the backend or set --token-file."
    }
    assert live_cli.run("jobs", "list") == []


def test_live_job_intake_dedup_filters_and_user_settings(live_cli):
    assert live_cli.run("jobs", "list") == []
    # This deliberately unpaid job proves intake loaded the temporary user's
    # paid_only=False setting rather than the backend's paid-only default.
    created = live_cli.add_job(description="Unpaid internship. Required: Python. Visa sponsorship provided.")
    assert created["created"] is True
    job = created["job"]
    assert job["filtered_reason"] is None
    assert job["match"]["eligibility"] == "eligible"
    assert job["status"] == "Evaluated"
    duplicate = live_cli.add_job(description="Unpaid internship. Required: Python. Visa sponsorship provided.")
    assert duplicate["created"] is False
    assert duplicate["job"]["id"] == job["id"]
    assert live_cli.run(
        "jobs", "list", "--company", "Phase Six", "--location", "Dubai",
        "--role", "Intern", "--status", "Evaluated", "--min-score", "1", "--limit", "1",
    ) == [job]
    assert live_cli.run("jobs", "list", "--company", "No Such Synthetic Company") == []
    assert live_cli.run("jobs", "list", "--offset", "1") == []
    settings = json.loads((live_cli.root / "settings.json").read_text())
    assert settings["matching"]["paid_only"] is False
    assert settings["application"]["mode"] == "review"


def test_live_evaluate_confirmed_facts_and_settings_json_path(live_cli):
    job_id = live_cli.add_job()["job"]["id"]
    settings_path = live_cli.write_json("matching settings with spaces.json", {
        "paid_only": True,
        "match_weights": {"required": 100, "role": 0, "location": 0, "eligibility": 0, "preferred": 0},
    })
    job = live_cli.run("match", "evaluate", job_id, "--settings", settings_path)
    assert job["match"]["matched"] == ["linux", "python"]
    assert job["match"]["missing"] == ["wireshark"]  # Present but unconfirmed.
    assert job["match"]["score"] == pytest.approx(66.67)
    assert job["match"]["ai_adjust"] == 0
    assert job["match"]["breakdown"]["weights"]["required"] == 100
    assert live_cli.run("jobs", "list")[0]["match"] == job["match"]
    assert live_cli.run("tasks", "list") == []


def test_live_json_input_and_backend_validation_errors(live_cli):
    path = live_cli.root / "invalid input with spaces.json"
    for contents in ("{broken", "[]", "null"):
        path.write_text(contents, encoding="utf-8")
        error = live_cli.run("jobs", "add", "--input", path, exit_code=1)
        assert set(error) == {"error"}
        assert "HTTP" not in error["error"]  # CLI rejects before sending.
    live_cli.write_json(path.name, {"company": "Synthetic Only"})
    assert live_cli.run("jobs", "add", "--input", path, exit_code=1) == {
        "error": "Backend returned HTTP 422; inspect inputs or backend status."
    }
    assert live_cli.run("match", "evaluate", 999999, exit_code=1) == {
        "error": "Backend returned HTTP 404; inspect inputs or backend status."
    }
    assert live_cli.run("jobs", "list") == []
    assert live_cli.run("tasks", "list") == []


def test_live_generation_stays_pending_and_task_queue_is_readable(live_cli):
    job_id = live_cli.add_job()["job"]["id"]
    assert live_cli.run("tasks", "list") == []
    queued = live_cli.run("docs", "generate", job_id, "--kind", "cv")
    assert queued["queued"] is True
    assert queued["task_id"] > 0 and queued["document_id"] > 0
    tasks = live_cli.run("tasks", "list", "--status", "pending")
    assert len(tasks) == 1
    task = tasks[0]
    assert task["id"] == queued["task_id"]
    assert task["task"] == "tailor_cv"
    assert task["schema"]["type"] == "object"
    assert "properties" in task["schema"]
    assert "Python" in task["prompt"]
    assert "Wireshark" not in task["prompt"].split('source="job"')[0]
    assert live_cli.run("tasks", "list", "--status", "done") == []
    document = live_cli.run("docs", "get", queued["document_id"])
    assert document["status"] == "draft"
    assert document["downloads"] == {}
    assert live_cli.run("docs", "list", job_id) == [document]
    assert live_cli.run("tasks", "list") == tasks

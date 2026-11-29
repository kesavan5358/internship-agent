"""Tests for automation: cycle runner, lock handling, step execution, and report output."""
from datetime import datetime, timezone
import fcntl
import hashlib
import http.server
import json
from pathlib import Path
import signal
import threading

import pytest
from sqlmodel import Session, func, select

from internship_agent import (
    ai,
    application_preview,
    apply_runner,
    automation,
    discovery,
    documents,
    factcheck,
    matching,
    preparation,
)
from internship_agent.automation import CycleReport, run_cycle
from internship_agent.db import init_db, make_engine, utcnow
from internship_agent.models import AITask, Application, Document, Job, Match, ProfileFact
from internship_agent.settings import ApplySettings, Settings, save_settings
from internship_agent.tracker import Status, create_application, transition

FIXTURES_FORMS_DIR = Path(__file__).parent / "fixtures" / "forms"


class FormRequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FIXTURES_FORMS_DIR), **kwargs)

    def do_POST(self):
        if self.path == "/submit":
            length = int(self.headers.get("content-length", 0))
            body = self.rfile.read(length)
            self.server.received_posts.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body><h1>Application received</h1><p>Thank you for applying!</p></body></html>")
        else:
            self.send_error(404)

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def form_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FormRequestHandler)
    server.received_posts = []
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://{host}:{port}", server
    server.shutdown()
    server.server_close()


def setup_candidate_profile(session: Session):
    facts = [
        ProfileFact(kind="skill", text="python", confirmed_at=utcnow()),
        ProfileFact(kind="skill", text="burp suite", confirmed_at=utcnow()),
        ProfileFact(kind="skill", text="cybersecurity", confirmed_at=utcnow()),
        ProfileFact(
            kind="contact",
            text="name: Alice Smith",
            data_json=json.dumps({"field": "name", "value": "Alice Smith"}),
            confirmed_at=utcnow(),
        ),
        ProfileFact(
            kind="contact",
            text="email: alice@example.com",
            data_json=json.dumps({"field": "email", "value": "alice@example.com"}),
            confirmed_at=utcnow(),
        ),
        ProfileFact(
            kind="contact",
            text="phone: +971501234567",
            data_json=json.dumps({"field": "phone", "value": "+971501234567"}),
            confirmed_at=utcnow(),
        ),
        ProfileFact(
            kind="contact",
            text="location: Dubai, UAE",
            data_json=json.dumps({"field": "location", "value": "Dubai, UAE"}),
            confirmed_at=utcnow(),
        ),
    ]
    session.add_all(facts)
    session.commit()
    project = ProfileFact(kind="project", text="SOC Lab", confirmed_at=utcnow())
    session.add(project)
    session.commit()
    bullet = ProfileFact(
        kind="project_bullet",
        text="Analyzed logs using Python and Burp Suite",
        data_json=json.dumps({"project_id": project.id}),
        confirmed_at=utcnow(),
    )
    session.add(bullet)
    session.commit()

    from internship_agent.models import VerifiedAnswer

    ans1 = VerifiedAnswer(
        key="question_901",
        question_pattern="Are you legally authorized to work in the UAE?",
        answer="Yes",
    )
    ans2 = VerifiedAnswer(
        key="question_902",
        question_pattern="Why do you want this internship?",
        answer="Excited to contribute to cybersecurity projects",
    )
    session.add_all([ans1, ans2])
    session.commit()


def make_fake_generate_document(root_dir: Path):
    def fake_generate_document(session: Session, job: Job, kind: str, root: Path, providers=None):
        root = Path(root)
        doc_dir = root / "documents"
        doc_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        pdf_file = doc_dir / f"job{job.id}_{kind}.pdf"
        pdf_file.write_bytes(b"%PDF-1.4 fake pdf")
        sha = hashlib.sha256(b"%PDF-1.4 fake pdf").hexdigest()

        version = (
            session.exec(
                select(func.max(Document.version))
                .where(Document.job_id == job.id, Document.kind == kind)
            ).one()
            or 0
        ) + 1

        doc = Document(
            job_id=job.id,
            kind=kind,
            version=version,
            pdf_path=str(pdf_file.relative_to(root)),
            docx_path=str(pdf_file.relative_to(root)),
            sha256=sha,
            status="ready",
            factcheck_json=json.dumps({
                "snapshot": factcheck.snapshot(session, job),
                "passed": True,
                "issues": [],
            }),
        )
        session.add(doc)
        session.commit()
        session.refresh(doc)
        documents._advance(session, doc)
        return doc

    return fake_generate_document


class FakeFetcher:
    def __init__(self, mapping=None, failing_tokens=None):
        self.mapping = mapping or {}
        self.failing_tokens = failing_tokens or set()
        self.errors = []

    def get_json(self, url):
        for token in self.failing_tokens:
            if token in url:
                raise discovery.DiscoveryError(f"Network error fetching token {token}")
        for token, payload in self.mapping.items():
            if token in url:
                return payload
        return {"jobs": []}

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


# 1 a full cycle on fake sources creates jobs, evaluates them, generates cv + cover for eligible ones,
# prepares previews, and submits NOTHING (runner gets no approved apps; assert no POST).
def test_1_full_cycle_on_fake_sources_creates_and_prepares_submits_nothing(
    engine, session, tmp_path, form_server, monkeypatch
):
    server_url, server = form_server
    server.received_posts.clear()

    setup_candidate_profile(session)

    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    settings = Settings(
        application=ApplySettings(
            mode="review",
            auto_min_score=60.0,
            enabled_adapters=["greenhouse"],
            paused=False,
        )
    )
    save_settings(settings_path, settings)

    sources_path.write_text(
        '[[sources]]\nname = "gh_test"\nprovider = "greenhouse"\ntoken = "test_tok"\nenabled = true\n'
    )

    postings = {
        "jobs": [
            {
                "id": 101,
                "title": "Cybersecurity Intern",
                "location": {"name": "Dubai, UAE"},
                "content": "Paid internship with salary. Visa sponsorship available. SOC cybersecurity intern in Dubai. Required: Python, Burp Suite.",
                "absolute_url": f"{server_url}/greenhouse.html?id=101",
            }
        ]
    }
    fetcher = FakeFetcher(mapping={"test_tok": postings})

    monkeypatch.setattr(documents, "generate_document", make_fake_generate_document(root))

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: fetcher,
    )

    assert report.errors == []
    assert report.scanned == 1
    assert report.new_jobs == 1
    assert report.evaluated == 1
    assert report.eligible == 1
    assert report.docs_generated == 2
    assert report.prepared == 1
    assert report.prepare_blocked == 0
    assert report.submitted == 0
    assert report.needs_you == 0

    # Ensure no POST was made to the form server
    assert server.received_posts == []

    # Check app state in DB
    app = session.exec(select(Application)).first()
    assert app is not None
    assert app.status == Status.READY_FOR_REVIEW
    preview = application_preview.latest_preview(session, app.id)
    assert preview is not None
    assert preview.adapter == "greenhouse"


# 2 max_new_docs respected; ineligible and low-score jobs get no documents.
def test_2_max_new_docs_respected_and_ineligible_jobs_filtered(
    engine, session, tmp_path, form_server, monkeypatch
):
    server_url, _ = form_server
    setup_candidate_profile(session)

    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    settings = Settings(
        application=ApplySettings(
            mode="review",
            auto_min_score=60.0,
            enabled_adapters=["greenhouse"],
            paused=False,
        )
    )
    save_settings(settings_path, settings)

    sources_path.write_text(
        '[[sources]]\nname = "gh_test"\nprovider = "greenhouse"\ntoken = "tok_multi"\nenabled = true\n'
    )

    postings = {
        "jobs": [
            {
                "id": 201,
                "title": "Cybersecurity Intern",
                "location": {"name": "Dubai, UAE"},
                "content": "Paid internship with salary. Visa sponsorship available. SOC cybersecurity intern in Dubai. Required: Python, Burp Suite.",
                "absolute_url": f"{server_url}/greenhouse.html?id=201",
            },
            {
                "id": 202,
                "title": "SOC Analyst Intern",
                "location": {"name": "Dubai, UAE"},
                "content": "Paid internship with salary. Visa sponsorship available. SOC cybersecurity intern in Dubai. Required: Python, Burp Suite, Splunk, Wireshark, Nmap, Linux.",
                "absolute_url": f"{server_url}/greenhouse.html?id=202",
            },
            {
                "id": 203,
                "title": "Information Security Intern",
                "location": {"name": "London, UK"},
                "content": "Only UK citizens. Must have UK work rights.",
                "absolute_url": f"{server_url}/greenhouse.html?id=203",
            },
            {
                "id": 204,
                "title": "Marketing Associate",
                "location": {"name": "Dubai, UAE"},
                "content": "Marketing and sales associate. No tech skills.",
                "absolute_url": f"{server_url}/greenhouse.html?id=204",
            },
        ]
    }
    fetcher = FakeFetcher(mapping={"tok_multi": postings})

    generated_doc_kinds = []

    def mock_gen(sess, job, kind, root_dir, providers=None):
        generated_doc_kinds.append((job.id, kind))
        return make_fake_generate_document(root_dir)(sess, job, kind, root_dir, providers)

    monkeypatch.setattr(documents, "generate_document", mock_gen)

    # Set max_new_docs to 2 (meaning exactly 1 job will get CV + cover letter = 2 documents)
    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: fetcher,
        max_new_docs=2,
    )

    assert report.scanned == 4
    assert report.new_jobs == 4
    assert report.evaluated == 4
    assert report.eligible == 2  # Jobs 201 and 202
    assert report.docs_generated == 2

    # Job 201 got documents; Job 202 was skipped because max_new_docs was hit; Jobs 203 and 204 are ineligible/low score
    first_job = session.exec(select(Job).where(Job.source_id == "201")).first()
    assert first_job is not None
    assert len(generated_doc_kinds) == 2
    assert all(job_id == first_job.id for job_id, _ in generated_doc_kinds)


# 3 an approved application is submitted through the injected runner; paused=True means the runner is not called.
def test_3_approved_app_submitted_and_paused_skips_runner(engine, session, tmp_path):
    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    sources_path.write_text('[[sources]]\nname = "gh"\nprovider = "greenhouse"\ntoken = "empty"\nenabled = true\n')

    # Case A: paused=False -> runner is called
    settings = Settings(
        application=ApplySettings(
            mode="review",
            paused=False,
        )
    )
    save_settings(settings_path, settings)

    runner_calls = []

    def mock_runner(eng, root=None, settings_path=None):
        runner_calls.append((root, settings_path))
        return [apply_runner.RunResult(application_id=42, outcome="submitted", reason="submitted")]

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: FakeFetcher(),
        runner=mock_runner,
    )

    assert len(runner_calls) == 1
    assert report.submitted == 1
    assert report.needs_you == 0

    # Case B: paused=True -> runner is NOT called
    settings.application.paused = True
    save_settings(settings_path, settings)
    runner_calls.clear()

    report_paused = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: FakeFetcher(),
        runner=mock_runner,
    )

    assert len(runner_calls) == 0
    assert report_paused.submitted == 0


# 4 one failing source does not stop the cycle; its error is in the report.
def test_4_failing_source_does_not_stop_cycle(engine, session, tmp_path, form_server, monkeypatch):
    server_url, _ = form_server
    setup_candidate_profile(session)

    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    settings = Settings()
    save_settings(settings_path, settings)

    sources_path.write_text(
        '[[sources]]\nname = "broken_src"\nprovider = "greenhouse"\ntoken = "broken_tok"\nenabled = true\n'
        '[[sources]]\nname = "working_src"\nprovider = "greenhouse"\ntoken = "working_tok"\nenabled = true\n'
    )

    postings = {
        "jobs": [
            {
                "id": 401,
                "title": "Cybersecurity Intern",
                "location": {"name": "Dubai, UAE"},
                "content": "Paid internship with salary. Visa sponsorship available. Required: Python, Burp Suite.",
                "absolute_url": f"{server_url}/greenhouse.html?id=401",
            }
        ]
    }
    fetcher = FakeFetcher(
        mapping={"working_tok": postings},
        failing_tokens={"broken_tok"},
    )

    monkeypatch.setattr(documents, "generate_document", make_fake_generate_document(root))

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: fetcher,
    )

    # Broken source recorded in errors
    assert any("broken_src" in err or "broken_tok" in err for err in report.errors)
    # Working source succeeded
    assert report.new_jobs == 1
    assert report.evaluated == 1


# 5 lock held -> report errors ["busy"], nothing else runs.
def test_5_lock_held_returns_busy_and_does_nothing(engine, session, tmp_path):
    root = tmp_path / "documents"
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    save_settings(settings_path, Settings())
    sources_path.write_text('[[sources]]\nname = "s"\nprovider = "greenhouse"\ntoken = "tok"\nenabled = true\n')

    lock_file = open(root / ".autopilot.lock", "w")
    fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    try:
        report = run_cycle(
            engine,
            root=root,
            settings_path=settings_path,
            sources_path=sources_path,
            fetcher_factory=lambda: FakeFetcher(),
        )

        assert report.errors == ["busy"]
        assert report.scanned == 0
        assert report.new_jobs == 0
        assert report.docs_generated == 0
        assert report.submitted == 0
    finally:
        fcntl.flock(lock_file, fcntl.LOCK_UN)
        lock_file.close()


# 6 report JSON file written under root/autopilot.
def test_6_report_json_file_written_under_root_autopilot(engine, session, tmp_path):
    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    save_settings(settings_path, Settings())
    sources_path.write_text('[[sources]]\nname = "s"\nprovider = "greenhouse"\ntoken = "tok"\nenabled = true\n')

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: FakeFetcher(),
    )

    autopilot_dir = root / "autopilot"
    assert autopilot_dir.exists()
    json_files = list(autopilot_dir.glob("*.json"))
    assert len(json_files) == 1

    payload = json.loads(json_files[0].read_text())
    assert payload["started_at"] == report.started_at
    assert payload["finished_at"] == report.finished_at
    assert payload["scanned"] == report.scanned
    assert payload["new_jobs"] == report.new_jobs
    assert payload["errors"] == report.errors


# Test CLI invocation of automation
def test_automation_main_compact_json(tmp_path, monkeypatch, capsys):
    test_db = tmp_path / "app.db"
    test_engine = make_engine(f"sqlite:///{test_db}")
    init_db(test_engine)

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings_path = data_dir / "settings.json"
    save_settings(settings_path, Settings())

    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    sources_path = config_dir / "sources.toml"
    sources_path.write_text('[[sources]]\nname = "s"\nprovider = "greenhouse"\ntoken = "tok"\nenabled = true\n')

    monkeypatch.setattr(automation, "make_engine", lambda url: test_engine)
    monkeypatch.setattr(automation, "prepare_data_dir", lambda p: data_dir)
    monkeypatch.setattr(
        automation,
        "run_cycle",
        lambda *args, **kwargs: CycleReport(
            started_at="2026-11-27T12:00:00",
            finished_at="2026-11-27T12:00:01",
            scanned=1,
            new_jobs=1,
        ),
    )

    automation.main(["--once"])
    captured = capsys.readouterr()
    line = captured.out.strip()
    data = json.loads(line)
    assert data["started_at"] == "2026-11-27T12:00:00"
    assert data["scanned"] == 1
    assert data["new_jobs"] == 1


# 7 queued results count toward max_new_docs.
def test_queued_results_count_toward_max_new_docs(
    engine, session, tmp_path, form_server, monkeypatch
):
    server_url, _ = form_server
    setup_candidate_profile(session)

    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    settings = Settings(
        application=ApplySettings(
            mode="review",
            auto_min_score=60.0,
            enabled_adapters=["greenhouse"],
            paused=False,
        )
    )
    save_settings(settings_path, settings)

    sources_path.write_text(
        '[[sources]]\nname = "gh_test"\nprovider = "greenhouse"\ntoken = "tok_queued"\nenabled = true\n'
    )

    postings = {
        "jobs": [
            {
                "id": 701,
                "title": "Cybersecurity Intern",
                "location": {"name": "Dubai, UAE"},
                "content": "Paid internship with salary. Visa sponsorship available. SOC cybersecurity intern in Dubai. Required: Python, Burp Suite.",
                "absolute_url": f"{server_url}/greenhouse.html?id=701",
            },
            {
                "id": 702,
                "title": "SOC Analyst Intern",
                "location": {"name": "Dubai, UAE"},
                "content": "Paid internship with salary. Visa sponsorship available. SOC cybersecurity intern in Dubai. Required: Python, Burp Suite, Splunk, Wireshark, Nmap, Linux.",
                "absolute_url": f"{server_url}/greenhouse.html?id=702",
            },
        ]
    }
    fetcher = FakeFetcher(mapping={"tok_queued": postings})

    call_count = 0

    def mock_gen_queued(sess, job, kind, root_dir, providers=None):
        nonlocal call_count
        call_count += 1
        raise ai.AIQueued(call_count)

    monkeypatch.setattr(documents, "generate_document", mock_gen_queued)

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: fetcher,
        max_new_docs=2,
    )

    assert call_count == 2
    assert report.docs_queued == 2
    assert report.docs_generated == 0
    assert report.docs_failed == 0


# 8 failed generation counts toward max_new_docs and cycle continues.
def test_failed_generation_counts_and_cycle_continues(
    engine, session, tmp_path, form_server, monkeypatch
):
    server_url, _ = form_server
    setup_candidate_profile(session)

    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    settings = Settings(
        application=ApplySettings(
            mode="review",
            auto_min_score=60.0,
            enabled_adapters=["greenhouse"],
            paused=False,
        )
    )
    save_settings(settings_path, settings)

    sources_path.write_text(
        '[[sources]]\nname = "gh_test"\nprovider = "greenhouse"\ntoken = "tok_fail"\nenabled = true\n'
    )

    postings = {
        "jobs": [
            {
                "id": 801,
                "title": "Cybersecurity Intern",
                "location": {"name": "Dubai, UAE"},
                "content": "Paid internship with salary. Visa sponsorship available. SOC cybersecurity intern in Dubai. Required: Python, Burp Suite.",
                "absolute_url": f"{server_url}/greenhouse.html?id=801",
            },
        ]
    }
    fetcher = FakeFetcher(mapping={"tok_fail": postings})

    calls = []
    fake_gen = make_fake_generate_document(root)

    def mock_gen_flaky(sess, job, kind, root_dir, providers=None):
        calls.append((job.id, kind))
        if kind == "cv":
            raise documents.DocumentError("CV generation failed intentionally")
        return fake_gen(sess, job, kind, root_dir, providers)

    monkeypatch.setattr(documents, "generate_document", mock_gen_flaky)

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: fetcher,
        max_new_docs=3,
    )

    assert len(calls) == 2
    first_job = session.exec(select(Job)).first()
    assert calls == [(first_job.id, "cv"), (first_job.id, "cover_letter")]
    assert report.docs_failed == 1
    assert report.docs_generated == 1
    assert any("document_cv:" in err and "CV generation failed intentionally" in err for err in report.errors)


# 9 prepare() exception is recorded in errors and cycle continues to submit.
def test_prepare_exception_recorded_in_errors_and_cycle_continues_to_submit(
    engine, session, tmp_path
):
    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    settings = Settings(
        application=ApplySettings(
            mode="review",
            paused=False,
        )
    )
    save_settings(settings_path, settings)

    sources_path.write_text(
        '[[sources]]\nname = "gh"\nprovider = "greenhouse"\ntoken = "empty"\nenabled = true\n'
    )

    job = Job(
        fingerprint="fp_prep_fail",
        title="Security Engineer Intern",
        company="SecCorp",
        location="Dubai",
        apply_url="http://127.0.0.1/prep",
        source="manual",
    )
    session.add(job)
    session.commit()
    app = create_application(session, job)
    transition(session, app, Status.EVALUATED, "system", "eval")
    transition(session, app, Status.CV_PREPARED, "system", "cv")
    transition(session, app, Status.READY_FOR_REVIEW, "system", "ready")
    session.commit()

    def mock_prepare(sess, application, root=None, providers=None):
        raise application_preview.PreviewError("Mock prepare error occurred")

    runner_called = []

    def mock_runner(eng, root=None, settings_path=None):
        runner_called.append(True)
        return [apply_runner.RunResult(application_id=app.id, outcome="submitted", reason="submitted")]

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: FakeFetcher(),
        prepare=mock_prepare,
        runner=mock_runner,
    )

    assert report.prepared == 0
    assert any(f"prepare:{app.id}: Mock prepare error occurred" in err for err in report.errors)
    assert len(runner_called) == 1
    assert report.submitted == 1


# 10 pending AI task from earlier cycle is skipped and not queued again.
def test_pending_ai_task_skipped_and_not_requeued(engine, session, tmp_path, monkeypatch):
    setup_candidate_profile(session)

    root = tmp_path / "documents"
    settings_path = tmp_path / "settings.json"
    sources_path = tmp_path / "sources.toml"

    settings = Settings(
        application=ApplySettings(
            mode="review",
            auto_min_score=60.0,
            enabled_adapters=["greenhouse"],
            paused=False,
        )
    )
    save_settings(settings_path, settings)

    sources_path.write_text(
        '[[sources]]\nname = "gh"\nprovider = "greenhouse"\ntoken = "empty"\nenabled = true\n'
    )

    job = Job(
        fingerprint="fp_pending_task",
        title="Cybersecurity Intern",
        company="Corp",
        location="Dubai, UAE",
        description="Required: Python, Burp Suite.",
        apply_url="http://127.0.0.1/pending",
        source="manual",
    )
    session.add(job)
    session.commit()

    app = create_application(session, job)
    transition(session, app, Status.EVALUATED, "system", "eval")
    match_obj = Match(
        job_id=job.id,
        score=95.0,
        eligibility="eligible",
        det_score=95.0,
    )
    session.add(match_obj)

    # Insert a pending AITask for cv
    pending_task = AITask(
        task="tailor_cv",
        status="pending",
        input_json=json.dumps({"context": {"job_id": job.id, "kind": "cv"}}),
    )
    session.add(pending_task)
    session.commit()

    attempted_kinds = []
    fake_gen = make_fake_generate_document(root)

    def mock_gen(sess, j, kind, root_dir, providers=None):
        attempted_kinds.append(kind)
        return fake_gen(sess, j, kind, root_dir, providers)

    monkeypatch.setattr(documents, "generate_document", mock_gen)

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: FakeFetcher(),
        max_new_docs=5,
    )

    # cv had a pending task so it must NOT have been attempted!
    assert "cv" not in attempted_kinds
    # cover_letter had no pending task and was attempted
    assert "cover_letter" in attempted_kinds
    assert report.docs_generated == 1

    # Now verify that a pending task referencing Document.id also skips generation
    attempted_kinds.clear()
    doc_failed = Document(
        job_id=job.id,
        kind="cover_letter",
        version=2,
        status="failed",
    )
    session.add(doc_failed)
    session.commit()
    pending_judge = AITask(
        task="factcheck_judge",
        status="pending",
        input_json=json.dumps({"context": {"document_id": doc_failed.id}}),
    )
    session.add(pending_judge)
    session.commit()

    report2 = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        fetcher_factory=lambda: FakeFetcher(),
        max_new_docs=5,
    )
    # Both cv (by job_id) and cover_letter (by document_id) are pending, neither is attempted
    assert attempted_kinds == []
    assert report2.docs_generated == 0



def test_sigterm_handler_exits_immediately_when_idle():
    apply_runner._stop.clear()
    apply_runner.submit_in_progress.clear()
    try:
        with pytest.raises(SystemExit) as exc:
            automation.sigterm_handler(signal.SIGTERM, None)
        assert exc.value.code == 143
        assert apply_runner._stop.is_set()
    finally:
        apply_runner._stop.clear()
        apply_runner.submit_in_progress.clear()


def test_sigterm_handler_lets_current_submit_finish_when_submit_in_progress():
    apply_runner._stop.clear()
    apply_runner.submit_in_progress.set()
    try:
        assert automation.sigterm_handler(signal.SIGTERM, None) is None
        assert apply_runner._stop.is_set()
    finally:
        apply_runner._stop.clear()
        apply_runner.submit_in_progress.clear()


# The claim/click flag must be cleared again once run_pending returns from a real submit,
# so a later idle SIGTERM still exits promptly.
def test_run_pending_clears_submit_in_progress_after_submit(engine, session, tmp_path, make_job):
    pdf_rel = "documents/cv-flag.pdf"
    pdf_bytes = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\nxref\n0 2\ntrailer<</Size 2/Root 1 0 R>>\nstartxref\n50\n%%EOF\n"
    pdf_path = tmp_path / pdf_rel
    pdf_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    pdf_path.write_bytes(pdf_bytes)
    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()

    job = make_job(source="greenhouse", apply_url="http://127.0.0.1:9/greenhouse.html")
    app = create_application(session, job)
    for to in (Status.EVALUATED, Status.CV_PREPARED, Status.READY_FOR_REVIEW):
        transition(session, app, to, actor="system")
    doc = Document(job_id=job.id, kind="cv", sha256=pdf_sha, status="ready", pdf_path=pdf_rel)
    session.add(doc)
    session.commit()
    session.refresh(doc)
    app.cv_doc_id = doc.id
    session.add(app)
    session.commit()
    session.refresh(app)

    payload = {
        "adapter": "greenhouse",
        "apply_url": job.apply_url,
        "fields": [
            {"key": "first_name", "label": "First Name", "required": False, "value": "Alice", "source": "fact"},
            {"key": "resume", "label": "Resume/CV", "required": True, "value": f"document:{doc.id}", "source": "fact"},
        ],
        "files": [{"field": "resume", "kind": "cv", "document_id": doc.id, "sha256": pdf_sha}],
    }
    preview = application_preview.save_preview(session, app, payload)
    application_preview.approve(session, app, preview.payload_sha256)

    def fake_submit(form_url, fields, files, receipt_to, before_submit):
        assert before_submit() is True
        receipt = Path(receipt_to)
        receipt.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt.write_bytes(b"receipt")
        return apply_runner.SubmitOutcome("submitted", None, receipt)

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    apply_runner.submit_in_progress.clear()
    try:
        results = apply_runner.run_pending(
            engine, root=tmp_path, settings_path=settings_path, browser_submit=fake_submit
        )
        assert [r.outcome for r in results] == ["submitted"]
        assert not apply_runner.submit_in_progress.is_set()
    finally:
        apply_runner.submit_in_progress.clear()


def test_shared_discovery_lock_blocks_scheduler(engine, tmp_path):
    settings_path = tmp_path / 'settings.json'
    sources_path = tmp_path / 'sources.toml'
    sources_path.write_text('')
    save_settings(settings_path, Settings())
    with discovery.discovery_lock(settings_path):
        report = run_cycle(engine, root=tmp_path / 'documents', settings_path=settings_path,
            sources_path=sources_path, fetcher_factory=lambda: pytest.fail('Must not fetch while HTTP owns lock'),
            runner=lambda *a, **kw: pytest.fail('Must not submit'))
    assert report.errors == ['discovery busy']
    assert report.new_jobs == report.evaluated == 0


def test_scheduler_evaluation_failure_rolls_back_and_retries(engine, tmp_path, monkeypatch):
    settings_path = tmp_path / 'settings.json'
    sources_path = tmp_path / 'sources.toml'
    sources_path.write_text('[[sources]]\nname="Example"\nprovider="greenhouse"\ntoken="example"\n')
    settings = Settings()
    settings.application.paused = True
    save_settings(settings_path, settings)
    payload = {'jobs': [dict(id=i, title=f'Cybersecurity Intern {i}', location={'name': 'Dubai'},
        absolute_url=f'https://example.com/{i}', content='Paid role. Visa sponsorship available.') for i in (1, 2)]}
    original = matching.evaluate_job
    def fail_first(session, job, **kwargs):
        if job.source_id == '1':
            # A failed flush poisons the session until rollback.
            session.add(Job(company=None, title='bad', location='Dubai', apply_url='https://example.com/bad', fingerprint='bad'))
            session.flush()
        return original(session, job, **kwargs)
    monkeypatch.setattr(matching, 'evaluate_job', fail_first)
    args = dict(root=tmp_path / 'documents', settings_path=settings_path, sources_path=sources_path,
        fetcher_factory=lambda: FakeFetcher({'example': payload}), max_new_docs=0)
    first = run_cycle(engine, **args)
    assert first.evaluated == 1 and first.errors
    monkeypatch.setattr(matching, 'evaluate_job', original)
    second = run_cycle(engine, **args)
    assert second.new_jobs == 0 and second.evaluated == 1 and not second.errors
    with Session(engine) as session:
        assert [m.eligibility for m in session.exec(select(Match)).all()] == ['eligible', 'eligible']

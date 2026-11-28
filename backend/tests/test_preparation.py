"""Tests for form preparation, browser snapshots, field mapping, and preview generation."""
import http.server
import json
from pathlib import Path
import threading

from fastapi.testclient import TestClient
import pytest

from internship_agent.ai import FakeProvider
from internship_agent.application_preview import latest_preview
from internship_agent.browser_forms import ADAPTERS, FormSnapshot
from internship_agent.db import utcnow
from internship_agent.main import create_app
from internship_agent.models import Application, Document, ProfileFact, VerifiedAnswer
from internship_agent.preparation import prepare_application
from internship_agent.tracker import Status, create_application, transition

TOKEN = "test-token"
TO_REVIEW = [Status.EVALUATED, Status.CV_PREPARED, Status.READY_FOR_REVIEW]
FIXTURES_FORMS_DIR = Path(__file__).parent / "fixtures" / "forms"


class FormRequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FIXTURES_FORMS_DIR), **kwargs)

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def form_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FormRequestHandler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://{host}:{port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def client(engine, tmp_path):
    app = create_app(engine, TOKEN)
    app.state.document_root = tmp_path / "documents"
    app.state.document_root.mkdir(parents=True, exist_ok=True)
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})


def make_ready_app_with_docs(session, make_job, *, source="greenhouse", apply_url=None):
    job = make_job(source=source, apply_url=apply_url or "https://boards.greenhouse.io/test/1")
    app = create_application(session, job)
    for to in TO_REVIEW:
        transition(session, app, to, actor="system")
    cv_doc = Document(
        job_id=job.id,
        kind="cv",
        sha256="sha256_cv_test_val",
        status="ready",
    )
    cover_doc = Document(
        job_id=job.id,
        kind="cover_letter",
        sha256="sha256_cover_test_val",
        status="ready",
    )
    session.add(cv_doc)
    session.add(cover_doc)
    session.commit()
    app.cv_doc_id = cv_doc.id
    app.cover_doc_id = cover_doc.id
    session.add(app)
    session.commit()
    session.refresh(app)
    return app, job, cv_doc, cover_doc


# 1 each of the 4 fixtures: preview adapter matches, field keys equal the expected set, required flags right, resume field maps to document:<cv id>, files has the cv sha256
def test_1_each_of_4_fixtures(session, make_job, tmp_path, form_server):
    fixtures_info = [
        (
            "greenhouse",
            f"{form_server}/greenhouse.html",
            {"first_name", "last_name", "email", "phone", "resume", "cover_letter", "question_901", "question_902"},
            {"phone": True, "resume": True, "question_901": True, "question_902": True, "first_name": False},
            "resume",
        ),
        (
            "lever",
            f"{form_server}/lever.html",
            {"name", "email", "phone", "org", "urls[LinkedIn]", "resume", "comments"},
            {"resume": True, "name": False, "email": False},
            "resume",
        ),
        (
            "ashby",
            f"{form_server}/ashby.html",
            {"_systemfield_name", "_systemfield_email", "_systemfield_resume", "visa"},
            {"_systemfield_resume": True, "visa": True, "_systemfield_name": False},
            "_systemfield_resume",
        ),
        (
            "smartrecruiters",
            f"{form_server}/smartrecruiters.html",
            {"firstName", "lastName", "email", "phoneNumber", "resume", "consent"},
            {"consent": True, "firstName": False},
            "resume",
        ),
    ]

    for adapter_name, form_url, expected_keys, expected_req, resume_key in fixtures_info:
        app, job, cv_doc, cover_doc = make_ready_app_with_docs(
            session, make_job, source=adapter_name, apply_url=form_url
        )
        prev = prepare_application(session, app, root=tmp_path / "docs", providers=None)
        assert prev.adapter == adapter_name
        payload = json.loads(prev.payload_json)

        actual_keys = {f["key"] for f in payload["fields"]}
        assert actual_keys == expected_keys, f"Mismatch in keys for {adapter_name}"

        req_map = {f["key"]: f["required"] for f in payload["fields"]}
        for k, req in expected_req.items():
            assert req_map[k] == req, f"Required flag mismatch for {adapter_name} key {k}"

        resume_field = next(f for f in payload["fields"] if f["key"] == resume_key)
        assert resume_field["value"] == f"document:{cv_doc.id}"

        assert any(
            f["field"] == resume_key and f["document_id"] == cv_doc.id and f["sha256"] == cv_doc.sha256
            for f in payload["files"]
        ), f"Missing cv file metadata in files for {adapter_name}"


# 2 contact facts map: email field value == confirmed email fact, source "fact"
def test_2_contact_facts_map(session, make_job, tmp_path, form_server):
    fact = ProfileFact(
        kind="contact",
        text="email: candidate@example.com",
        data_json=json.dumps({"field": "email", "value": "candidate@example.com"}),
        confirmed_at=utcnow(),
    )
    session.add(fact)
    session.commit()

    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="greenhouse", apply_url=f"{form_server}/greenhouse.html"
    )
    prev = prepare_application(session, app, root=tmp_path / "docs", providers=None)
    payload = json.loads(prev.payload_json)
    email_field = next(f for f in payload["fields"] if f["key"] == "email")
    assert email_field["value"] == "candidate@example.com"
    assert email_field["source"] == "fact"


# 3 VerifiedAnswer key "question_901" answer "Yes" maps with source "answer"
def test_3_verified_answer_maps(session, make_job, tmp_path, form_server):
    ans = VerifiedAnswer(
        key="question_901",
        question_pattern="Are you legally authorized to work in the UAE?",
        answer="Yes",
    )
    session.add(ans)
    session.commit()

    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="greenhouse", apply_url=f"{form_server}/greenhouse.html"
    )
    prev = prepare_application(session, app, root=tmp_path / "docs", providers=None)
    payload = json.loads(prev.payload_json)
    q901_field = next(f for f in payload["fields"] if f["key"] == "question_901")
    assert q901_field["value"] == "Yes"
    assert q901_field["source"] == "answer"


# 4 with FakeProvider returning {"answer": "I want to learn SOC work"} the required textarea gets that value and source "ai_draft"
def test_4_fake_provider_draft_answer(session, make_job, tmp_path, form_server):
    contact = ProfileFact(
        kind="contact",
        text="name: Candidate Test",
        data_json=json.dumps({"field": "name", "value": "Candidate Test"}),
        confirmed_at=utcnow(),
    )
    ans = VerifiedAnswer(
        key="question_901",
        question_pattern="Are you legally authorized to work in the UAE?",
        answer="Yes",
    )
    session.add(contact)
    session.add(ans)
    session.commit()

    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="greenhouse", apply_url=f"{form_server}/greenhouse.html"
    )
    fake_prov = FakeProvider([{"answer": "I want to learn SOC work"}])
    prev = prepare_application(session, app, root=tmp_path / "docs", providers={"fake": fake_prov})
    payload = json.loads(prev.payload_json)
    q902_field = next(f for f in payload["fields"] if f["key"] == "question_902")
    assert q902_field["value"] == "I want to learn SOC work"
    assert q902_field["source"] == "ai_draft"


# 5 with providers={} the required textarea stays "" and preview blocker == "missing_answer"
def test_5_empty_providers_blocker_missing_answer(session, make_job, tmp_path, form_server):
    ans = VerifiedAnswer(
        key="question_901",
        question_pattern="Are you legally authorized to work in the UAE?",
        answer="Yes",
    )
    session.add(ans)
    session.commit()

    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="greenhouse", apply_url=f"{form_server}/greenhouse.html"
    )
    prev = prepare_application(session, app, root=tmp_path / "docs", providers={})
    payload = json.loads(prev.payload_json)
    q902_field = next(f for f in payload["fields"] if f["key"] == "question_902")
    assert q902_field["value"] == ""
    assert prev.blocker == "missing_answer"


# 6 captcha.html -> blocker "captcha"; login.html -> blocker "login"; both have a screenshot file on disk under root
def test_6_blocker_captcha_and_login(session, make_job, tmp_path, form_server):
    root = tmp_path / "docs"

    app1, job1, cv_doc1, cover_doc1 = make_ready_app_with_docs(
        session, make_job, source="greenhouse", apply_url=f"{form_server}/captcha.html"
    )
    prev1 = prepare_application(session, app1, root=root, providers=None)
    assert prev1.blocker == "captcha"
    assert prev1.screenshot_path is not None
    assert (root / prev1.screenshot_path).is_file()

    app2, job2, cv_doc2, cover_doc2 = make_ready_app_with_docs(
        session, make_job, source="greenhouse", apply_url=f"{form_server}/login.html"
    )
    prev2 = prepare_application(session, app2, root=root, providers=None)
    assert prev2.blocker == "login"
    assert prev2.screenshot_path is not None
    assert (root / prev2.screenshot_path).is_file()


# 7 unknown source + host -> adapter "manual", blocker "unsupported", no browser launched (inject a snapshot that raises)
def test_7_unknown_source_manual_unsupported(session, make_job, tmp_path):
    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="unknown_portal", apply_url="http://randomdomain.example.com/jobs/99"
    )

    def raising_snapshot(*args, **kwargs):
        raise RuntimeError("Browser snapshot should never be launched!")

    prev = prepare_application(session, app, root=tmp_path / "docs", providers=None, snapshot=raising_snapshot)
    assert prev.adapter == "manual"
    assert prev.blocker == "unsupported"


# 8 POST /api/review/{id}/prepare returns 200 with preview, and 409 for an app not in Ready for Review
def test_8_api_review_prepare(client, session, make_job, form_server):
    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="greenhouse", apply_url=f"{form_server}/greenhouse.html"
    )

    # 200 for ready app
    resp = client.post(f"/api/review/{app.id}/prepare")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["adapter"] == "greenhouse"
    assert isinstance(data["fields"], list)
    assert len(data["fields"]) > 0

    # 409 for app not in Ready for Review
    job_unready = make_job()
    app_unready = create_application(session, job_unready)  # Status.DISCOVERED
    resp_unready = client.post(f"/api/review/{app_unready.id}/prepare")
    assert resp_unready.status_code == 409


# 9 adapter form_url: lever appends /apply once, ashby appends /application once
def test_9_adapter_form_url():
    lever = ADAPTERS["lever"]
    ashby = ADAPTERS["ashby"]

    assert lever.form_url("https://jobs.lever.co/company/123") == "https://jobs.lever.co/company/123/apply"
    assert lever.form_url("https://jobs.lever.co/company/123/apply") == "https://jobs.lever.co/company/123/apply"

    assert ashby.form_url("https://jobs.ashbyhq.com/company/123") == "https://jobs.ashbyhq.com/company/123/application"
    assert ashby.form_url("https://jobs.ashbyhq.com/company/123/application") == "https://jobs.ashbyhq.com/company/123/application"


# 10 preparation uses resolved url from board job
def test_10_preparation_uses_resolved_board_url(session, make_job, tmp_path):
    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/999888"
    )
    resolved_target = "https://boards.greenhouse.io/acme/jobs/999888"

    def fake_resolver(url):
        assert url == "https://www.linkedin.com/jobs/view/999888"
        return resolved_target

    captured = {}

    def fake_snapshot(url, adapter, screenshot_file):
        captured["url"] = url
        captured["adapter"] = adapter
        screenshot_file.parent.mkdir(parents=True, exist_ok=True)
        screenshot_file.write_bytes(b"fake png")
        return FormSnapshot(
            adapter=adapter.name,
            form_url=url,
            fields=[],
            blocker=None,
        )

    prev = prepare_application(
        session,
        app,
        root=tmp_path / "docs",
        providers=None,
        snapshot=fake_snapshot,
        resolve_url=fake_resolver,
    )

    assert captured["url"] == resolved_target
    assert captured["adapter"].name == "greenhouse"
    assert prev.adapter == "greenhouse"
    assert prev.apply_url == resolved_target
    payload = json.loads(prev.payload_json)
    assert payload["adapter"] == "greenhouse"
    assert payload["apply_url"] == resolved_target

    # Verify Job row in DB is not modified
    session.refresh(job)
    assert job.apply_url == "https://www.linkedin.com/jobs/view/999888"
    assert job.source == "linkedin"


# 11 unresolved board job keeps old behavior (manual / unsupported)
def test_11_preparation_unresolved_board_job_keeps_manual_unsupported(session, make_job, tmp_path):
    app, job, cv_doc, cover_doc = make_ready_app_with_docs(
        session, make_job, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/555444"
    )

    def fake_resolver(url):
        return None

    def raising_snapshot(*args, **kwargs):
        raise RuntimeError("Snapshot should not be called when unresolved!")

    prev = prepare_application(
        session,
        app,
        root=tmp_path / "docs",
        providers=None,
        snapshot=raising_snapshot,
        resolve_url=fake_resolver,
    )

    assert prev.adapter == "manual"
    assert prev.blocker == "unsupported"
    assert prev.apply_url == "https://www.linkedin.com/jobs/view/555444"

    # Verify Job row in DB is not modified
    session.refresh(job)
    assert job.apply_url == "https://www.linkedin.com/jobs/view/555444"
    assert job.source == "linkedin"


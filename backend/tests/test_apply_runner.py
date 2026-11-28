"""Tests for apply_runner: approval-gated submit runner, browser execution, locking, and API."""
import fcntl
import hashlib
import http.server
import json
from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient
import pytest
from sqlmodel import Session, select

from internship_agent import application_preview, apply_runner, review_api
from internship_agent.application_preview import latest_preview, save_preview
from internship_agent.apply_runner import RunnerBusy, SubmitOutcome, is_confirmed, run_pending, submit_one
from internship_agent.db import utcnow
from internship_agent.main import create_app
from internship_agent.models import Application, ApplicationPreview, Approval, AuditLog, Document
from internship_agent.settings import ApplySettings, Settings, save_settings
from internship_agent.tracker import Status, create_application, transition

TOKEN = "test-apply-token"
FIXTURES_SUBMIT_DIR = Path(__file__).parent / "fixtures" / "forms" / "submit"


class SubmitRequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FIXTURES_SUBMIT_DIR), **kwargs)

    def translate_path(self, path):
        p = super().translate_path(path)
        if not Path(p).exists():
            parent_p = FIXTURES_SUBMIT_DIR.parent / Path(p).name
            if parent_p.exists():
                return str(parent_p)
        return p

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


@pytest.fixture
def submit_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SubmitRequestHandler)
    server.received_posts = []
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, f"http://{host}:{port}"
    server.shutdown()
    server.server_close()


def create_test_pdf(root: Path, rel_path: str = "documents/test_cv.pdf") -> tuple[str, str, bytes]:
    full_path = root / rel_path
    full_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    pdf_content = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\nxref\n0 2\ntrailer<</Size 2/Root 1 0 R>>\nstartxref\n50\n%%EOF\n"
    full_path.write_bytes(pdf_content)
    sha = hashlib.sha256(pdf_content).hexdigest()
    return rel_path, sha, pdf_content


def make_greenhouse_payload(server_url: str, doc_id: int, doc_sha: str, phone: str = "+971501234567") -> dict:
    return {
        "adapter": "greenhouse",
        "apply_url": f"{server_url}/greenhouse.html",
        "fields": [
            {"key": "first_name", "label": "First Name", "required": False, "value": "Alice", "source": "fact"},
            {"key": "last_name", "label": "Last Name", "required": False, "value": "Smith", "source": "fact"},
            {"key": "email", "label": "Email", "required": False, "value": "alice@example.com", "source": "fact"},
            {"key": "phone", "label": "Phone", "required": True, "value": phone, "source": "fact"},
            {"key": "resume", "label": "Resume/CV", "required": True, "value": f"document:{doc_id}", "source": "fact"},
            {"key": "cover_letter", "label": "Cover Letter", "required": False, "value": "", "source": "fact"},
            {"key": "question_901", "label": "Are you legally authorized to work in the UAE?", "required": True, "value": "Yes", "source": "fact"},
            {"key": "question_902", "label": "Why do you want this internship?", "required": True, "value": "Excited to contribute", "source": "fact"},
        ],
        "files": [
            {"field": "resume", "kind": "cv", "document_id": doc_id, "sha256": doc_sha}
        ],
    }


def make_ashby_payload(server_url: str, doc_id: int, doc_sha: str, visa: str = "Yes") -> dict:
    return {
        "adapter": "ashby",
        "apply_url": f"{server_url}/ashby.html",
        "fields": [
            {"key": "_systemfield_name", "label": "Full Name", "required": False, "value": "Alice Smith", "source": "fact"},
            {"key": "_systemfield_email", "label": "Email", "required": False, "value": "alice@example.com", "source": "fact"},
            {"key": "_systemfield_resume", "label": "Resume", "required": True, "value": f"document:{doc_id}", "source": "fact"},
            {"key": "visa", "label": "Do you need visa sponsorship?", "required": True, "value": visa, "source": "fact"},
        ],
        "files": [
            {"field": "_systemfield_resume", "kind": "cv", "document_id": doc_id, "sha256": doc_sha}
        ],
    }


def setup_app_and_docs(
    session,
    make_job,
    tmp_path,
    server_url,
    rel_pdf: str = "documents/test_cv.pdf",
    adapter: str = "greenhouse",
    form_path: str = "greenhouse.html",
    phone: str = "+971501234567",
):
    pdf_rel, pdf_sha, pdf_bytes = create_test_pdf(tmp_path, rel_pdf)
    apply_url = f"{server_url}/{form_path}" if server_url else f"http://127.0.0.1:9/{form_path}"
    job = make_job(source=adapter, apply_url=apply_url)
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
    payload = make_greenhouse_payload(server_url or "http://127.0.0.1:9", doc.id, pdf_sha, phone=phone)
    payload["adapter"] = adapter
    payload["apply_url"] = apply_url
    preview = save_preview(session, app, payload)
    approval = application_preview.approve(session, app, preview.payload_sha256)
    return app, preview, approval, doc, pdf_bytes


# 1 happy: run_pending gives submitted, status Submitted, approval consumed, receipt file exists,
# posted body contains the approved phone value and the cv file bytes
def test_1_happy_path(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    phone_value = "+971501234567"
    app, preview, approval, doc, pdf_bytes = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv1.pdf", phone=phone_value
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(results) == 1
    assert results[0].outcome == "submitted"
    assert results[0].reason == "submitted"

    session.refresh(app)
    assert app.status == Status.SUBMITTED
    assert app.applied_at is not None

    session.refresh(approval)
    assert approval.consumed_at is not None

    receipts = list((tmp_path / "receipts").glob(f"app{app.id}-*.png"))
    assert len(receipts) == 1
    assert receipts[0].exists() and receipts[0].stat().st_size > 0

    assert len(server.received_posts) == 1
    posted_raw = server.received_posts[0]
    assert phone_value.encode() in posted_raw
    assert pdf_bytes in posted_raw


# 2 changed form: returned_to_review, status Ready for Review, approval voided,
# nothing posted, newest preview blocker form_changed
def test_2_changed_form(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv2.pdf", form_path="greenhouse_changed.html"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "form_changed"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "form_changed"


# 3 stale: newer preview after approve, fake browser_submit that fails the test if called, back to review
def test_3_stale(session, engine, tmp_path, make_job):
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv3.pdf"
    )

    # Save newer preview with modified payload
    newer_payload = json.loads(preview.payload_json)
    newer_payload["fields"] = list(newer_payload["fields"]) + [
        {"key": "extra", "label": "Extra", "required": False, "value": "val", "source": "fact"}
    ]
    save_preview(session, app, newer_payload)

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    def fail_browser(*args, **kwargs):
        pytest.fail("browser_submit should not be called for stale application")

    results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=fail_browser)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "stale"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "stale"


# 4 second run_pending posts nothing more
def test_4_second_run_pending_posts_nothing_more(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv4.pdf"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    first_results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(first_results) == 1
    assert len(server.received_posts) == 1

    # Second run
    second_results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(second_results) == 0
    assert len(server.received_posts) == 1


# 5 paused gives no results; daily_cap 1 with 2 approved apps submits only 1; min_gap: injected sleep records the expected wait
def test_5_paused_daily_cap_and_min_gap(session, engine, tmp_path, make_job):
    # Part A: paused gives no results
    app1, _, _, _, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv5a.pdf"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(paused=True, enabled_adapters=["greenhouse"])),
    )

    def fake_submit(form_url, fields, files, receipt_to, before_submit):
        receipt_to = Path(receipt_to)
        receipt_to.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt_to.write_bytes(b"dummy receipt")
        if not before_submit():
            return SubmitOutcome("not_claimed", None, receipt_to)
        return SubmitOutcome("submitted", None, receipt_to)

    res_paused = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=fake_submit)
    assert len(res_paused) == 0

    # Part B: daily_cap 1 with 2 approved apps submits only 1
    app2, _, _, _, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv5b.pdf", form_path="greenhouse.html?app=2"
    )

    save_settings(
        settings_path,
        Settings(application=ApplySettings(paused=False, daily_cap=1, enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    res_cap = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=fake_submit)
    assert len(res_cap) == 1
    assert res_cap[0].application_id == app1.id
    assert res_cap[0].outcome == "submitted"

    session.refresh(app1)
    session.refresh(app2)
    assert app1.status == Status.SUBMITTED
    assert app2.status == Status.APPROVED

    # Part C: min_gap: injected sleep records the expected wait
    save_settings(
        settings_path,
        Settings(application=ApplySettings(paused=False, daily_cap=10, enabled_adapters=["greenhouse"], min_gap_seconds=300)),
    )

    slept: list[float] = []

    def mock_sleep(seconds: float):
        slept.append(seconds)

    now_t = utcnow()
    res_gap = run_pending(
        engine,
        root=tmp_path,
        settings_path=settings_path,
        browser_submit=fake_submit,
        sleep=mock_sleep,
        now=lambda: now_t,
    )
    assert len(res_gap) == 1
    assert res_gap[0].application_id == app2.id
    assert len(slept) >= 1
    assert slept[0] > 0


# 6 lock held: RunnerBusy
def test_6_lock_held_raises_runner_busy(session, engine, tmp_path):
    settings_path = tmp_path / "settings.json"
    save_settings(settings_path, Settings())

    lock_path = tmp_path / ".apply-runner.lock"
    tmp_path.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(lock_path, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunnerBusy):
            run_pending(engine, root=tmp_path, settings_path=settings_path)


# 7 adapter not enabled: browser never called, status Approved, approval unconsumed
def test_7_adapter_not_enabled(session, engine, tmp_path, make_job):
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv7.pdf", adapter="ashby"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"])),
    )

    def fail_browser(*args, **kwargs):
        pytest.fail("browser_submit should not be called when adapter is disabled")

    results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=fail_browser)
    assert len(results) == 1
    assert results[0].outcome == "needs_you"
    assert results[0].reason == "adapter_disabled"

    session.refresh(app)
    assert app.status == Status.APPROVED

    session.refresh(approval)
    assert approval.consumed_at is None
    assert approval.voided_at is None


# 8 captcha at submit time: blocker captcha, back to review
def test_8_captcha_at_submit_time(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    pdf_rel, pdf_sha, _ = create_test_pdf(tmp_path, "documents/cv8.pdf")
    job = make_job(source="greenhouse", apply_url=f"{server_url}/captcha.html")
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
        "apply_url": f"{server_url}/captcha.html",
        "fields": [
            {"key": "first_name", "label": "First Name", "required": False, "value": "Alice", "source": "fact"},
        ],
        "files": [],
    }
    preview = save_preview(session, app, payload)
    approval = application_preview.approve(session, app, preview.payload_sha256)

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "captcha"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None
    assert approval.consumed_at is None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "captcha"


# 9 unconfirmed (fake browser_submit calls before_submit then returns unconfirmed):
# status Approved, approval consumed, audit row submit_unconfirmed
def test_9_unconfirmed(session, engine, tmp_path, make_job):
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv9.pdf"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    def unconfirmed_submit(form_url, fields, files, receipt_to, before_submit):
        receipt_to = Path(receipt_to)
        receipt_to.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt_to.write_bytes(b"receipt")
        claimed = before_submit()
        assert claimed is True
        return SubmitOutcome("unconfirmed", None, receipt_to)

    results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=unconfirmed_submit)
    assert len(results) == 1
    assert results[0].outcome == "needs_you"
    assert results[0].reason == "unconfirmed"

    session.refresh(app)
    assert app.status == Status.APPROVED

    session.refresh(approval)
    assert approval.consumed_at is not None

    audits = session.exec(select(AuditLog).where(AuditLog.action == "submit_unconfirmed")).all()
    assert len(audits) >= 1
    assert f"application:{app.id}" in audits[0].target


# 10 POST /api/apply/run returns started; GET /api/apply/status eventually running false
def test_10_api_run_and_status(engine, tmp_path):
    settings_path = tmp_path / "settings.json"
    save_settings(settings_path, Settings())

    app = create_app(engine, TOKEN)
    app.state.document_root = tmp_path
    app.state.settings_path = settings_path
    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})

    res = client.post("/api/apply/run")
    assert res.status_code == 200
    assert res.json() == {"started": True}

    finished = False
    data = {}
    for _ in range(50):
        status_res = client.get("/api/apply/status")
        assert status_res.status_code == 200
        data = status_res.json()
        if not data["running"]:
            finished = True
            break
        time.sleep(0.05)

    assert finished is True
    assert isinstance(data.get("last_results"), list)


# 11 document sha mismatch: document's file sha256 no longer matches -> no POST, back to review, approval voided
def test_11_document_sha_mismatch_returns_to_review(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv11.pdf"
    )

    # Tamper with the document file on disk so its sha256 no longer matches
    pdf_full_path = tmp_path / "documents" / "cv11.pdf"
    pdf_full_path.write_bytes(b"%PDF-modified-content-here")

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "document_changed"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None
    assert approval.consumed_at is None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "document_changed"


# 12 fill_failed: select whose approved value is not an option -> no POST, approval voided + unconsumed, status Ready for Review
def test_12_fill_failed_select_option_mismatch(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv12.pdf"
    )

    from internship_agent.application_preview import canonical
    payload = json.loads(preview.payload_json)
    for f in payload["fields"]:
        if f["key"] == "question_901":
            f["value"] = "DefinitelyNotAnOption"
    canon = canonical(payload)
    preview.payload_json = canon
    preview.payload_sha256 = hashlib.sha256(canon.encode("utf-8")).hexdigest()
    approval.payload_sha256 = preview.payload_sha256
    session.add(preview)
    session.add(approval)
    session.commit()

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "fill_failed"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None
    assert approval.consumed_at is None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "fill_failed"


# 13 fill_failed: locator that raises during fill (monkeypatch) -> no POST, approval voided + unconsumed, status Ready for Review
def test_13_fill_failed_required_field_missing_or_locator(session, engine, tmp_path, submit_server, make_job, monkeypatch):
    from playwright.sync_api import Locator

    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv13.pdf"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    def failing_fill(self, *args, **kwargs):
        raise RuntimeError("simulated locator failure during fill")

    monkeypatch.setattr(Locator, "fill", failing_fill)

    results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "fill_failed"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None
    assert approval.consumed_at is None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "fill_failed"


# 14 receipts symlink pointing outside tmp root: no browser launch, no POST, blocker receipt_dir_unsafe
def test_14_receipts_symlink_pointing_outside(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv14.pdf"
    )

    outside_dir = tmp_path.parent / "outside_receipts"
    outside_dir.mkdir(parents=True, exist_ok=True)
    receipts_symlink = tmp_path / "receipts"
    receipts_symlink.symlink_to(outside_dir)

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    def fail_browser(*args, **kwargs):
        pytest.fail("browser_submit must not be called when receipts dir is unsafe")

    results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=fail_browser)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "receipt_dir_unsafe"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None
    assert approval.consumed_at is None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "receipt_dir_unsafe"


# 15 submit_form directly rejects receipt_to parent that is a symlink
def test_15_submit_form_direct_receipt_dir_unsafe(tmp_path):
    from internship_agent.apply_runner import submit_form

    outside_dir = tmp_path.parent / "outside_dir_direct"
    outside_dir.mkdir(parents=True, exist_ok=True)
    symlink_dir = tmp_path / "receipts_symlink_direct"
    symlink_dir.symlink_to(outside_dir)
    receipt_to = symlink_dir / "app1-12345.png"

    called_before_submit = []
    outcome = submit_form("http://example.com", [], {}, receipt_to, lambda: called_before_submit.append(True) or True)
    assert outcome.status == "blocked"
    assert outcome.blocker == "receipt_dir_unsafe"
    assert len(called_before_submit) == 0


# 16 fill_failed: radio value matching no option (real filler) -> no POST, approval voided + unconsumed, status Ready for Review
def test_16_fill_failed_radio_option_mismatch(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    pdf_rel, pdf_sha, pdf_bytes = create_test_pdf(tmp_path, "documents/cv16.pdf")
    apply_url = f"{server_url}/ashby.html"
    job = make_job(source="ashby", apply_url=apply_url)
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

    payload = make_ashby_payload(server_url, doc.id, pdf_sha, visa="DefinitelyNotAnOption")
    preview = save_preview(session, app, payload)
    approval = application_preview.approve(session, app, preview.payload_sha256)

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["ashby"], min_gap_seconds=0)),
    )

    results = run_pending(engine, root=tmp_path, settings_path=settings_path)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "fill_failed"

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None
    assert approval.consumed_at is None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "fill_failed"


# 17 receipts dir chmod raising OSError (monkeypatch Path.chmod) -> receipt_dir_unsafe, no browser launch, approval unconsumed
def test_17_receipts_dir_chmod_oserror_receipt_dir_unsafe(session, engine, tmp_path, submit_server, make_job, monkeypatch):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv17.pdf"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    browser_launched = []

    def tracking_browser(*args, **kwargs):
        browser_launched.append(True)
        return SubmitOutcome("submitted", None, tmp_path / "receipts" / "dummy.png")

    orig_chmod = Path.chmod

    def failing_chmod(self, mode, *args, **kwargs):
        if self.name == "receipts":
            raise OSError("Permission denied")
        return orig_chmod(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "chmod", failing_chmod)

    results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=tracking_browser)
    assert len(results) == 1
    assert results[0].outcome == "returned_to_review"
    assert results[0].reason == "receipt_dir_unsafe"

    assert len(browser_launched) == 0

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    session.refresh(approval)
    assert approval.voided_at is not None
    assert approval.consumed_at is None

    assert len(server.received_posts) == 0

    newest = latest_preview(session, app.id)
    assert newest is not None
    assert newest.blocker == "receipt_dir_unsafe"


# 18 fake browser_submit calls before_submit() then raises ->
# approval consumed, status Approved, audit submit_unconfirmed,
# second run_pending posts nothing / does not call browser_submit again,
# GET needs-you lists it with reason submit_unconfirmed
def test_18_browser_submit_exception_after_claim_unconfirmed(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv18.pdf"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    calls = []

    def crashing_submit(form_url, fields, files, receipt_to, before_submit):
        calls.append("called")
        claimed = before_submit()
        assert claimed is True
        raise RuntimeError("simulated crash after claim")

    results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=crashing_submit)
    assert len(results) == 1
    assert results[0].outcome == "needs_you"
    assert results[0].reason == "submit_unconfirmed"

    session.refresh(app)
    assert app.status == Status.APPROVED

    session.refresh(approval)
    assert approval.consumed_at is not None

    audits = session.exec(select(AuditLog).where(AuditLog.action == "submit_unconfirmed")).all()
    assert len(audits) >= 1
    matching_audit = [a for a in audits if a.target == f"application:{app.id}"]
    assert len(matching_audit) >= 1
    assert "simulated crash after claim" in matching_audit[0].detail_redacted

    # Second run_pending posts nothing / does not call browser_submit again
    call_count_before = len(calls)
    second_results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=crashing_submit)
    assert len(second_results) == 0
    assert len(calls) == call_count_before
    assert len(server.received_posts) == 0

    # GET /api/review/needs-you lists it with reason submit_unconfirmed
    fastapi_app = create_app(engine, TOKEN)
    client = TestClient(fastapi_app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})
    res = client.get("/api/review/needs-you")
    assert res.status_code == 200
    items = res.json()
    app_items = [it for it in items if it["application_id"] == app.id]
    assert len(app_items) == 1
    assert app_items[0]["reason"] == "submit_unconfirmed"
    assert app_items[0]["status"] == Status.APPROVED


# 19 fake browser_submit raises BEFORE calling before_submit ->
# approval unconsumed, audit submit_error, status Approved
def test_19_browser_submit_exception_before_claim_submit_error(session, engine, tmp_path, submit_server, make_job):
    server, server_url = submit_server
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, server_url, rel_pdf="documents/cv19.pdf"
    )

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )

    def crashing_before_claim(form_url, fields, files, receipt_to, before_submit):
        raise RuntimeError("simulated crash before claim")

    results = run_pending(engine, root=tmp_path, settings_path=settings_path, browser_submit=crashing_before_claim)
    assert len(results) == 1
    assert results[0].outcome == "needs_you"
    assert results[0].reason == "submit_error"

    session.refresh(app)
    assert app.status == Status.APPROVED

    session.refresh(approval)
    assert approval.consumed_at is None
    assert approval.voided_at is None

    audits = session.exec(select(AuditLog).where(AuditLog.action == "submit_error")).all()
    assert len(audits) >= 1
    matching_audit = [a for a in audits if a.target == f"application:{app.id}"]
    assert len(matching_audit) >= 1
    assert "simulated crash before claim" in matching_audit[0].detail_redacted
    assert len(server.received_posts) == 0


# 20 pre-click stale blocking: a new preview saved before before_submit() makes claim() False,
# so nothing is submitted, the approval stays unconsumed and the app stays Approved.
def test_20_new_preview_before_claim_blocks_submit(session, engine, tmp_path, make_job):
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv20.pdf"
    )
    settings = ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)

    def stale_before_claim(form_url, fields, files, receipt_to, before_submit):
        newer_payload = json.loads(preview.payload_json)
        newer_payload["fields"] = list(newer_payload["fields"]) + [
            {"key": "extra", "label": "Extra", "required": False, "value": "val", "source": "fact"}
        ]
        save_preview(session, app, newer_payload)
        claimed = before_submit()
        assert claimed is False
        return SubmitOutcome("not_claimed", None, None)

    result = submit_one(session, app, root=tmp_path, settings=settings, browser_submit=stale_before_claim)
    assert result.outcome == "skipped"
    assert result.reason == "not_claimed"

    session.refresh(app)
    session.refresh(approval)
    assert app.status == Status.APPROVED
    assert approval.consumed_at is None


# 21 post-click: a newer preview saved AFTER the claim does not block recording the claimed
# payload; the claimed preview gets the receipt and the newer preview stays without one.
def test_21_new_preview_after_claim_still_records_claimed_payload(session, engine, tmp_path, make_job):
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv21.pdf"
    )
    settings = ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)

    def submit_then_new_preview(form_url, fields, files, receipt_to, before_submit):
        receipt_to = Path(receipt_to)
        receipt_to.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt_to.write_bytes(b"receipt")
        assert before_submit() is True
        newer_payload = json.loads(preview.payload_json)
        newer_payload["fields"] = list(newer_payload["fields"]) + [
            {"key": "extra", "label": "Extra", "required": False, "value": "val", "source": "fact"}
        ]
        save_preview(session, app, newer_payload)
        return SubmitOutcome("submitted", None, receipt_to)

    result = submit_one(session, app, root=tmp_path, settings=settings, browser_submit=submit_then_new_preview)
    assert result.outcome == "submitted"

    session.expire_all()
    assert session.get(Application, app.id).status == Status.SUBMITTED
    claimed = session.get(ApplicationPreview, preview.id)
    assert claimed.receipt_path is not None
    newer = latest_preview(session, app.id)
    assert newer is not None
    assert newer.payload_sha256 != preview.payload_sha256
    assert newer.receipt_path is None


# 22 if the post-click transition fails, the receipt is rolled back and a committed
# submit_unconfirmed/record_failed audit row explains the needs_you outcome.
def test_22_record_failure_rolls_back_and_audits_committed(
    session, engine, tmp_path, make_job, monkeypatch
):
    app, preview, approval, doc, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv22.pdf"
    )
    settings = ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)
    real_transition = apply_runner.transition

    def failing_transition(sess, application, to, actor, detail="", *, payload_sha256=None):
        if to == Status.SUBMITTED:
            raise RuntimeError("simulated transition failure")
        return real_transition(sess, application, to, actor, detail, payload_sha256=payload_sha256)

    monkeypatch.setattr(apply_runner, "transition", failing_transition)

    def submit_ok(form_url, fields, files, receipt_to, before_submit):
        receipt_to = Path(receipt_to)
        receipt_to.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt_to.write_bytes(b"receipt")
        assert before_submit() is True
        return SubmitOutcome("submitted", None, receipt_to)

    result = submit_one(session, app, root=tmp_path, settings=settings, browser_submit=submit_ok)
    assert result.outcome == "needs_you"
    assert result.reason == "submit_record_failed"

    session.refresh(app)
    session.refresh(preview)
    assert app.status == Status.APPROVED
    assert preview.receipt_path is None

    with Session(engine) as fresh:
        audits = fresh.exec(select(AuditLog).where(AuditLog.action == "submit_unconfirmed")).all()
        matching = [a for a in audits if a.target == f"application:{app.id}"]
        assert len(matching) == 1
        assert "record_failed" in matching[0].detail_redacted

    session.refresh(approval)
    assert approval.consumed_at is not None
    needs = review_api.list_needs_you(session)
    assert any(i["application_id"] == app.id and i["reason"] == "submit_unconfirmed" for i in needs)


# 23 a pre-set stop event means run_pending returns immediately and never launches a browser.
def test_23_stop_preset_returns_empty_without_browser(session, engine, tmp_path, make_job):
    setup_app_and_docs(session, make_job, tmp_path, None, rel_pdf="documents/cv23.pdf")
    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )
    stop = threading.Event()
    stop.set()

    def fail_browser(*args, **kwargs):
        pytest.fail("browser_submit must not be called when stop is already set")

    results = run_pending(engine, root=tmp_path, settings_path=settings_path,
                          browser_submit=fail_browser, stop=stop)
    assert results == []


# 24 a stop raised during the first submit finishes that app, then leaves the second approved
# with its approval unconsumed.
def test_24_stop_during_first_submit_leaves_second_approved(session, engine, tmp_path, make_job):
    app1, preview1, approval1, detach1, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv24a.pdf"
    )
    app2, preview2, approval2, detach2, _ = setup_app_and_docs(
        session, make_job, tmp_path, None, rel_pdf="documents/cv24b.pdf",
        form_path="greenhouse.html?app=2",
    )
    del detach1, detach2

    settings_path = tmp_path / "settings.json"
    save_settings(
        settings_path,
        Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)),
    )
    stop = threading.Event()

    def submit_and_stop(form_url, fields, files, receipt_to, before_submit):
        receipt_to = Path(receipt_to)
        receipt_to.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt_to.write_bytes(b"receipt")
        assert before_submit() is True
        stop.set()
        return SubmitOutcome("submitted", None, receipt_to)

    results = run_pending(engine, root=tmp_path, settings_path=settings_path,
                          browser_submit=submit_and_stop, stop=stop)
    assert len(results) == 1
    assert results[0].application_id == app1.id
    assert results[0].outcome == "submitted"

    session.expire_all()
    assert session.get(Application, app1.id).status == Status.SUBMITTED
    assert session.get(Application, app2.id).status == Status.APPROVED
    second_approval = session.get(Approval, approval2.id)
    assert second_approval.consumed_at is None


# 25 the apply_run worker thread is non-daemon and shutdown() joins it.
def test_25_apply_run_thread_is_not_daemon_and_shutdown_joins(engine, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    save_settings(settings_path, Settings())
    started = threading.Event()

    def stub_run_pending(eng, *, root, settings_path, stop=None, sleep=None):
        started.set()
        if stop is not None:
            stop.wait(5)
        return []

    monkeypatch.setattr(apply_runner, "run_pending", stub_run_pending)
    fastapi_app = create_app(engine, TOKEN)
    fastapi_app.state.document_root = tmp_path
    fastapi_app.state.settings_path = settings_path
    client = TestClient(fastapi_app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})

    try:
        res = client.post("/api/apply/run")
        assert res.status_code == 200
        assert res.json() == {"started": True}
        assert started.wait(5) is True

        worker = apply_runner._thread
        assert worker is not None
        assert worker.daemon is False
        apply_runner.shutdown(timeout=5)
        assert worker.is_alive() is False
    finally:
        apply_runner.shutdown(timeout=5)
        apply_runner._stop.clear()
        apply_runner._thread = None


# 26 is_confirmed unit rules
@pytest.mark.parametrize(
    "form_url, final_url, body_text, kwargs",
    [
        (
            "http://ats.test/submit",
            "http://ats.test/submit",
            "Application received\nThank you for applying!",
            {},
        ),
        ("http://ats.test/apply", "http://ats.test/apply/thanks", "", {}),
        ("http://ats.test/apply", "http://ats.test/apply?submitted=true", "", {}),
    ],
)
def test_26_is_confirmed_positives(form_url, final_url, body_text, kwargs):
    assert is_confirmed(
        form_url, final_url, body_text,
        blocker=None, has_errors=False, submit_visible=False, **kwargs
    ) is True


@pytest.mark.parametrize(
    "form_url, final_url, body_text, blocker, has_errors, submit_visible",
    [
        ("http://ats.test/apply", "http://ats.test/apply", "Success!", None, False, False),
        ("http://ats.test/apply", "http://ats.test/apply", "Thank you for visiting", None, False, False),
        ("http://ats.test/apply", "http://ats.test/login?next=x", "Thank you for applying", None, False, False),
        ("http://ats.test/apply", "http://ats.test/apply/thanks", "", None, True, False),
        ("http://ats.test/apply", "http://ats.test/apply/thanks", "", None, False, True),
        ("http://ats.test/apply", "http://ats.test/apply", "Application received", "captcha", False, False),
        ("http://ats.test/apply", "http://ats.test/apply/step-2", "", None, False, False),
    ],
)
def test_26_is_confirmed_negatives(form_url, final_url, body_text, blocker, has_errors, submit_visible):
    assert is_confirmed(
        form_url, final_url, body_text,
        blocker=blocker, has_errors=has_errors, submit_visible=submit_visible,
    ) is False



"""Tests for LinkedIn and Indeed board wizard wiring (EA2).

Covers:
1. prepare with board enabled -> preview adapter linkedin/indeed, step keys, blocker None (fake board_read)
2. disabled -> unsupported behaviour
3. missing profile -> blocker login, board_read not called
4. submit_one board path with fake submit_board:
   - submitted
   - blocked(captcha) -> back to review + approval voided + unconsumed
   - form_changed
   - post-claim crash -> submit_unconfirmed
5. run_pending called with browser_submit=submit_form still routes a linkedin app to (fake) board_submit
   and an ATS app to browser_submit
6. board preview payload has kind+options while an ATS preview payload hash is unchanged
7. profile_unsafe -> no browser
8. board cap -> 4th approved linkedin app deferred, stays Approved
9. one end-to-end fixture test: prepare -> approve -> run_pending against EA1 linkedin fixtures
   with routed context -> exactly 1 POST, status Submitted, stray count == 0.
10. prepare with board enabled and NO open_context passed uses the same profile_dir check_profile validated
11. fake board_read raising TypeError is called exactly once (no retry)
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import BrowserContext, sync_playwright
from sqlmodel import Session, select

from internship_agent import application_preview, board_apply
from internship_agent.application_preview import latest_preview, save_preview
from internship_agent.apply_runner import RunResult, SubmitOutcome, run_pending, submit_one
from internship_agent.browser_forms import FormField, FormSnapshot
from internship_agent.db import utcnow
from internship_agent.models import Application, ApplicationEvent, Approval, AuditLog, Document, ProfileFact, VerifiedAnswer
from internship_agent.preparation import map_field, prepare_application
from internship_agent.settings import ApplySettings, Settings, save_settings
from internship_agent.tracker import Status, create_application, transition

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "boards"


def create_test_pdf(root: Path, rel_path: str = "documents/cv.pdf") -> tuple[str, str]:
    full = root / rel_path
    full.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    content = b"%PDF-1.4 test cv\n%%EOF\n"
    full.write_bytes(content)
    sha = hashlib.sha256(content).hexdigest()
    return rel_path, sha


def setup_ready_app(session: Session, make_job, root: Path, *, source="linkedin", apply_url=None):
    job = make_job(
        source=source,
        apply_url=apply_url or "https://www.linkedin.com/jobs/view/12345",
    )
    app = create_application(session, job)
    transition(session, app, Status.EVALUATED, actor="system")
    transition(session, app, Status.CV_PREPARED, actor="system")
    transition(session, app, Status.READY_FOR_REVIEW, actor="system")

    cv_rel, cv_sha = create_test_pdf(root, f"documents/app{app.id}_cv.pdf")
    cover_rel, cover_sha = create_test_pdf(root, f"documents/app{app.id}_cover.pdf")

    cv_doc = Document(
        job_id=job.id,
        kind="cv",
        pdf_path=cv_rel,
        sha256=cv_sha,
        status="ready",
    )
    cover_doc = Document(
        job_id=job.id,
        kind="cover_letter",
        pdf_path=cover_rel,
        sha256=cover_sha,
        status="ready",
    )
    session.add(cv_doc)
    session.add(cover_doc)
    session.commit()
    session.refresh(cv_doc)
    session.refresh(cover_doc)

    app.cv_doc_id = cv_doc.id
    app.cover_doc_id = cover_doc.id
    session.add(app)
    session.commit()
    session.refresh(app)
    return app, job, cv_doc, cover_doc


def create_safe_profile(data_dir: Path, board: str) -> Path:
    prof = data_dir / "browser-profiles" / board
    prof.mkdir(parents=True, mode=0o700, exist_ok=True)
    prof.chmod(0o700)
    (prof / "cookies.sqlite").write_text("dummy profile data")
    return prof


def seed_contact_facts(session: Session):
    for fld, val in [
        ("first_name", "Alice"),
        ("last_name", "Tester"),
        ("name", "Alice Tester"),
        ("full_name", "Alice Tester"),
        ("email", "alice@example.com"),
        ("phone", "+971501234567"),
    ]:
        session.add(
            ProfileFact(
                kind="contact",
                text=f"{fld}: {val}",
                data_json=json.dumps({"field": fld, "value": val}),
                confirmed_at=utcnow(),
            )
        )
    session.commit()


# 1. prepare with board enabled -> preview adapter linkedin/indeed, step keys, blocker None (fake board_read)
def test_1_prepare_board_enabled_linkedin_and_indeed(session, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")
    create_safe_profile(tmp_path / "data", "indeed")
    seed_contact_facts(session)

    # LinkedIn
    app_li, job_li, _, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/12345"
    )

    def fake_board_read_li(board, job_url, *, resolve, screenshot_to, open_context=None):
        screenshot_to.write_bytes(b"fake png")
        fields = [
            FormField(key="s1:first_name", label="First Name", kind="text", required=True, options=[]),
            FormField(key="s2:resume", label="Resume", kind="file", required=True, options=[]),
        ]
        return FormSnapshot(adapter=board, form_url=job_url, fields=fields, blocker=None)

    prev_li = prepare_application(
        session,
        app_li,
        root=root,
        enabled_adapters=["linkedin"],
        board_read=fake_board_read_li,
        open_context=lambda: None,
    )
    assert prev_li.adapter == "linkedin"
    assert prev_li.blocker is None
    payload_li = json.loads(prev_li.payload_json)
    assert [f["key"] for f in payload_li["fields"]] == ["s1:first_name", "s2:resume"]
    assert all("kind" in f and "options" in f for f in payload_li["fields"])

    # Indeed
    app_in, job_in, _, _ = setup_ready_app(
        session, make_job, root, source="indeed", apply_url="https://indeed.com/viewjob?jk=98765"
    )

    def fake_board_read_in(board, job_url, *, resolve, screenshot_to, open_context=None):
        screenshot_to.write_bytes(b"fake png")
        fields = [
            FormField(key="s1:applicant.name", label="Full Name", kind="text", required=True, options=[]),
            FormField(key="s3:years_exp", label="Years Experience", kind="text", required=False, options=[]),
        ]
        return FormSnapshot(adapter=board, form_url=job_url, fields=fields, blocker=None)

    prev_in = prepare_application(
        session,
        app_in,
        root=root,
        enabled_adapters=["indeed"],
        board_read=fake_board_read_in,
        open_context=lambda: None,
    )
    assert prev_in.adapter == "indeed"
    assert prev_in.blocker is None
    payload_in = json.loads(prev_in.payload_json)
    assert [f["key"] for f in payload_in["fields"]] == ["s1:applicant.name", "s3:years_exp"]


# 2. disabled -> today's unsupported behaviour
def test_2_prepare_board_disabled_unsupported(session, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")

    app, job, _, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/12345"
    )

    def raising_read(*args, **kwargs):
        raise AssertionError("board_read should not be called when adapter is disabled")

    # enabled_adapters does not include "linkedin"
    prev = prepare_application(
        session,
        app,
        root=root,
        enabled_adapters=["mock"],
        board_read=raising_read,
    )
    assert prev.adapter == "manual"
    assert prev.blocker == "unsupported"


# 3. missing profile -> blocker login, board_read not called
def test_3_prepare_missing_profile_blocker_login(session, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    # Ensure profile directory does NOT exist

    app, job, _, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/12345"
    )

    called = False

    def fake_board_read(*args, **kwargs):
        nonlocal called
        called = True
        return FormSnapshot(adapter="linkedin", form_url=job.apply_url, fields=[], blocker=None)

    prev = prepare_application(
        session,
        app,
        root=root,
        enabled_adapters=["linkedin"],
        board_read=fake_board_read,
    )
    assert prev.adapter == "linkedin"
    assert prev.blocker == "login"
    assert not called


# 4. submit_one board path with fake submit_board:
#    - submitted
#    - blocked(captcha) -> back to review + approval voided + unconsumed
#    - form_changed
#    - post-claim crash -> submit_unconfirmed
def test_4_submit_one_board_cases(session, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")
    settings = ApplySettings(enabled_adapters=["linkedin"])

    def create_approved_app(idx):
        app, job, cv_doc, _ = setup_ready_app(
            session, make_job, root, source="linkedin", apply_url=f"https://www.linkedin.com/jobs/view/999{idx}"
        )
        fields = [{"key": "s1:name", "label": "Name", "required": True, "value": "Jane", "kind": "text", "options": []}]
        files = [{"field": "s1:resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}]
        payload = {
            "adapter": "linkedin",
            "apply_url": job.apply_url,
            "fields": fields,
            "files": files,
        }
        prev = save_preview(session, app, payload, screenshot_path=None, blocker=None)
        transition(session, app, Status.APPROVED, actor="user")
        appr = Approval(
            application_id=app.id,
            payload_sha256=prev.payload_sha256,
            actor="user",
        )
        session.add(appr)
        session.commit()
        session.refresh(app)
        session.refresh(appr)
        return app, prev, appr

    # Case A: submitted
    app_a, prev_a, appr_a = create_approved_app(1)

    def fake_submit_ok(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        receipt_to.write_bytes(b"receipt")
        assert before_submit() is True
        return SubmitOutcome("submitted", None, receipt_to)

    res_a = submit_one(session, app_a, root=root, settings=settings, board_submit=fake_submit_ok)
    assert res_a.outcome == "submitted"
    assert res_a.reason == "submitted"
    session.refresh(app_a)
    session.refresh(appr_a)
    assert app_a.status == Status.SUBMITTED
    assert appr_a.consumed_at is not None

    # Case B: blocked(captcha) -> back to review + approval voided + unconsumed
    app_b, prev_b, appr_b = create_approved_app(2)

    def fake_submit_captcha(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        receipt_to.write_bytes(b"captcha")
        return SubmitOutcome("blocked", "captcha", receipt_to)

    res_b = submit_one(session, app_b, root=root, settings=settings, board_submit=fake_submit_captcha)
    assert res_b.outcome == "returned_to_review"
    assert res_b.reason == "captcha"
    session.refresh(app_b)
    session.refresh(appr_b)
    assert app_b.status == Status.READY_FOR_REVIEW
    assert appr_b.voided_at is not None
    assert appr_b.consumed_at is None

    # Case C: form_changed -> back to review + approval voided + unconsumed
    app_c, prev_c, appr_c = create_approved_app(3)

    def fake_submit_changed(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        return SubmitOutcome("form_changed", "form_changed", None)

    res_c = submit_one(session, app_c, root=root, settings=settings, board_submit=fake_submit_changed)
    assert res_c.outcome == "returned_to_review"
    assert res_c.reason == "form_changed"
    session.refresh(app_c)
    session.refresh(appr_c)
    assert app_c.status == Status.READY_FOR_REVIEW
    assert appr_c.voided_at is not None
    assert appr_c.consumed_at is None

    # Case D: post-claim crash -> submit_unconfirmed
    app_d, prev_d, appr_d = create_approved_app(4)

    def fake_submit_crash(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        assert before_submit() is True
        raise RuntimeError("Network crashed after submit was clicked!")

    res_d = submit_one(session, app_d, root=root, settings=settings, board_submit=fake_submit_crash)
    assert res_d.outcome == "needs_you"
    assert res_d.reason == "submit_unconfirmed"
    session.refresh(app_d)
    session.refresh(appr_d)
    assert app_d.status == Status.APPROVED
    assert appr_d.consumed_at is not None


# 5. run_pending called with browser_submit=submit_form still routes a linkedin app to (fake) board_submit and an ATS app to browser_submit
def test_5_run_pending_routing_board_vs_ats(session, engine, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")
    settings_file = tmp_path / "data" / "settings.json"
    save_settings(
        settings_file,
        Settings(application=ApplySettings(enabled_adapters=["linkedin", "greenhouse"], min_gap_seconds=0)),
    )

    # 1 LinkedIn app
    app_li, job_li, cv_li, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/100"
    )
    prev_li = save_preview(
        session,
        app_li,
        {
            "adapter": "linkedin",
            "apply_url": job_li.apply_url,
            "fields": [{"key": "s1:name", "label": "Name", "required": True, "value": "A", "kind": "text", "options": []}],
            "files": [{"field": "resume", "kind": "cv", "document_id": cv_li.id, "sha256": cv_li.sha256}],
        },
    )
    transition(session, app_li, Status.APPROVED, actor="user")
    session.add(Approval(application_id=app_li.id, payload_sha256=prev_li.payload_sha256, actor="user"))

    # 1 Greenhouse ATS app
    app_gh, job_gh, cv_gh, _ = setup_ready_app(
        session, make_job, root, source="greenhouse", apply_url="https://boards.greenhouse.io/corp/jobs/200"
    )
    prev_gh = save_preview(
        session,
        app_gh,
        {
            "adapter": "greenhouse",
            "apply_url": job_gh.apply_url,
            "fields": [{"key": "first_name", "label": "First Name", "required": True, "value": "B", "source": "fact"}],
            "files": [{"field": "resume", "kind": "cv", "document_id": cv_gh.id, "sha256": cv_gh.sha256}],
        },
    )
    transition(session, app_gh, Status.APPROVED, actor="user")
    session.add(Approval(application_id=app_gh.id, payload_sha256=prev_gh.payload_sha256, actor="user"))
    session.commit()

    called_board: list[str] = []
    called_browser: list[str] = []

    def fake_board_submit(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        called_board.append(board)
        assert before_submit() is True
        receipt_to.write_bytes(b"receipt li")
        return SubmitOutcome("submitted", None, receipt_to)

    def fake_browser_submit(form_url, fields, files, receipt_to, before_submit):
        called_browser.append(form_url)
        assert before_submit() is True
        receipt_to.write_bytes(b"receipt gh")
        return SubmitOutcome("submitted", None, receipt_to)

    results = run_pending(
        engine,
        root=root,
        settings_path=settings_file,
        browser_submit=fake_browser_submit,
        board_submit=fake_board_submit,
    )
    assert len(results) == 2
    assert called_board == ["linkedin"]
    assert len(called_browser) == 1
    assert "greenhouse" in called_browser[0]


# 6. board preview payload has kind+options while an ATS preview payload hash is unchanged
def test_6_board_preview_has_kind_and_options_ats_unchanged(session, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")

    # Board preview
    app_board, job_board, _, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/555"
    )

    def fake_board_read(board, job_url, *, resolve, screenshot_to, open_context=None):
        screenshot_to.write_bytes(b"png")
        return FormSnapshot(
            adapter=board,
            form_url=job_url,
            fields=[
                FormField(key="s1:first_name", label="First Name", kind="text", required=True, options=[]),
                FormField(key="s2:gender", label="Gender", kind="radio", required=False, options=["M", "F"]),
            ],
            blocker=None,
        )

    prev_board = prepare_application(
        session,
        app_board,
        root=root,
        enabled_adapters=["linkedin"],
        board_read=fake_board_read,
        open_context=lambda: None,
    )
    payload_board = json.loads(prev_board.payload_json)
    for f in payload_board["fields"]:
        assert "kind" in f
        assert "options" in f
        assert "key" in f
        assert "label" in f
        assert "required" in f

    # ATS preview
    app_ats, job_ats, _, _ = setup_ready_app(
        session, make_job, root, source="greenhouse", apply_url="https://boards.greenhouse.io/test/777"
    )

    def fake_ats_snapshot(url, adapter, screenshot_to):
        screenshot_to.write_bytes(b"png")
        return FormSnapshot(
            adapter=adapter.name,
            form_url=url,
            fields=[
                FormField(key="first_name", label="First Name", kind="text", required=True, options=[]),
                FormField(key="last_name", label="Last Name", kind="text", required=True, options=[]),
            ],
            blocker=None,
        )

    prev_ats_none = prepare_application(
        session,
        app_ats,
        root=root,
        snapshot=fake_ats_snapshot,
        enabled_adapters=None,
    )
    prev_ats_enabled = prepare_application(
        session,
        app_ats,
        root=root,
        snapshot=fake_ats_snapshot,
        enabled_adapters=["linkedin", "indeed"],
    )

    assert prev_ats_none.payload_sha256 == prev_ats_enabled.payload_sha256
    for prev_ats in (prev_ats_none, prev_ats_enabled):
        payload_ats = json.loads(prev_ats.payload_json)
        assert len(payload_ats["fields"]) == 2
        for f in payload_ats["fields"]:
            assert set(f.keys()) == {"key", "label", "required", "value", "source", "kind", "options", "sensitive"}
            assert f["kind"] == "text"
            assert f["options"] == []
            assert f["sensitive"] is False


# 7. profile_unsafe -> no browser
def test_7_profile_unsafe_no_browser(session, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    prof = tmp_path / "data" / "browser-profiles" / "linkedin"
    prof.mkdir(parents=True, mode=0o755, exist_ok=True)
    prof.chmod(0o755)  # Unsafe permission: not 0700!
    (prof / "dummy.txt").write_text("ok")

    app, job, cv_doc, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/12345"
    )

    # In prepare: profile_unsafe returns blocker without calling board_read
    called_read = False

    def fake_board_read(*args, **kwargs):
        nonlocal called_read
        called_read = True
        return FormSnapshot(adapter="linkedin", form_url=job.apply_url, fields=[], blocker=None)

    prev = prepare_application(session, app, root=root, enabled_adapters=["linkedin"], board_read=fake_board_read)
    assert prev.blocker == "profile_unsafe"
    assert not called_read

    # In submit_one: approved app where profile becomes unsafe before submission
    clean_prev = save_preview(
        session,
        app,
        {
            "adapter": "linkedin",
            "apply_url": job.apply_url,
            "fields": [{"key": "s1:name", "label": "Name", "required": True, "value": "A", "kind": "text", "options": []}],
            "files": [{"field": "resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}],
        },
        screenshot_path=None,
        blocker=None,
    )
    transition(session, app, Status.APPROVED, actor="user")
    appr = Approval(application_id=app.id, payload_sha256=clean_prev.payload_sha256, actor="user")
    session.add(appr)
    session.commit()

    called_submit = False

    def fake_board_submit(*args, **kwargs):
        nonlocal called_submit
        called_submit = True
        return SubmitOutcome("submitted", None, None)

    settings = ApplySettings(enabled_adapters=["linkedin"])
    res = submit_one(session, app, root=root, settings=settings, board_submit=fake_board_submit)
    assert res.outcome == "returned_to_review"
    assert res.reason == "profile_unsafe"
    assert not called_submit


# 8. board cap -> 4th approved linkedin app deferred, stays Approved
def test_8_board_daily_cap_defers_4th_app(session, engine, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")
    settings_file = tmp_path / "data" / "settings.json"
    save_settings(
        settings_file,
        Settings(application=ApplySettings(enabled_adapters=["linkedin"], daily_cap=10, min_gap_seconds=0)),
    )

    # Create 4 approved LinkedIn apps
    approved_apps = []
    for i in range(4):
        app, job, cv_doc, _ = setup_ready_app(
            session, make_job, root, source="linkedin", apply_url=f"https://www.linkedin.com/jobs/view/cap{i}"
        )
        prev = save_preview(
            session,
            app,
            {
                "adapter": "linkedin",
                "apply_url": job.apply_url,
                "fields": [{"key": "s1:first_name", "label": "First Name", "required": True, "value": "Alice", "kind": "text", "options": []}],
                "files": [{"field": "resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}],
            },
        )
        transition(session, app, Status.APPROVED, actor="user")
        appr = Approval(application_id=app.id, payload_sha256=prev.payload_sha256, actor="user")
        session.add(appr)
        approved_apps.append((app, appr))
    session.commit()

    def fake_submit(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        assert before_submit() is True
        receipt_to.write_bytes(b"receipt")
        return SubmitOutcome("submitted", None, receipt_to)

    results = run_pending(
        engine,
        root=root,
        settings_path=settings_file,
        board_submit=fake_submit,
    )
    # BOARD_DAILY_CAP is 3, so exactly 3 should submit
    assert len(results) == 3
    assert all(r.outcome == "submitted" for r in results)

    # 4th app must stay Approved
    session.refresh(approved_apps[3][0])
    assert approved_apps[3][0].status == Status.APPROVED

    # Audit log should show submit_deferred with board_cap
    audits = session.exec(select(AuditLog).where(AuditLog.action == "submit_deferred")).all()
    assert len(audits) >= 1
    assert any("board_cap" in str(a.detail_redacted) for a in audits)


# 9. one end-to-end fixture test: prepare -> approve -> run_pending against EA1 linkedin fixtures
#    with routed context -> exactly 1 POST, status Submitted, stray count asserted 0.
def test_9_e2e_fixture_linkedin_flow(session, engine, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    prof_dir = create_safe_profile(tmp_path / "data", "linkedin")

    app, job, cv_doc, cover_doc = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/10001"
    )

    seed_contact_facts(session)
    ans1 = VerifiedAnswer(key="s3:work_auth", question_pattern="authorized", answer="Yes")
    ans2 = VerifiedAnswer(key="s3:sponsorship", question_pattern="sponsorship", answer="No")
    session.add(ans1)
    session.add(ans2)
    session.commit()

    settings_file = tmp_path / "data" / "settings.json"
    save_settings(
        settings_file,
        Settings(application=ApplySettings(enabled_adapters=["linkedin"], min_gap_seconds=0)),
    )

    stray_requests: list[str] = []
    received_posts: list[dict] = []

    def handle_route(route):
        req = route.request
        url = req.url
        method = req.method
        parsed = urlparse(url)
        path = parsed.path
        host = (parsed.hostname or "").lower()

        if method == "POST":
            if host in {"www.linkedin.com", "linkedin.com"} and path in {"/linkedin/submit", "/fixture-discarded"}:
                received_posts.append({
                    "url": url,
                    "post_data": req.post_data,
                })
                route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="<html><body><h1>Application submitted</h1><p>Your application was sent</p></body></html>",
                )
                return
            stray_requests.append(f"{method} {url}")
            route.abort()
            return

        # GET
        if ("linkedin.com" in host or "linkedin" in url) and path.startswith("/jobs/view"):
            fixture_file = FIXTURES_DIR / "linkedin_job.html"
            if fixture_file.exists():
                route.fulfill(status=200, content_type="text/html", body=fixture_file.read_text(encoding="utf-8"))
                return

        stray_requests.append(f"{method} {url}")
        route.abort()

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(prof_dir), headless=True)
        context.route("**/*", handle_route)

        try:
            # Step 1: Prepare
            prev = prepare_application(
                session,
                app,
                root=root,
                enabled_adapters=["linkedin"],
                open_context=lambda: context,
            )
            assert prev.adapter == "linkedin"
            assert prev.blocker is None
            assert len(json.loads(prev.payload_json)["fields"]) > 0

            # Step 2: Approve
            application_preview.approve(session, app, prev.payload_sha256)
            session.refresh(app)
            assert app.status == Status.APPROVED

            # Step 3: Run pending
            def custom_board_submit(board, profile, *, form_url, fields, files, receipt_to, before_submit):
                return board_apply.submit_board(
                    board,
                    form_url,
                    fields=fields,
                    files=files,
                    receipt_to=receipt_to,
                    before_submit=before_submit,
                    open_context=lambda: context,
                )

            res = run_pending(
                engine,
                root=root,
                settings_path=settings_file,
                board_submit=custom_board_submit,
            )

            assert len(res) == 1
            assert res[0].outcome == "submitted"
            session.refresh(app)
            assert app.status == Status.SUBMITTED

            # Verify POST count and zero stray network traffic
            submit_posts = [p for p in received_posts if "/linkedin/submit" in p["url"]]
            assert len(submit_posts) == 1
            assert len(stray_requests) == 0

        finally:
            context.close()


# 10. prepare with board enabled and NO open_context passed: persistent context launcher records prof_dir
def test_10_prepare_board_no_open_context_uses_same_profile_dir(session, make_job, tmp_path, monkeypatch):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")
    seed_contact_facts(session)
    expected_prof = board_apply.profile_dir(tmp_path / "data", "linkedin").resolve()

    app, job, _, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/999"
    )

    recorded_paths = []
    from unittest.mock import MagicMock

    mock_playwright = MagicMock()
    mock_context = MagicMock()

    def fake_launch(user_data_dir, **kwargs):
        recorded_paths.append(Path(user_data_dir).resolve())
        return mock_context

    mock_playwright.chromium.launch_persistent_context.side_effect = fake_launch

    class FakeSyncPlaywright:
        def start(self):
            return mock_playwright

    import internship_agent.preparation as prep_mod
    monkeypatch.setattr(prep_mod, "sync_playwright", lambda: FakeSyncPlaywright())

    def fake_board_read(board, job_url, *, resolve, screenshot_to, open_context):
        screenshot_to.write_bytes(b"png")
        ctx = open_context()
        assert ctx == mock_context
        return FormSnapshot(
            adapter=board,
            form_url=job_url,
            fields=[FormField(key="s1:first_name", label="First Name", kind="text", required=True, options=[])],
            blocker=None,
        )

    prev = prepare_application(
        session,
        app,
        root=root,
        enabled_adapters=["linkedin"],
        board_read=fake_board_read,
        open_context=None,
    )

    assert len(recorded_paths) == 1
    assert recorded_paths[0] == expected_prof
    assert board_apply.check_profile(recorded_paths[0], tmp_path / "data") is None
    assert prev.adapter == "linkedin"
    assert prev.blocker is None
    assert mock_context.close.called
    assert mock_playwright.stop.called


# 11. a fake board_read raising TypeError is called exactly once
def test_11_prepare_board_type_error_called_once(session, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")

    app, job, _, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/1000"
    )

    call_count = 0

    def fake_board_read_raises(board, job_url, *, resolve, screenshot_to, open_context=None):
        nonlocal call_count
        call_count += 1
        raise TypeError("simulated TypeError inside board_read")

    with pytest.raises(TypeError, match="simulated TypeError"):
        prepare_application(
            session,
            app,
            root=root,
            enabled_adapters=["linkedin"],
            board_read=fake_board_read_raises,
            open_context=lambda: None,
        )

    assert call_count == 1


# 12. board cap test for indeed -> 4th approved indeed app deferred, stays Approved
def test_board_daily_cap_defers_4th_app_indeed(session, engine, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "indeed")
    settings_file = tmp_path / "data" / "settings.json"
    save_settings(
        settings_file,
        Settings(application=ApplySettings(enabled_adapters=["indeed"], daily_cap=10, min_gap_seconds=0)),
    )

    # Create 4 approved Indeed apps
    approved_apps = []
    for i in range(4):
        app, job, cv_doc, _ = setup_ready_app(
            session, make_job, root, source="indeed", apply_url=f"https://www.indeed.com/viewjob?jk=cap{i}"
        )
        prev = save_preview(
            session,
            app,
            {
                "adapter": "indeed",
                "apply_url": job.apply_url,
                "fields": [{"key": "s1:full_name", "label": "Full Name", "required": True, "value": "Bob Jones", "kind": "text", "options": []}],
                "files": [{"field": "resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}],
            },
        )
        transition(session, app, Status.APPROVED, actor="user")
        appr = Approval(application_id=app.id, payload_sha256=prev.payload_sha256, actor="user")
        session.add(appr)
        approved_apps.append((app, appr))
    session.commit()

    def fake_submit(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        assert before_submit() is True
        receipt_to.write_bytes(b"receipt")
        return SubmitOutcome("submitted", None, receipt_to)

    results = run_pending(
        engine,
        root=root,
        settings_path=settings_file,
        board_submit=fake_submit,
    )
    # BOARD_DAILY_CAP is 3, so exactly 3 should submit
    assert len(results) == 3
    assert all(r.outcome == "submitted" for r in results)

    # 4th app must stay Approved
    session.refresh(approved_apps[3][0])
    assert approved_apps[3][0].status == Status.APPROVED

    # Audit log should show submit_deferred with board_cap
    audits = session.exec(select(AuditLog).where(AuditLog.action == "submit_deferred")).all()
    assert len(audits) >= 1
    assert any("board_cap" in str(a.detail_redacted) for a in audits)


# 13. End-to-end prepare -> approve -> run_pending fixture test for indeed (same-tab)
def test_e2e_fixture_indeed_same_tab_flow(session, engine, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    prof_dir = create_safe_profile(tmp_path / "data", "indeed")

    app, job, cv_doc, cover_doc = setup_ready_app(
        session, make_job, root, source="indeed", apply_url="https://www.indeed.com/viewjob?jk=e2e_indeed"
    )

    seed_contact_facts(session)
    ans1 = VerifiedAnswer(key="s3:experience", question_pattern="Years of relevant experience", answer="3 years")
    ans2 = VerifiedAnswer(key="experience", question_pattern="experience", answer="3 years")
    session.add(ans1)
    session.add(ans2)
    session.commit()

    settings_file = tmp_path / "data" / "settings.json"
    save_settings(
        settings_file,
        Settings(application=ApplySettings(enabled_adapters=["indeed"], min_gap_seconds=0)),
    )

    stray_requests: list[str] = []
    received_posts: list[dict] = []

    def handle_route(route):
        req = route.request
        url = req.url
        method = req.method
        parsed = urlparse(url)
        path = parsed.path
        host = (parsed.hostname or "").lower()

        if method == "POST":
            if host in {"www.indeed.com", "indeed.com"} and path in {"/indeed/submit", "/fixture-discarded"}:
                received_posts.append({
                    "url": url,
                    "post_data": req.post_data,
                })
                route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="<html><body><h1>Application submitted</h1><p>Your application was sent</p></body></html>",
                )
                return
            stray_requests.append(f"{method} {url}")
            route.abort()
            return

        # GET
        if ("indeed.com" in host or "indeed" in url):
            if path == "/viewjob":
                fixture_file = FIXTURES_DIR / "indeed_job.html"
            elif path == "/apply/step1":
                fixture_file = FIXTURES_DIR / "indeed_apply_1.html"
            elif path == "/apply/step2":
                fixture_file = FIXTURES_DIR / "indeed_apply_2.html"
            elif path == "/apply/step3":
                fixture_file = FIXTURES_DIR / "indeed_apply_3.html"
            elif path == "/cancel":
                route.fulfill(status=200, content_type="text/html", body="<html><body>Cancelled</body></html>")
                return
            else:
                fixture_file = None

            if fixture_file and fixture_file.exists():
                route.fulfill(status=200, content_type="text/html", body=fixture_file.read_text(encoding="utf-8"))
                return

        stray_requests.append(f"{method} {url}")
        route.abort()

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(prof_dir), headless=True)
        context.route("**/*", handle_route)

        try:
            # Step 1: Prepare
            prev = prepare_application(
                session,
                app,
                root=root,
                enabled_adapters=["indeed"],
                open_context=lambda: context,
            )
            assert prev.adapter == "indeed"
            assert prev.blocker is None
            assert len(json.loads(prev.payload_json)["fields"]) > 0

            # Step 2: Approve
            application_preview.approve(session, app, prev.payload_sha256)
            session.refresh(app)
            assert app.status == Status.APPROVED

            # Step 3: Run pending
            def custom_board_submit(board, profile, *, form_url, fields, files, receipt_to, before_submit):
                return board_apply.submit_board(
                    board,
                    form_url,
                    fields=fields,
                    files=files,
                    receipt_to=receipt_to,
                    before_submit=before_submit,
                    open_context=lambda: context,
                )

            res = run_pending(
                engine,
                root=root,
                settings_path=settings_file,
                board_submit=custom_board_submit,
            )

            assert len(res) == 1
            assert res[0].outcome == "submitted"
            session.refresh(app)
            assert app.status == Status.SUBMITTED

            # Verify exactly 1 POST to /indeed/submit and 0 stray network requests
            submit_posts = [p for p in received_posts if "/indeed/submit" in p["url"]]
            assert len(submit_posts) == 1
            assert len(stray_requests) == 0

        finally:
            context.close()


# 14. Claim with newer preview present: ATS and LinkedIn
def test_claim_fails_if_newer_preview_present_ats(session, engine, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    settings_file = tmp_path / "data" / "settings.json"
    save_settings(settings_file, Settings(application=ApplySettings(enabled_adapters=["greenhouse"], min_gap_seconds=0)))

    app, job, cv_doc, _ = setup_ready_app(
        session, make_job, root, source="greenhouse", apply_url="https://boards.greenhouse.io/acme/jobs/123"
    )

    prev = save_preview(
        session,
        app,
        {
            "adapter": "greenhouse",
            "apply_url": job.apply_url,
            "fields": [{"key": "first_name", "label": "First Name", "required": True, "value": "Alice"}],
            "files": [{"field": "resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}],
        },
    )
    transition(session, app, Status.APPROVED, actor="user")
    appr = Approval(application_id=app.id, payload_sha256=prev.payload_sha256, actor="user")
    session.add(appr)
    session.commit()

    called_before_submit = []

    def fake_browser_submit(form_url, fields, files, receipt_to, before_submit):
        # Simulate newer preview created before claim() / before_submit() is called
        with Session(engine) as s:
            save_preview(
                s,
                app.id,
                {
                    "adapter": "greenhouse",
                    "apply_url": job.apply_url,
                    "fields": [{"key": "first_name", "label": "First Name", "required": True, "value": "Alicia"}],
                    "files": [{"field": "resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}],
                },
            )

        ok = before_submit()
        called_before_submit.append(ok)
        assert ok is False
        return SubmitOutcome("not_claimed", None, None)

    results = run_pending(
        engine,
        root=root,
        settings_path=settings_file,
        browser_submit=fake_browser_submit,
    )

    assert len(called_before_submit) == 1
    assert called_before_submit[0] is False
    assert len(results) == 1
    assert results[0].outcome == "skipped"
    session.refresh(app)
    assert app.status != Status.SUBMITTED


def test_claim_fails_if_newer_preview_present_linkedin(session, engine, make_job, tmp_path):
    root = tmp_path / "data" / "documents"
    create_safe_profile(tmp_path / "data", "linkedin")
    settings_file = tmp_path / "data" / "settings.json"
    save_settings(settings_file, Settings(application=ApplySettings(enabled_adapters=["linkedin"], min_gap_seconds=0)))

    app, job, cv_doc, _ = setup_ready_app(
        session, make_job, root, source="linkedin", apply_url="https://www.linkedin.com/jobs/view/999"
    )

    prev = save_preview(
        session,
        app,
        {
            "adapter": "linkedin",
            "apply_url": job.apply_url,
            "fields": [{"key": "s1:first_name", "label": "First Name", "required": True, "value": "Alice", "kind": "text", "options": []}],
            "files": [{"field": "resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}],
        },
    )
    transition(session, app, Status.APPROVED, actor="user")
    appr = Approval(application_id=app.id, payload_sha256=prev.payload_sha256, actor="user")
    session.add(appr)
    session.commit()

    called_before_submit = []

    def fake_board_submit(board, profile, *, form_url, fields, files, receipt_to, before_submit):
        # Simulate newer preview created before claim() / before_submit() is called
        with Session(engine) as s:
            save_preview(
                s,
                app.id,
                {
                    "adapter": "linkedin",
                    "apply_url": job.apply_url,
                    "fields": [{"key": "s1:first_name", "label": "First Name", "required": True, "value": "Alicia", "kind": "text", "options": []}],
                    "files": [{"field": "resume", "kind": "cv", "document_id": cv_doc.id, "sha256": cv_doc.sha256}],
                },
            )

        ok = before_submit()
        called_before_submit.append(ok)
        assert ok is False
        return SubmitOutcome("not_claimed", None, None)

    results = run_pending(
        engine,
        root=root,
        settings_path=settings_file,
        board_submit=fake_board_submit,
    )

    assert len(called_before_submit) == 1
    assert called_before_submit[0] is False
    assert len(results) == 1
    assert results[0].outcome == "skipped"
    session.refresh(app)
    assert app.status != Status.SUBMITTED


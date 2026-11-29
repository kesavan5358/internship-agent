"""Tests for board_apply: LinkedIn Easy Apply and Indeed Apply multi-step wizard engine."""
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import BrowserContext, Locator, sync_playwright

from internship_agent.board_apply import (
    BOARD_DAILY_CAP,
    BOARD_HEADLESS,
    BOARDS,
    _check_submission_success,
    board_for,
    check_profile,
    detect_blocker,
    profile_dir,
    read_board,
    submit_board,
)
from internship_agent.browser_forms import FormField, FormSnapshot

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import browser_login

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "boards"


@dataclass
class RoutedContextResult:
    context: BrowserContext
    stray_requests: list[str]
    received_posts: list[dict]
    received_discards: list[str]


def create_test_cv(tmp_path: Path) -> Path:
    cv_path = tmp_path / "test_resume.pdf"
    cv_path.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\nxref\n0 2\ntrailer<</Root 1 0 R>>\n%%EOF\n")
    return cv_path


def make_routed_context(playwright, tmp_path: Path, board: str = "linkedin") -> RoutedContextResult:
    prof = tmp_path / "browser-profiles" / board
    prof.mkdir(parents=True, mode=0o700, exist_ok=True)
    prof.chmod(0o700)
    context = playwright.chromium.launch_persistent_context(str(prof), headless=True)

    stray_requests: list[str] = []
    received_posts: list[dict] = []
    received_discards: list[str] = []

    def handle_route(route):
        req = route.request
        url = req.url
        method = req.method
        parsed = urlparse(url)
        path = parsed.path
        host = (parsed.hostname or "").lower()

        if method == "POST":
            # Exact fixture submit endpoints on fixture board hosts only (R4, F2)
            if host in {"www.linkedin.com", "linkedin.com", "www.indeed.com", "indeed.com"} and path in {"/linkedin/submit", "/indeed/submit", "/indeed/upload"}:
                received_posts.append({
                    "url": url,
                    "post_data": req.post_data,
                    "post_data_buffer": req.post_data_buffer,
                    "headers": req.headers,
                })
                if "no-confirm" in url:
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="<html><body><h1>Error</h1><p>Submission failed</p></body></html>",
                    )
                else:
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="<html><body><h1>Application submitted</h1><p>Your application was sent</p></body></html>",
                    )
                return
            elif host in {"www.linkedin.com", "linkedin.com", "www.indeed.com", "indeed.com"} and path == "/fixture-discarded":
                received_discards.append(url)
                route.fulfill(status=200, content_type="text/plain", body="OK")
                return
            else:
                stray_requests.append(f"{method} {url}")
                route.abort()
                return

        # Handle GET requests
        fixture_file = None

        if "linkedin.com" in host or "linkedin" in url:
            if path == "/jobs/view/expired":
                fixture_file = "linkedin_job_expired.html"
            elif path == "/jobs/view/changed":
                fixture_file = "linkedin_changed.html"
            elif path == "/jobs/view/typeahead":
                fixture_file = "linkedin_typeahead.html"
            elif path in {"/login", "/authwall"}:
                fixture_file = "linkedin_login.html"
            elif path == "/captcha":
                fixture_file = "linkedin_captcha.html"
            elif path in {"/checkpoint", "/checkpoint/challenge"}:
                fixture_file = "linkedin_checkpoint.html"
            elif path.startswith("/jobs/view"):
                fixture_file = "linkedin_job.html"
        elif "indeed.com" in host or "indeed" in url:
            if "expired" in url:
                if "/login" in path or "/auth" in path:
                    fixture_file = "indeed_login.html"
                else:
                    fixture_file = "indeed_job_expired.html"
            elif "changed" in url:
                if "/apply/step2" in path:
                    fixture_file = "indeed_apply_2_changed.html"
                elif "/apply/step1" in path:
                    fixture_file = "indeed_apply_1_changed.html"
                elif path == "/apply/step3":
                    fixture_file = "indeed_apply_3.html"
                else:
                    fixture_file = "indeed_job_changed.html"
            elif "unsupported" in url:
                if "/apply/" in path:
                    fixture_file = "indeed_apply_unsupported.html"
                else:
                    fixture_file = "indeed_job_unsupported.html"
            elif "newtab" in url:
                fixture_file = "indeed_job_newtab.html"
            elif path == "/viewjob":
                fixture_file = "indeed_job.html"
            elif path == "/apply/step1":
                fixture_file = "indeed_apply_1.html"
            elif path == "/apply/step2":
                fixture_file = "indeed_apply_2.html"
            elif path == "/apply/step3":
                fixture_file = "indeed_apply_3.html"
            elif path in {"/login", "/auth"}:
                fixture_file = "indeed_login.html"
            elif path == "/captcha":
                fixture_file = "indeed_captcha.html"
            elif path in {"/checkpoint", "/challenge"}:
                fixture_file = "indeed_checkpoint.html"

        if path == "/cancel":
            route.fulfill(status=200, content_type="text/html", body="<html><body>Cancelled</body></html>")
            return

        if "recaptcha" in url or "google.com/recaptcha" in url or "recaptcha.net" in url:
            route.fulfill(status=200, content_type="text/html", body="<html><body>reCAPTCHA</iframe></html>")
            return

        if fixture_file:
            path_file = FIXTURES_DIR / fixture_file
            if path_file.exists():
                route.fulfill(status=200, content_type="text/html", body=path_file.read_text(encoding="utf-8"))
                return

        stray_requests.append(f"{method} {url}")
        route.abort()

    context.route("**/*", handle_route)
    return RoutedContextResult(
        context=context,
        stray_requests=stray_requests,
        received_posts=received_posts,
        received_discards=received_discards,
    )


# 1. read: linkedin + indeed (same-tab AND new-tab variants) read all steps, keys carry step index, zero submit POST, linkedin modal discarded
def test_read_linkedin(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        screenshot_to = tmp_path / "screenshots" / "linkedin_preview.png"

        def resolve(f: FormField) -> str | None:
            if "first_name" in f.key:
                return "Alice"
            if "last_name" in f.key:
                return "Smith"
            if "email" in f.key:
                return "alice@example.com"
            if "phone" in f.key:
                return "+971501234567"
            if "resume" in f.key:
                return "dummy_cv.pdf"
            if "work_auth" in f.key:
                return "Yes"
            if "sponsorship" in f.key:
                return "No"
            return "Answer"

        snapshot = read_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/100",
            resolve=resolve,
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )

        assert snapshot.adapter == "linkedin"
        assert snapshot.blocker is None
        assert screenshot_to.exists() and screenshot_to.stat().st_size > 0

        # Keys carry step index
        step_prefixes = {f.key.split(":")[0] for f in snapshot.fields}
        assert "s1" in step_prefixes
        assert "s2" in step_prefixes
        assert "s3" in step_prefixes

        field_keys = [f.key for f in snapshot.fields]
        assert "s1:first_name" in field_keys
        assert "s1:last_name" in field_keys
        assert "s1:email" in field_keys
        assert "s1:phone" in field_keys
        assert "s2:resume" in field_keys
        assert "s3:work_auth" in field_keys
        assert "s3:sponsorship" in field_keys

        # Zero submit POST
        assert len(routed.received_posts) == 0

        # LinkedIn modal discarded on the SAME page object used by read_board
        assert len(routed.context.pages) > 0
        page = routed.context.pages[0]
        assert page.evaluate("() => window.__fixture_discarded === true")
        modal_loc = page.locator(".jobs-easy-apply-modal")
        assert modal_loc.count() == 0 or not modal_loc.first.is_visible()
        assert len(routed.received_discards) == 1

        # Zero stray requests
        assert len(routed.stray_requests) == 0
        routed.context.close()


def test_read_indeed_same_tab(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        screenshot_to = tmp_path / "screenshots" / "indeed_preview.png"

        def resolve(f: FormField) -> str | None:
            if "full_name" in f.key:
                return "Bob Jones"
            if "email" in f.key:
                return "bob@example.com"
            if "phone" in f.key:
                return "+971509876543"
            if "resume" in f.key:
                return "dummy_cv.pdf"
            if "experience" in f.key:
                return "2"
            return "Test"

        snapshot = read_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=123",
            resolve=resolve,
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )

        assert snapshot.adapter == "indeed"
        assert snapshot.blocker is None
        assert screenshot_to.exists() and screenshot_to.stat().st_size > 0

        # Keys carry step index
        field_keys = [f.key for f in snapshot.fields]
        assert "s1:full_name" in field_keys
        assert "s1:email" in field_keys
        assert "s1:phone_number" in field_keys
        assert "s2:resume" in field_keys
        assert "s3:experience" in field_keys

        # Zero submit POST
        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0

        # Indeed same-tab: application page was discarded (navigated away / cancelled)
        assert len(routed.context.pages) > 0
        page = routed.context.pages[0]
        assert "/cancel" in page.url or "Cancelled" in page.content()

        routed.context.close()


def test_read_indeed_new_tab(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        screenshot_to = tmp_path / "screenshots" / "indeed_newtab_preview.png"

        def resolve(f: FormField) -> str | None:
            if "full_name" in f.key:
                return "Bob Jones"
            if "email" in f.key:
                return "bob@example.com"
            if "phone" in f.key:
                return "+971509876543"
            if "resume" in f.key:
                return "dummy_cv.pdf"
            if "experience" in f.key:
                return "2"
            return "Test"

        snapshot = read_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=newtab",
            resolve=resolve,
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )

        assert snapshot.adapter == "indeed"
        assert snapshot.blocker is None
        assert screenshot_to.exists() and screenshot_to.stat().st_size > 0

        field_keys = [f.key for f in snapshot.fields]
        assert "s1:full_name" in field_keys
        assert "s2:resume" in field_keys
        assert "s3:experience" in field_keys

        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0

        # Indeed new-tab: application tab was closed
        assert len(routed.context.pages) == 1
        page = routed.context.pages[0]
        assert "newtab" in page.url

        routed.context.close()


# 2. missing_answer stops
def test_missing_answer_stops(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        screenshot_to = tmp_path / "screenshots" / "missing_answer.png"

        # Missing answer on phone in step 1
        def resolve(f: FormField) -> str | None:
            if "phone" in f.key:
                return None
            return "SomeValue"

        snapshot = read_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/100",
            resolve=resolve,
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )

        assert snapshot.blocker == "missing_answer"
        # Fields read so far are kept!
        field_keys = [f.key for f in snapshot.fields]
        assert "s1:first_name" in field_keys
        assert "s1:phone" in field_keys
        # Step 2 fields were not reached
        assert not any(k.startswith("s2:") for k in field_keys)

        assert len(routed.received_posts) == 0

        # Discard on same page asserted for missing_answer
        assert len(routed.context.pages) > 0
        page = routed.context.pages[0]
        assert page.evaluate("() => window.__fixture_discarded === true")
        modal_loc = page.locator(".jobs-easy-apply-modal")
        assert modal_loc.count() == 0 or not modal_loc.first.is_visible()
        assert len(routed.received_discards) == 1

        assert len(routed.stray_requests) == 0
        routed.context.close()


# 3. unsupported_field
def test_unsupported_field(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        screenshot_to = tmp_path / "screenshots" / "unsupported_field.png"

        snapshot = read_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/typeahead",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )

        assert snapshot.blocker == "unsupported_field"
        # Fields from steps before the unsupported widget are kept
        field_keys = [f.key for f in snapshot.fields]
        assert "s1:first_name" in field_keys
        assert "s2:resume" in field_keys

        assert len(routed.received_posts) == 0

        # Discard on same page asserted for unsupported_field
        assert len(routed.context.pages) > 0
        page = routed.context.pages[0]
        assert page.evaluate("() => window.__fixture_discarded === true")
        modal_loc = page.locator(".jobs-easy-apply-modal")
        assert modal_loc.count() == 0 or not modal_loc.first.is_visible()
        assert len(routed.received_discards) == 1

        assert len(routed.stray_requests) == 0
        routed.context.close()


# 4. login/captcha/mfa blockers (LinkedIn)
def test_blockers_linkedin(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        screenshot_to = tmp_path / "screenshots" / "blocker_li.png"

        # Login blocker
        snap_login = read_board(
            "linkedin",
            "https://www.linkedin.com/login",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )
        assert snap_login.blocker == "login"

        # Captcha blocker
        snap_captcha = read_board(
            "linkedin",
            "https://www.linkedin.com/captcha",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )
        assert snap_captcha.blocker == "captcha"

        # MFA blocker
        snap_mfa = read_board(
            "linkedin",
            "https://www.linkedin.com/checkpoint",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )
        assert snap_mfa.blocker == "mfa"

        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


# R5: login/captcha/mfa blockers for Indeed
def test_blockers_indeed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        screenshot_to = tmp_path / "screenshots" / "blocker_indeed.png"
        receipt_to = tmp_path / "receipts" / "blocker_indeed_receipt.png"

        # Indeed Login blocker
        snap_login = read_board(
            "indeed",
            "https://www.indeed.com/login",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )
        assert snap_login.blocker == "login"

        # Indeed Captcha blocker
        snap_captcha = read_board(
            "indeed",
            "https://www.indeed.com/captcha",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )
        assert snap_captcha.blocker == "captcha"

        # Indeed MFA blocker
        snap_mfa = read_board(
            "indeed",
            "https://www.indeed.com/checkpoint",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )
        assert snap_mfa.blocker == "mfa"

        # Submit on blocker returns blocked, 0 POST
        outcome = submit_board(
            "indeed",
            "https://www.indeed.com/login",
            fields=[],
            files={},
            receipt_to=receipt_to,
            before_submit=lambda: True,
            open_context=lambda: routed.context,
        )
        assert outcome.status == "blocked"
        assert outcome.blocker == "login"

        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


# 5. submit happy path both boards (indeed incl. new-tab variant)
def test_submit_happy_path_linkedin(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        receipt_to = tmp_path / "receipts" / "linkedin_receipt.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:first_name", "kind": "text", "required": True, "options": [], "value": "Alice"},
            {"key": "s1:last_name", "kind": "text", "required": True, "options": [], "value": "Smith"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "alice@example.com"},
            {"key": "s1:phone", "kind": "tel", "required": True, "options": [], "value": "+971501234567"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:work_auth", "kind": "select", "required": True, "options": ["Yes", "No"], "value": "Yes"},
            {"key": "s3:sponsorship", "kind": "radio", "required": True, "options": ["Yes", "No"], "value": "No"},
        ]
        files = {"s2:resume": cv_file}

        before_submit_events = []

        def before_submit():
            # R3: Verify before_submit was called only AFTER the last step's fields were filled
            page = routed.context.pages[0]
            work_auth_val = page.locator("#work_auth").input_value()
            sponsorship_checked = page.locator('input[name="sponsorship"]:checked').get_attribute("value")
            before_submit_events.append({
                "work_auth": work_auth_val,
                "sponsorship": sponsorship_checked,
            })
            return True

        outcome = submit_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/100",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=before_submit,
            open_context=lambda: routed.context,
        )

        assert outcome.status == "submitted"
        assert outcome.blocker is None
        assert receipt_to.exists() and receipt_to.stat().st_size > 0

        # exactly 1 POST
        assert len(routed.received_posts) == 1
        post = routed.received_posts[0]
        post_raw = post["post_data"] or ""
        assert "+971501234567" in post_raw
        assert "Alice" in post_raw
        assert "test_resume.pdf" in post_raw
        # follow-company checkbox was unchecked
        assert "follow-company" not in post_raw or "false" in post_raw.lower()

        # before_submit called once AFTER all steps filled (order verified)
        assert len(before_submit_events) == 1
        assert before_submit_events[0]["work_auth"] == "Yes"
        assert before_submit_events[0]["sponsorship"] == "No"

        assert len(routed.stray_requests) == 0
        routed.context.close()


def test_submit_happy_path_indeed_same_tab(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        receipt_to = tmp_path / "receipts" / "indeed_receipt.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:full_name", "kind": "text", "required": True, "options": [], "value": "Bob Jones"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "bob@example.com"},
            {"key": "s1:phone_number", "kind": "tel", "required": True, "options": [], "value": "+971509876543"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:experience", "kind": "text", "required": True, "options": [], "value": "3 years"},
        ]
        files = {"s2:resume": cv_file}

        before_submit_events = []

        def before_submit():
            before_submit_events.append("called")
            return True

        outcome = submit_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=123",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=before_submit,
            open_context=lambda: routed.context,
        )

        assert outcome.status == "submitted"
        assert receipt_to.exists() and receipt_to.stat().st_size > 0
        assert len(routed.received_posts) == 1
        post = routed.received_posts[0]
        post_raw = post["post_data"] or ""
        parsed_post = parse_qs(post_raw)
        # R3: posted values equal approved values AND uploaded resume file name appears in posted data
        assert parsed_post.get("full_name") == ["Bob Jones"]
        assert parsed_post.get("email") == ["bob@example.com"]
        assert parsed_post.get("phone_number") == ["+971509876543"]
        assert parsed_post.get("experience") == ["3 years"]
        assert parsed_post.get("resume") == ["test_resume.pdf"]
        assert "test_resume.pdf" in post_raw

        assert len(before_submit_events) == 1
        assert len(routed.stray_requests) == 0
        routed.context.close()


def test_submit_happy_path_indeed_new_tab(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        receipt_to = tmp_path / "receipts" / "indeed_newtab_receipt.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:full_name", "kind": "text", "required": True, "options": [], "value": "Bob Jones"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "bob@example.com"},
            {"key": "s1:phone_number", "kind": "tel", "required": True, "options": [], "value": "+971509876543"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:experience", "kind": "text", "required": True, "options": [], "value": "3 years"},
        ]
        files = {"s2:resume": cv_file}

        before_submit_events = []

        outcome = submit_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=newtab",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: (before_submit_events.append(True) or True),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "submitted"
        assert receipt_to.exists() and receipt_to.stat().st_size > 0
        assert len(routed.received_posts) == 1
        post = routed.received_posts[0]
        post_raw = post["post_data"] or ""
        parsed_post = parse_qs(post_raw)
        # R3: posted values equal approved values AND uploaded resume file name appears in posted data
        assert parsed_post.get("full_name") == ["Bob Jones"]
        assert parsed_post.get("email") == ["bob@example.com"]
        assert parsed_post.get("phone_number") == ["+971509876543"]
        assert parsed_post.get("experience") == ["3 years"]
        assert parsed_post.get("resume") == ["test_resume.pdf"]
        assert "test_resume.pdf" in post_raw

        assert len(before_submit_events) == 1
        assert len(routed.stray_requests) == 0
        routed.context.close()


# 6. form_changed -> 0 POST, before_submit not called
def test_form_changed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        receipt_to = tmp_path / "receipts" / "form_changed.png"
        cv_file = create_test_cv(tmp_path)

        # Approved fields omit s2:github which is required in linkedin_changed.html
        approved_fields = [
            {"key": "s1:first_name", "kind": "text", "required": True, "options": [], "value": "Alice"},
            {"key": "s1:last_name", "kind": "text", "required": True, "options": [], "value": "Smith"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "alice@example.com"},
            {"key": "s1:phone", "kind": "tel", "required": True, "options": [], "value": "+971501234567"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:work_auth", "kind": "select", "required": True, "options": ["Yes", "No"], "value": "Yes"},
            {"key": "s3:sponsorship", "kind": "radio", "required": True, "options": ["Yes", "No"], "value": "No"},
        ]
        files = {"s2:resume": cv_file}
        before_submit_called = []

        outcome = submit_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/changed",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: before_submit_called.append(True),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "form_changed"
        assert len(routed.received_posts) == 0
        assert len(before_submit_called) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


# 7. fill_failed (radio value not an option) -> 0 POST, not claimed
def test_fill_failed_radio_invalid_option(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        receipt_to = tmp_path / "receipts" / "fill_failed.png"
        cv_file = create_test_cv(tmp_path)

        # Sponsorship radio value is "Maybe" which is not an option ("Yes", "No")
        approved_fields = [
            {"key": "s1:first_name", "kind": "text", "required": True, "options": [], "value": "Alice"},
            {"key": "s1:last_name", "kind": "text", "required": True, "options": [], "value": "Smith"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "alice@example.com"},
            {"key": "s1:phone", "kind": "tel", "required": True, "options": [], "value": "+971501234567"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:work_auth", "kind": "select", "required": True, "options": ["Yes", "No"], "value": "Yes"},
            {"key": "s3:sponsorship", "kind": "radio", "required": True, "options": ["Yes", "No"], "value": "Maybe"},
        ]
        files = {"s2:resume": cv_file}
        before_submit_called = []

        outcome = submit_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/100",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: before_submit_called.append(True),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "fill_failed"
        assert len(routed.received_posts) == 0
        assert len(before_submit_called) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


# R2: Exception during fill -> fill_failed, before_submit not called, 0 POST
def test_fill_failed_on_exception(tmp_path, monkeypatch):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        receipt_to = tmp_path / "receipts" / "fill_failed_exc.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:first_name", "kind": "text", "required": True, "options": [], "value": "Alice"},
            {"key": "s1:last_name", "kind": "text", "required": True, "options": [], "value": "Smith"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "alice@example.com"},
            {"key": "s1:phone", "kind": "tel", "required": True, "options": [], "value": "+971501234567"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:work_auth", "kind": "select", "required": True, "options": ["Yes", "No"], "value": "Yes"},
            {"key": "s3:sponsorship", "kind": "radio", "required": True, "options": ["Yes", "No"], "value": "No"},
        ]
        files = {"s2:resume": cv_file}
        before_submit_called = []

        # Monkeypatch Locator.check to simulate exception during radio check in step 3
        orig_check = Locator.check

        def mock_check(self, *args, **kwargs):
            raise RuntimeError("Simulated locator check failure")

        monkeypatch.setattr(Locator, "check", mock_check)

        outcome = submit_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/100",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: before_submit_called.append(True),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "fill_failed"
        assert "Simulated locator check failure" in (outcome.blocker or "")
        assert receipt_to.exists() and receipt_to.stat().st_size > 0
        assert len(before_submit_called) == 0
        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


# 8. before_submit False -> not_claimed, 0 POST
def test_before_submit_false_not_claimed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        receipt_to = tmp_path / "receipts" / "not_claimed.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:first_name", "kind": "text", "required": True, "options": [], "value": "Alice"},
            {"key": "s1:last_name", "kind": "text", "required": True, "options": [], "value": "Smith"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "alice@example.com"},
            {"key": "s1:phone", "kind": "tel", "required": True, "options": [], "value": "+971501234567"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:work_auth", "kind": "select", "required": True, "options": ["Yes", "No"], "value": "Yes"},
            {"key": "s3:sponsorship", "kind": "radio", "required": True, "options": ["Yes", "No"], "value": "No"},
        ]
        files = {"s2:resume": cv_file}
        before_submit_called = []

        outcome = submit_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/100",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: (before_submit_called.append(True) or False),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "not_claimed"
        assert len(before_submit_called) == 1
        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


# 9. confirmation missing -> unconfirmed
def test_confirmation_missing_unconfirmed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        receipt_to = tmp_path / "receipts" / "unconfirmed.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:first_name", "kind": "text", "required": True, "options": [], "value": "Alice"},
            {"key": "s1:last_name", "kind": "text", "required": True, "options": [], "value": "Smith"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "alice@example.com"},
            {"key": "s1:phone", "kind": "tel", "required": True, "options": [], "value": "+971501234567"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:work_auth", "kind": "select", "required": True, "options": ["Yes", "No"], "value": "Yes"},
            {"key": "s3:sponsorship", "kind": "radio", "required": True, "options": ["Yes", "No"], "value": "No"},
        ]
        files = {"s2:resume": cv_file}

        # Submitting to url with no-confirm causes endpoint to return error HTML
        outcome = submit_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/no-confirm",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: True,
            open_context=lambda: routed.context,
        )

        assert outcome.status == "unconfirmed"
        assert len(routed.received_posts) == 1
        assert len(routed.stray_requests) == 0
        routed.context.close()


# 10. check_profile cases (missing, symlink, outside, 0o755)
def test_check_profile_cases(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    data_dir.chmod(0o700)

    # Missing profile dir
    missing_prof = data_dir / "browser-profiles" / "missing"
    assert check_profile(missing_prof, data_dir) == "login"

    # Empty profile dir
    empty_prof = data_dir / "browser-profiles" / "empty"
    empty_prof.mkdir(parents=True, mode=0o700, exist_ok=True)
    empty_prof.chmod(0o700)
    assert check_profile(empty_prof, data_dir) == "login"

    # 0o755 mode profile dir
    unsafe_mode_prof = data_dir / "browser-profiles" / "mode755"
    unsafe_mode_prof.mkdir(parents=True, mode=0o755, exist_ok=True)
    unsafe_mode_prof.chmod(0o755)
    (unsafe_mode_prof / "data.txt").write_text("sample")
    assert check_profile(unsafe_mode_prof, data_dir) == "profile_unsafe"

    # Symlink profile dir
    target_dir = tmp_path / "external_target"
    target_dir.mkdir(mode=0o700, exist_ok=True)
    (target_dir / "data.txt").write_text("sample")
    symlink_prof = data_dir / "browser-profiles" / "symlink"
    symlink_prof.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    symlink_prof.symlink_to(target_dir)
    assert check_profile(symlink_prof, data_dir) == "profile_unsafe"

    # Outside data_dir
    outside_prof = tmp_path / "outside_profile"
    outside_prof.mkdir(mode=0o700, exist_ok=True)
    (outside_prof / "data.txt").write_text("sample")
    assert check_profile(outside_prof, data_dir) == "profile_unsafe"

    # Valid profile dir
    valid_prof = data_dir / "browser-profiles" / "valid"
    valid_prof.mkdir(parents=True, mode=0o700, exist_ok=True)
    valid_prof.chmod(0o700)
    (valid_prof / "data.txt").write_text("sample")
    assert check_profile(valid_prof, data_dir) is None


# 11. board_for
def test_board_for():
    assert board_for("https://www.linkedin.com/jobs/view/12345") == "linkedin"
    assert board_for("https://linkedin.com/jobs/view/12345") == "linkedin"
    assert board_for("https://ae.indeed.com/viewjob?jk=abcdef") == "indeed"
    assert board_for("https://www.indeed.com/jobs?q=engineer") == "indeed"
    assert board_for("https://indeed.com/viewjob?jk=123") == "indeed"
    assert board_for("https://boards.greenhouse.io/acme/jobs/123") is None
    assert board_for("https://jobs.lever.co/acme/123") is None
    assert board_for("") is None
    assert board_for(None) is None


# 12. browser_login refuses unknown board (call main with argv, no browser launched)
def test_browser_login_refuses_unknown_board():
    code_unknown = browser_login.main(["browser_login.py", "unsupported_board"])
    assert code_unknown == 2

    code_missing = browser_login.main(["browser_login.py"])
    assert code_missing == 2


# Profile busy handling in read_board and submit_board
def test_profile_busy(tmp_path):
    screenshot_to = tmp_path / "screenshots" / "busy.png"
    receipt_to = tmp_path / "receipts" / "busy_receipt.png"

    def busy_open():
        raise RuntimeError("Process singleton lock is already in use by another instance")

    snap = read_board(
        "linkedin",
        "https://www.linkedin.com/jobs/view/100",
        resolve=lambda f: "val",
        screenshot_to=screenshot_to,
        open_context=busy_open,
    )
    assert snap.blocker == "profile_busy"

    outcome = submit_board(
        "linkedin",
        "https://www.linkedin.com/jobs/view/100",
        fields=[],
        files={},
        receipt_to=receipt_to,
        before_submit=lambda: True,
        open_context=busy_open,
    )
    assert outcome.status == "blocked"
    assert outcome.blocker == "profile_busy"


# F1: Exception after apply click still reaches finally-discard on the same page
def test_read_board_exception_after_apply_still_discards(tmp_path, monkeypatch):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        screenshot_to = tmp_path / "screenshots" / "exc_discard.png"

        import internship_agent.board_apply as ba

        def mock_extract(*args, **kwargs):
            raise RuntimeError("Simulated failure in step extraction")

        monkeypatch.setattr(ba, "_extract_step_fields", mock_extract)

        with pytest.raises(RuntimeError, match="Simulated failure in step extraction"):
            read_board(
                "linkedin",
                "https://www.linkedin.com/jobs/view/100",
                resolve=lambda f: "test",
                screenshot_to=screenshot_to,
                open_context=lambda: routed.context,
            )

        # 0 POST
        assert len(routed.received_posts) == 0

        # Discard marker proves dismiss + Discard ran on the same page
        assert len(routed.context.pages) > 0
        page = routed.context.pages[0]
        assert page.evaluate("() => window.__fixture_discarded === true")
        modal_loc = page.locator(".jobs-easy-apply-modal")
        assert modal_loc.count() == 0 or not modal_loc.first.is_visible()
        assert len(routed.received_discards) == 1
        assert len(routed.stray_requests) == 0

        routed.context.close()


# F2: Untrusted host POST recorded as stray and not in received_posts
def test_post_to_untrusted_host_recorded_as_stray(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        page = routed.context.new_page()
        page.goto("https://www.linkedin.com/jobs/view/100")
        page.evaluate(
            "async () => { await fetch('https://evil.example/linkedin/submit', { method: 'POST', body: 'stray' }).catch(() => {}); }"
        )
        routed.context.close()

        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 1
        assert "POST https://evil.example/linkedin/submit" in routed.stray_requests[0]


# F2 acceptance gaps: Indeed missing_answer, unsupported_field, form_changed, and expired sessions
def test_missing_answer_indeed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        screenshot_to = tmp_path / "screenshots" / "indeed_missing_answer.png"

        # Missing answer on phone_number in step 1
        def resolve(f: FormField) -> str | None:
            if "phone" in f.key:
                return None
            return "SomeValue"

        snapshot = read_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=123",
            resolve=resolve,
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )

        assert snapshot.blocker == "missing_answer"
        field_keys = [f.key for f in snapshot.fields]
        assert "s1:full_name" in field_keys
        assert "s1:phone_number" in field_keys
        # Step 2 fields not reached
        assert not any(k.startswith("s2:") for k in field_keys)
        assert len(routed.received_posts) == 0

        # Assert application page was discarded
        assert len(routed.context.pages) > 0
        page = routed.context.pages[0]
        assert "/cancel" in page.url or "Cancelled" in page.content()

        assert len(routed.stray_requests) == 0
        routed.context.close()


def test_unsupported_field_indeed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        screenshot_to = tmp_path / "screenshots" / "indeed_unsupported.png"

        snapshot = read_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=unsupported",
            resolve=lambda f: "Answer",
            screenshot_to=screenshot_to,
            open_context=lambda: routed.context,
        )

        assert snapshot.blocker == "unsupported_field"
        assert len(routed.received_posts) == 0

        # Assert application page was discarded
        assert len(routed.context.pages) > 0
        page = routed.context.pages[0]
        assert "/cancel" in page.url or "Cancelled" in page.content()

        assert len(routed.stray_requests) == 0
        routed.context.close()


def test_form_changed_indeed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        receipt_to = tmp_path / "receipts" / "indeed_form_changed.png"
        cv_file = create_test_cv(tmp_path)

        # Approved fields match standard indeed (step 2 has only resume, omitting portfolio_url)
        approved_fields = [
            {"key": "s1:full_name", "kind": "text", "required": True, "options": [], "value": "Bob Jones"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "bob@example.com"},
            {"key": "s1:phone_number", "kind": "tel", "required": True, "options": [], "value": "+971509876543"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:experience", "kind": "text", "required": True, "options": [], "value": "3 years"},
        ]
        files = {"s2:resume": cv_file}
        before_submit_called = []

        outcome = submit_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=changed",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: before_submit_called.append(True),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "form_changed"
        assert len(routed.received_posts) == 0
        assert len(before_submit_called) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


def test_expired_session_linkedin(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "linkedin")
        receipt_to = tmp_path / "receipts" / "linkedin_expired.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:first_name", "kind": "text", "required": True, "options": [], "value": "Alice"},
            {"key": "s1:last_name", "kind": "text", "required": True, "options": [], "value": "Smith"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "alice@example.com"},
            {"key": "s1:phone", "kind": "tel", "required": True, "options": [], "value": "+971501234567"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:work_auth", "kind": "select", "required": True, "options": ["Yes", "No"], "value": "Yes"},
            {"key": "s3:sponsorship", "kind": "radio", "required": True, "options": ["Yes", "No"], "value": "No"},
        ]
        files = {"s2:resume": cv_file}
        before_submit_called = []

        outcome = submit_board(
            "linkedin",
            "https://www.linkedin.com/jobs/view/expired",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: before_submit_called.append(True),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "blocked"
        assert outcome.blocker == "login"
        assert len(before_submit_called) == 0
        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


def test_expired_session_indeed(tmp_path):
    with sync_playwright() as p:
        routed = make_routed_context(p, tmp_path, "indeed")
        receipt_to = tmp_path / "receipts" / "indeed_expired.png"
        cv_file = create_test_cv(tmp_path)

        approved_fields = [
            {"key": "s1:full_name", "kind": "text", "required": True, "options": [], "value": "Bob Jones"},
            {"key": "s1:email", "kind": "email", "required": True, "options": [], "value": "bob@example.com"},
            {"key": "s1:phone_number", "kind": "tel", "required": True, "options": [], "value": "+971509876543"},
            {"key": "s2:resume", "kind": "file", "required": True, "options": [], "value": "test_resume.pdf"},
            {"key": "s3:experience", "kind": "text", "required": True, "options": [], "value": "3 years"},
        ]
        files = {"s2:resume": cv_file}
        before_submit_called = []

        outcome = submit_board(
            "indeed",
            "https://www.indeed.com/viewjob?jk=expired",
            fields=approved_fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=lambda: before_submit_called.append(True),
            open_context=lambda: routed.context,
        )

        assert outcome.status == "blocked"
        assert outcome.blocker == "login"
        assert len(before_submit_called) == 0
        assert len(routed.received_posts) == 0
        assert len(routed.stray_requests) == 0
        routed.context.close()


# Strict post-click confirmation rules shared with apply_contracts.is_confirmed
_CHECK_SUCCESS_CASES = [
    # (id, url, html, expected)
    ("bare_success_on_feed", "https://www.linkedin.com/feed/", "<p>Success</p>", False),
    ("bare_thank_you_on_feed", "https://www.linkedin.com/feed/", "<p>Thank you!</p>", False),
    (
        "confirmation_url_with_invalid_field",
        "https://www.linkedin.com/jobs/view/1/confirmation",
        '<p>Application submitted</p><input aria-invalid="true">',
        False,
    ),
    (
        "captcha_present",
        "https://www.linkedin.com/feed/",
        '<p>Application submitted</p><div class="g-recaptcha"></div>',
        False,
    ),
    (
        "password_field_present",
        "https://www.linkedin.com/feed/",
        '<p>Application submitted</p><input type="password">',
        False,
    ),
    (
        "submit_button_present",
        "https://www.linkedin.com/feed/",
        '<p>Application submitted</p><form><button aria-label="Submit application">Submit application</button></form>',
        False,
    ),
    (
        "error_url_redirect",
        "https://www.linkedin.com/error?next=/success",
        "<p>Application submitted</p>",
        False,
    ),
    ("form_url_still_shown", "https://www.linkedin.com/jobs/view/1", "<p>Please review</p>", False),
    (
        "board_indicator_phrase",
        "https://www.linkedin.com/feed/",
        "<p>Your application was sent</p>",
        True,
    ),
    (
        "confirmation_url_no_phrase",
        "https://www.linkedin.com/jobs/view/1/confirmation",
        "<p>Done</p>",
        True,
    ),
    (
        "board_indicator_selector",
        "https://www.linkedin.com/feed/",
        "<h3>Application submitted</h3>",
        True,
    ),
]


@pytest.mark.parametrize(
    "case_id,url,html,expected",
    _CHECK_SUCCESS_CASES,
    ids=[c[0] for c in _CHECK_SUCCESS_CASES],
)
def test_check_submission_success_rules(case_id, url, html, expected):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        try:
            page.route(
                "**/*",
                lambda r: r.fulfill(status=200, content_type="text/html", body=html),
            )
            page.goto(url)
            result = _check_submission_success(page, "linkedin", "https://www.linkedin.com/jobs/view/1")
        finally:
            browser.close()
    assert result is expected, f"{case_id}: expected {expected}, got {result}"

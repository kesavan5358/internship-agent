from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import inspect
from sqlmodel import select

from internship_agent import application_preview
from internship_agent.application_preview import consume_approval, latest_preview, save_preview
from internship_agent.db import utcnow
from internship_agent.main import create_app
from internship_agent.models import Application, ApplicationEvent, ApplicationPreview, Approval, Match, VerifiedAnswer
from internship_agent.tracker import Status, create_application, transition

TOKEN = "test-token"
TO_REVIEW = [Status.EVALUATED, Status.CV_PREPARED, Status.READY_FOR_REVIEW]


@pytest.fixture
def client(engine, tmp_path):
    app = create_app(engine, TOKEN)
    app.state.document_root = tmp_path / "documents"
    app.state.document_root.mkdir(parents=True, exist_ok=True)
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})


def make_ready_app(session, make_job):
    job = make_job()
    app = create_application(session, job)
    for to in TO_REVIEW:
        transition(session, app, to, actor="system")
    return app, job


def sample_payload(**overrides):
    payload = {
        "adapter": "greenhouse",
        "apply_url": "https://boards.greenhouse.io/test/jobs/1",
        "fields": [
            {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
            {"key": "last_name", "label": "Last Name", "required": True, "value": "Smith", "source": "fact"},
            {"key": "email", "label": "Email", "required": True, "value": "alice@example.com", "source": "fact"},
        ],
        "files": [
            {"field": "resume", "kind": "cv", "document_id": 1, "sha256": "aabbcc"}
        ],
    }
    payload.update(overrides)
    return payload


# 1 approve happy path: ok True, app status "Approved", one Approval with payload_sha256 == preview sha and consumed_at None
def test_1_approve_happy_path(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    preview = save_preview(session, app, sample_payload())

    resp = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": preview.payload_sha256}]})
    assert resp.status_code == 200, resp.text
    results = resp.json()["results"]
    assert len(results) == 1
    assert results[0] == {"application_id": app.id, "ok": True, "error": None}

    session.refresh(app)
    assert app.status == Status.APPROVED

    approvals = session.exec(select(Approval).where(Approval.application_id == app.id)).all()
    assert len(approvals) == 1
    assert approvals[0].payload_sha256 == preview.payload_sha256
    assert approvals[0].consumed_at is None


# 2 wrong sha: ok False, error contains "changed", status stays Ready for Review, zero Approval rows
def test_2_wrong_sha(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    save_preview(session, app, sample_payload())

    resp = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": "wrong_hash_value"}]})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) == 1
    assert results[0]["ok"] is False
    assert "changed" in results[0]["error"].lower()

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    approvals = session.exec(select(Approval).where(Approval.application_id == app.id)).all()
    assert len(approvals) == 0


# 3 required empty field: preview blocker == "missing_answer"; approve gives ok False
def test_3_required_empty_field(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    payload = sample_payload(fields=[
        {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
        {"key": "start_date", "label": "Earliest start date", "required": True, "value": "", "source": "ai_draft"},
    ])
    preview = save_preview(session, app, payload)
    assert preview.blocker == "missing_answer"

    resp = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": preview.payload_sha256}]})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert results[0]["ok"] is False

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW


# 4 edit_field fills it: blocker None, new sha differs; approve with old sha fails, with new sha ok
def test_4_edit_field_fills_it(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    payload = sample_payload(fields=[
        {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
        {"key": "start_date", "label": "Earliest start date", "required": True, "value": "", "source": "ai_draft"},
    ])
    old_preview = save_preview(session, app, payload)
    assert old_preview.blocker == "missing_answer"
    old_sha = old_preview.payload_sha256

    resp = client.put(f"/api/review/{app.id}/fields/start_date", json={"value": "2026-12-01", "remember": False})
    assert resp.status_code == 200, resp.text
    preview_data = resp.json()
    assert preview_data["blocker"] is None
    new_sha = preview_data["payload_sha256"]
    assert new_sha != old_sha

    # approve with old sha fails
    resp_old = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": old_sha}]})
    res_old = resp_old.json()["results"][0]
    assert res_old["ok"] is False
    assert "changed" in res_old["error"].lower()

    # approve with new sha ok
    resp_new = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": new_sha}]})
    res_new = resp_new.json()["results"][0]
    assert res_new["ok"] is True

    session.refresh(app)
    assert app.status == Status.APPROVED


# 5 remember True creates VerifiedAnswer with that answer
def test_5_remember_true(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    payload = sample_payload(fields=[
        {"key": "visa_type", "label": "UAE Visa Status", "required": False, "value": "", "source": "ai_draft"},
    ])
    save_preview(session, app, payload)

    resp = client.put(f"/api/review/{app.id}/fields/visa_type", json={"value": "Golden Visa", "remember": True})
    assert resp.status_code == 200, resp.text

    ans = session.get(VerifiedAnswer, "visa_type")
    assert ans is not None
    assert ans.answer == "Golden Visa"
    assert ans.question_pattern == "UAE Visa Status"


# 6 batch of two (one valid, one stale): results ok [True, False]; the valid one is Approved
def test_6_batch_of_two(client, session, make_job):
    app1, job1 = make_ready_app(session, make_job)
    prev1 = save_preview(session, app1, sample_payload())

    app2, job2 = make_ready_app(session, make_job)
    save_preview(session, app2, sample_payload())

    items = [
        {"application_id": app1.id, "payload_sha256": prev1.payload_sha256},
        {"application_id": app2.id, "payload_sha256": "stale_or_wrong_sha"},
    ]
    resp = client.post("/api/review/approve", json={"items": items})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert [r["ok"] for r in results] == [True, False]
    assert results[0]["application_id"] == app1.id and results[0]["error"] is None
    assert results[1]["application_id"] == app2.id and "changed" in results[1]["error"].lower()

    session.refresh(app1)
    session.refresh(app2)
    assert app1.status == Status.APPROVED
    assert app2.status == Status.READY_FOR_REVIEW


# 7 consume_approval True first call, False second call
def test_7_consume_approval(session, make_job):
    app, job = make_ready_app(session, make_job)
    approval = Approval(
        application_id=app.id,
        payload_sha256="test_sha_value",
        approved_at=utcnow(),
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)

    assert consume_approval(session, approval.id) is True
    assert consume_approval(session, approval.id) is False

    session.refresh(approval)
    assert approval.consumed_at is not None


# 8 app not in Ready for Review: ok False
def test_8_app_not_in_ready_for_review(client, session, make_job):
    job = make_job()
    app = create_application(session, job)  # Starts at Status.DISCOVERED
    preview = save_preview(session, app, sample_payload())

    resp = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": preview.payload_sha256}]})
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert results[0]["ok"] is False

    session.refresh(app)
    assert app.status == Status.DISCOVERED


# 9 GET /api/review without token gives 401
def test_9_review_without_token(engine):
    app = create_app(engine, TOKEN)
    unauthed = TestClient(app, base_url="http://127.0.0.1")
    resp = unauthed.get("/api/review")
    assert resp.status_code in (401, 403)


# 10 migration: fresh DB has table application_preview (see tests/test_db.py style)
def test_10_migration(engine):
    tables = inspect(engine).get_table_names()
    assert "application_preview" in tables

    cols = {c["name"] for c in inspect(engine).get_columns("application_preview")}
    expected = {
        "id", "application_id", "adapter", "apply_url",
        "payload_json", "payload_sha256", "screenshot_path",
        "blocker", "receipt_path", "created_at",
    }
    assert expected <= cols


# Additional tests: GET /api/review shape, screenshot retrieval and security guards, 404/409 errors
def test_get_review_list_shape(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    match = Match(job_id=job.id, score=85.5)
    session.add(match)
    session.commit()

    preview = save_preview(session, app, sample_payload())

    resp = client.get("/api/review")
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) >= 1
    found = next((item for item in items if item["application_id"] == app.id), None)
    assert found is not None
    assert found["status"] == Status.READY_FOR_REVIEW
    assert found["score"] == 85.5
    assert found["job"]["title"] == job.title
    assert found["job"]["company"] == job.company
    assert found["preview"]["id"] == preview.id
    assert found["preview"]["adapter"] == "greenhouse"
    assert found["preview"]["payload_sha256"] == preview.payload_sha256
    assert isinstance(found["preview"]["fields"], list)
    assert isinstance(found["preview"]["files"], list)


def test_screenshot_serving_and_guards(client, session, make_job, tmp_path):
    app, job = make_ready_app(session, make_job)

    # 404 when no screenshot
    save_preview(session, app, sample_payload(), screenshot_path=None)
    assert client.get(f"/api/review/{app.id}/screenshot").status_code == 404

    # Save screenshot inside doc root
    doc_root = tmp_path / "documents"
    shot_file = doc_root / "preview-1.png"
    shot_file.write_bytes(b"\x89PNG\r\n\x1a\nfakeimage")

    save_preview(session, app, sample_payload(), screenshot_path="preview-1.png")
    resp = client.get(f"/api/review/{app.id}/screenshot")
    assert resp.status_code == 200
    assert resp.content == b"\x89PNG\r\n\x1a\nfakeimage"

    # Traversal attempt
    save_preview(session, app, sample_payload(), screenshot_path="../../etc/passwd")
    assert client.get(f"/api/review/{app.id}/screenshot").status_code == 400


def test_edit_field_errors(client, session, make_job):
    # 404 for unknown app
    resp = client.put("/api/review/99999/fields/name", json={"value": "val"})
    assert resp.status_code == 404

    # 409 for unknown key
    app, job = make_ready_app(session, make_job)
    save_preview(session, app, sample_payload())
    resp = client.put(f"/api/review/{app.id}/fields/unknown_key_xyz", json={"value": "val"})
    assert resp.status_code == 409


def test_needs_you_reasons(client, session, make_job):
    # (a) Ready for Review with no preview -> reason "not_prepared"
    app_not_prep, job_np = make_ready_app(session, make_job)

    # (b) Ready for Review with blocker -> reason is blocker
    app_blocked, job_b = make_ready_app(session, make_job)
    save_preview(session, app_blocked, sample_payload(), blocker="captcha")

    # (c) Ready for Review with missing_answer blocker
    app_missing, job_m = make_ready_app(session, make_job)
    save_preview(
        session,
        app_missing,
        sample_payload(fields=[{"key": "q1", "label": "Q1", "required": True, "value": ""}]),
    )

    # (d) Approved with consumed_at -> reason "submit_unconfirmed"
    app_unconfirmed, job_u = make_ready_app(session, make_job)
    save_preview(session, app_unconfirmed, sample_payload())
    appr = Approval(
        application_id=app_unconfirmed.id,
        payload_sha256="sha-123",
        approved_at=utcnow(),
        consumed_at=utcnow(),
    )
    session.add(appr)
    transition(session, app_unconfirmed, Status.APPROVED, actor="user")

    # Normal Ready for Review with clean preview -> should NOT appear
    app_normal, job_norm = make_ready_app(session, make_job)
    save_preview(session, app_normal, sample_payload())

    # Normal Approved with unconsumed approval -> should NOT appear
    app_appr_ok, job_aok = make_ready_app(session, make_job)
    save_preview(session, app_appr_ok, sample_payload())
    appr_ok = Approval(
        application_id=app_appr_ok.id,
        payload_sha256="sha-456",
        approved_at=utcnow(),
        consumed_at=None,
    )
    session.add(appr_ok)
    transition(session, app_appr_ok, Status.APPROVED, actor="user")

    resp = client.get("/api/review/needs-you")
    assert resp.status_code == 200
    items = resp.json()
    item_map = {item["application_id"]: item for item in items}

    assert app_not_prep.id in item_map
    assert item_map[app_not_prep.id]["reason"] == "not_prepared"
    assert item_map[app_not_prep.id]["preview"] is None
    assert item_map[app_not_prep.id]["job"]["title"] == job_np.title

    assert app_blocked.id in item_map
    assert item_map[app_blocked.id]["reason"] == "captcha"
    assert item_map[app_blocked.id]["preview"] is not None

    assert app_missing.id in item_map
    assert item_map[app_missing.id]["reason"] == "missing_answer"

    assert app_unconfirmed.id in item_map
    assert item_map[app_unconfirmed.id]["reason"] == "submit_unconfirmed"

    assert app_normal.id not in item_map
    assert app_appr_ok.id not in item_map


def test_applied_list(client, session, make_job):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)

    # 1. Submitted with receipt
    app_sub, job_sub = make_ready_app(session, make_job)
    prev_sub = save_preview(session, app_sub, sample_payload())
    prev_sub.receipt_path = "receipts/sub.png"
    session.add(prev_sub)
    app_sub.status = Status.SUBMITTED
    app_sub.applied_at = now - timedelta(days=2)
    session.add(app_sub)

    # 2. Interview without receipt
    app_int, job_int = make_ready_app(session, make_job)
    save_preview(session, app_int, sample_payload())
    app_int.status = Status.INTERVIEW
    app_int.applied_at = now - timedelta(days=1)
    session.add(app_int)

    # 3. Offer with receipt
    app_off, job_off = make_ready_app(session, make_job)
    prev_off = save_preview(session, app_off, sample_payload())
    prev_off.receipt_path = "receipts/off.png"
    session.add(prev_off)
    app_off.status = Status.OFFER
    app_off.applied_at = now
    session.add(app_off)

    # 4. Rejected without receipt
    app_rej, job_rej = make_ready_app(session, make_job)
    app_rej.status = Status.REJECTED
    app_rej.applied_at = now - timedelta(days=3)
    session.add(app_rej)

    # 5. Ready for review (should not appear in applied)
    app_rfr, job_rfr = make_ready_app(session, make_job)
    save_preview(session, app_rfr, sample_payload())

    session.commit()

    resp = client.get("/api/review/applied")
    assert resp.status_code == 200
    items = resp.json()

    applied_ids = [item["application_id"] for item in items]
    assert applied_ids == [app_off.id, app_int.id, app_sub.id, app_rej.id]
    assert app_rfr.id not in applied_ids

    receipt_map = {item["application_id"]: item["has_receipt"] for item in items}
    assert receipt_map[app_off.id] is True
    assert receipt_map[app_sub.id] is True
    assert receipt_map[app_int.id] is False
    assert receipt_map[app_rej.id] is False


def test_receipt_serving_and_guards(client, session, make_job, tmp_path):
    # 404 for unknown app
    assert client.get("/api/review/99999/receipt").status_code == 404

    app, job = make_ready_app(session, make_job)

    # 404 when no preview / no receipt
    save_preview(session, app, sample_payload())
    assert client.get(f"/api/review/{app.id}/receipt").status_code == 404

    # Save receipt inside doc root
    doc_root = tmp_path / "documents"
    receipt_dir = doc_root / "receipts"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = receipt_dir / f"app{app.id}.png"
    receipt_file.write_bytes(b"\x89PNG\r\n\x1a\nreceiptdata")

    prev = save_preview(session, app, sample_payload())
    prev.receipt_path = f"receipts/app{app.id}.png"
    session.add(prev)
    session.commit()

    resp = client.get(f"/api/review/{app.id}/receipt")
    assert resp.status_code == 200
    assert resp.content == b"\x89PNG\r\n\x1a\nreceiptdata"

    # Traversal attempt: 400
    prev.receipt_path = "../../etc/passwd"
    session.add(prev)
    session.commit()
    assert client.get(f"/api/review/{app.id}/receipt").status_code == 400


def test_edit_field_after_approve_voids_approval_and_resets_status(client, session, make_job, engine, tmp_path):
    from internship_agent.apply_runner import run_pending
    from internship_agent.settings import ApplySettings, Settings, save_settings

    app, job = make_ready_app(session, make_job)
    payload = sample_payload(fields=[
        {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
        {"key": "email", "label": "Email", "required": True, "value": "alice@example.com", "source": "fact"},
    ])
    prev = save_preview(session, app, payload)

    # Approve
    resp = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": prev.payload_sha256}]})
    assert resp.status_code == 200
    assert resp.json()["results"][0]["ok"] is True

    session.refresh(app)
    assert app.status == Status.APPROVED

    apprs = session.exec(select(Approval).where(Approval.application_id == app.id)).all()
    assert len(apprs) == 1
    assert apprs[0].voided_at is None

    # Now edit a field
    resp_edit = client.put(f"/api/review/{app.id}/fields/first_name", json={"value": "Alicia", "remember": False})
    assert resp_edit.status_code == 200

    session.expire_all()
    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    apprs_after = session.exec(select(Approval).where(Approval.application_id == app.id)).all()
    assert len(apprs_after) == 1
    assert apprs_after[0].voided_at is not None

    # run_pending submits nothing
    settings_file = tmp_path / "settings.json"
    save_settings(settings_file, Settings(application=ApplySettings(min_gap_seconds=0)))
    results = run_pending(engine, root=tmp_path / "documents", settings_path=settings_file)
    assert len(results) == 0


def test_edit_field_after_consumed_approval_returns_409(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    payload = sample_payload(fields=[
        {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
    ])
    prev = save_preview(session, app, payload)

    # Approve
    resp = client.post("/api/review/approve", json={"items": [{"application_id": app.id, "payload_sha256": prev.payload_sha256}]})
    assert resp.status_code == 200
    assert resp.json()["results"][0]["ok"] is True

    # Consume approval
    appr = session.exec(select(Approval).where(Approval.application_id == app.id)).first()
    assert appr is not None
    assert consume_approval(session, appr.id, payload_sha256=prev.payload_sha256) is True

    # Edit field on consumed approval raises 409
    resp_edit = client.put(f"/api/review/{app.id}/fields/first_name", json={"value": "Alicia", "remember": False})
    assert resp_edit.status_code == 409
    assert "already submitted or submitting" in resp_edit.json()["detail"].lower()


def test_edit_field_atomic_rollback_on_transition_failure(session, make_job, monkeypatch):
    app, job = make_ready_app(session, make_job)
    payload = sample_payload(fields=[
        {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
    ])
    prev = save_preview(session, app, payload)
    approval = application_preview.approve(session, app, prev.payload_sha256)
    session.refresh(app)
    assert app.status == Status.APPROVED
    assert approval.voided_at is None

    previews_before = session.exec(select(ApplicationPreview).where(ApplicationPreview.application_id == app.id)).all()
    assert len(previews_before) == 1

    def fail_transition(*args, **kwargs):
        raise RuntimeError("simulated transition crash")

    monkeypatch.setattr(application_preview.tracker, "transition", fail_transition)

    with pytest.raises(RuntimeError, match="simulated transition crash"):
        application_preview.edit_field(session, app, "first_name", "Alicia", remember=False)

    session.rollback()

    previews_after = session.exec(select(ApplicationPreview).where(ApplicationPreview.application_id == app.id)).all()
    assert len(previews_after) == len(previews_before)

    session.refresh(approval)
    assert approval.voided_at is None

    session.refresh(app)
    assert app.status == Status.APPROVED


def test_edit_field_normal_edit_after_approve_audits_user_edit(session, make_job):
    app, job = make_ready_app(session, make_job)
    payload = sample_payload(fields=[
        {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
    ])
    prev = save_preview(session, app, payload)
    approval = application_preview.approve(session, app, prev.payload_sha256)
    session.refresh(app)
    assert app.status == Status.APPROVED

    previews_before = session.exec(select(ApplicationPreview).where(ApplicationPreview.application_id == app.id)).all()
    assert len(previews_before) == 1

    new_preview = application_preview.edit_field(session, app, "first_name", "Alicia", remember=False)

    previews_after = session.exec(select(ApplicationPreview).where(ApplicationPreview.application_id == app.id)).all()
    assert len(previews_after) == 2
    assert new_preview.id == previews_after[-1].id

    session.refresh(approval)
    assert approval.voided_at is not None

    session.refresh(app)
    assert app.status == Status.READY_FOR_REVIEW

    events = session.exec(
        select(ApplicationEvent)
        .where(ApplicationEvent.application_id == app.id)
        .order_by(ApplicationEvent.id.asc())
    ).all()
    last_event = events[-1]
    assert last_event.from_status == Status.APPROVED
    assert last_event.to_status == Status.READY_FOR_REVIEW
    assert "user edit" in last_event.detail


def test_approve_blocked_after_consumed_approval(session, make_job):
    app, job = make_ready_app(session, make_job)
    prev = save_preview(session, app, sample_payload())
    approval = application_preview.approve(session, app, prev.payload_sha256)
    assert consume_approval(session, approval.id, payload_sha256=prev.payload_sha256) is True

    # Approaching the click: status may still read Approved or have been reset by hand.
    session.refresh(app)
    app.status = Status.READY_FOR_REVIEW
    session.add(app)
    session.commit()

    before = len(session.exec(select(Approval).where(Approval.application_id == app.id)).all())
    with pytest.raises(application_preview.PreviewError, match="already submitted"):
        application_preview.approve(session, app, prev.payload_sha256)
    after = len(session.exec(select(Approval).where(Approval.application_id == app.id)).all())
    assert after == before


def test_prepare_returns_409_after_consumed_approval(client, session, make_job):
    app, job = make_ready_app(session, make_job)
    prev = save_preview(session, app, sample_payload())
    approval = application_preview.approve(session, app, prev.payload_sha256)
    assert consume_approval(session, approval.id, payload_sha256=prev.payload_sha256) is True

    before = len(session.exec(select(ApplicationPreview).where(ApplicationPreview.application_id == app.id)).all())
    resp = client.post(f"/api/review/{app.id}/prepare")
    assert resp.status_code == 409
    assert "already submitted or submitting" in resp.json()["detail"].lower()
    after = len(session.exec(select(ApplicationPreview).where(ApplicationPreview.application_id == app.id)).all())
    assert after == before

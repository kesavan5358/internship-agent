"""Human review is the default application policy; settings alone never submit."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, func, select

from internship_agent.main import create_app
from internship_agent.models import Application, ApplicationEvent, Approval, Job
from internship_agent import settings as settings_module
from internship_agent.settings import ApplySettings, load_settings


@pytest.fixture(autouse=True)
def stub_provider_config(monkeypatch):
    """Never depend on the real config/ai.toml or installed AI models."""
    monkeypatch.setattr(settings_module.ai, "configured_providers", lambda: {"codex_cli": object()})


def make_client(engine, tmp_path):
    app = create_app(engine, "token")
    path = tmp_path / "settings.json"
    app.state.settings_path = path
    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": "token"})
    return client, path


def policy_body(client):
    body = client.get("/api/settings").json()
    body.pop("providers")
    body.pop("unpaid_changes_only_by_user")
    return body


def application_counts(engine):
    with Session(engine) as session:
        return (
            session.exec(select(func.count()).select_from(Application)).one(),
            session.exec(select(func.count()).select_from(ApplicationEvent)).one(),
            session.exec(select(func.count()).select_from(Approval)).one(),
        )


def seed_ready_for_review(engine):
    """Create a real queued application so a settings write has state to leave alone."""
    with Session(engine) as session:
        job = Job(
            fingerprint="submission-policy-job",
            title="Security Intern",
            company="Policy Test Co",
            location="Dubai, UAE",
            apply_url="https://example.test/jobs/1",
            source="mock",
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        application = Application(job_id=job.id, status="Ready for Review")
        session.add(application)
        session.commit()
        session.refresh(application)
        return application.id


def test_apply_settings_model_default_is_review():
    assert ApplySettings().mode == "review"


def test_fresh_settings_endpoint_defaults_to_review(engine, tmp_path):
    client, path = make_client(engine, tmp_path)
    assert not path.exists()
    response = client.get("/api/settings")
    assert response.status_code == 200
    assert response.json()["application"]["mode"] == "review"
    assert not path.exists(), "reading settings must not write a policy file"


def test_missing_application_defaults_to_review(engine, tmp_path):
    client, path = make_client(engine, tmp_path)
    body = policy_body(client)
    body.pop("application")
    assert client.put("/api/settings", json=body).status_code == 200
    assert client.get("/api/settings").json()["application"]["mode"] == "review"
    assert load_settings(path).application.mode == "review"


def test_missing_mode_defaults_to_review(engine, tmp_path):
    client, path = make_client(engine, tmp_path)
    body = policy_body(client)
    body["application"].pop("mode")
    assert client.put("/api/settings", json=body).status_code == 200
    assert client.get("/api/settings").json()["application"]["mode"] == "review"
    assert load_settings(path).application.mode == "review"


def test_explicit_modes_roundtrip_without_execution(engine, tmp_path):
    client, path = make_client(engine, tmp_path)
    application_id = seed_ready_for_review(engine)
    before = application_counts(engine)
    assert before == (1, 0, 0)

    body = policy_body(client)
    body["application"]["mode"] = "review"
    assert client.put("/api/settings", json=body).status_code == 200
    assert client.get("/api/settings").json()["application"]["mode"] == "review"

    # A legacy explicit auto is stored as configuration only: the queued application is
    # not approved, not submitted and gets no event or approval row.
    body["application"]["mode"] = "auto"
    assert client.put("/api/settings", json=body).status_code == 200
    assert load_settings(path).application.mode == "auto"
    assert client.get("/api/settings").json()["application"]["mode"] == "auto"
    assert json.loads(path.read_text())["application"]["mode"] == "auto"
    with Session(engine) as session:
        application = session.get(Application, application_id)
        assert application.status == "Ready for Review"
        assert application.applied_at is None
    assert application_counts(engine) == before == (1, 0, 0)


@pytest.mark.parametrize(
    "legacy",
    [
        '{"retention_days": 30}',
        '{"application": {"auto_min_score": 70}, "retention_days": 30}',
    ],
)
def test_legacy_disk_json_missing_application_or_mode_defaults_to_review(engine, tmp_path, legacy):
    client, path = make_client(engine, tmp_path)
    path.write_text(legacy)
    stored = path.read_bytes()

    response = client.get("/api/settings")
    assert response.status_code == 200
    assert response.json()["application"]["mode"] == "review"
    assert load_settings(path).application.mode == "review"
    assert path.read_bytes() == stored, "reading a legacy settings file must not rewrite it"


def test_legacy_disk_auto_is_read_without_rewriting(engine, tmp_path):
    client, path = make_client(engine, tmp_path)
    application_id = seed_ready_for_review(engine)
    before = application_counts(engine)
    path.write_text('{"application": {"mode": "auto"}, "retention_days": 30}')
    stored = path.read_bytes()

    response = client.get("/api/settings")
    assert response.status_code == 200
    assert response.json()["application"]["mode"] == "auto"
    assert load_settings(path).application.mode == "auto"
    assert path.read_bytes() == stored, "reading a legacy auto settings file must not rewrite it"
    with Session(engine) as session:
        application = session.get(Application, application_id)
        assert application.status == "Ready for Review"
        assert application.applied_at is None
    assert application_counts(engine) == before == (1, 0, 0)


def test_invalid_mode_rejected_without_changing_stored_policy(engine, tmp_path):
    client, path = make_client(engine, tmp_path)
    body = policy_body(client)
    body["application"]["mode"] = "review"
    assert client.put("/api/settings", json=body).status_code == 200
    stored = path.read_text()

    body["application"]["mode"] = "submit"
    assert client.put("/api/settings", json=body).status_code == 422
    assert path.read_text() == stored
    assert load_settings(path).application.mode == "review"


# Package E1: approval-gated system submit
from internship_agent.db import utcnow
import pytest
from sqlmodel import Session, select, func

from internship_agent import application_preview, tracker
from internship_agent.application_preview import save_preview, consume_approval
from internship_agent.models import Application, ApplicationEvent, Approval
from internship_agent.tracker import IllegalTransition, Status, create_application, transition


def _ready_app(session, make_job):
    job = make_job()
    app = create_application(session, job)
    for to in (Status.EVALUATED, Status.CV_PREPARED, Status.READY_FOR_REVIEW):
        transition(session, app, to, actor="system")
    return app, job


def _payload(**overrides):
    payload = {
        "adapter": "greenhouse",
        "apply_url": "https://boards.greenhouse.io/test/jobs/1",
        "fields": [
            {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
        ],
    }
    payload.update(overrides)
    return payload


def _approve(session, app, preview):
    return application_preview.approve(session, app, preview.payload_sha256)


def test_e1_system_submit_without_hash_raises_unchanged(session, make_job):
    app, job = _ready_app(session, make_job)
    preview = save_preview(session, app, _payload())
    approval = _approve(session, app, preview)
    assert app.status == Status.APPROVED
    assert consume_approval(session, approval.id, payload_sha256=preview.payload_sha256) is True

    before_status = app.status
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, Status.SUBMITTED, actor="system")
    session.refresh(app)
    assert app.status == before_status == Status.APPROVED
    assert app.applied_at is None
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events


def test_e1_system_submit_unconsumed_approval_raises_unchanged(session, make_job):
    app, job = _ready_app(session, make_job)
    preview = save_preview(session, app, _payload())
    approval = _approve(session, app, preview)

    before_status = app.status
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, Status.SUBMITTED, actor="system", payload_sha256=preview.payload_sha256)
    session.refresh(app)
    session.refresh(approval)
    assert app.status == before_status == Status.APPROVED
    assert app.applied_at is None
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events
    assert approval.consumed_at is None


def test_e1_system_submit_consumed_matching_approval_succeeds(session, make_job):
    app, job = _ready_app(session, make_job)
    preview = save_preview(session, app, _payload())
    approval = _approve(session, app, preview)

    assert consume_approval(session, approval.id, payload_sha256=preview.payload_sha256) is True
    session.refresh(approval)
    assert approval.consumed_at is not None

    transition(session, app, Status.SUBMITTED, actor="system", payload_sha256=preview.payload_sha256)
    assert app.status == Status.SUBMITTED
    assert app.applied_at is not None

    events = session.exec(
        select(ApplicationEvent).where(ApplicationEvent.application_id == app.id).order_by(ApplicationEvent.id)
    ).all()
    assert events[-1].actor == "system"
    assert events[-1].to_status == Status.SUBMITTED


def test_e1_system_submit_wrong_hash_raises_unchanged(session, make_job):
    app, job = _ready_app(session, make_job)
    preview = save_preview(session, app, _payload())
    approval = _approve(session, app, preview)
    assert consume_approval(session, approval.id, payload_sha256=preview.payload_sha256) is True

    before_status = app.status
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, Status.SUBMITTED, actor="system", payload_sha256="wrong_hash_value")
    session.refresh(app)
    session.refresh(approval)
    assert app.status == before_status == Status.APPROVED
    assert app.applied_at is None
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events


def test_e1_system_submit_stale_new_preview_raises_unchanged(session, make_job):
    app, job = _ready_app(session, make_job)
    preview = save_preview(session, app, _payload())
    approval = _approve(session, app, preview)
    assert consume_approval(session, approval.id, payload_sha256=preview.payload_sha256) is True

    # new preview with different payload saved after approval
    new_payload = _payload(fields=[
        {"key": "first_name", "label": "First Name", "required": True, "value": "Bob", "source": "fact"},
    ])
    save_preview(session, app, new_payload)

    before_status = app.status
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, Status.SUBMITTED, actor="system", payload_sha256=preview.payload_sha256)
    session.refresh(app)
    session.refresh(approval)
    assert app.status == before_status == Status.APPROVED
    assert app.applied_at is None
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events


def test_e1_system_submit_preview_blocker_raises(session, make_job):
    app, job = _ready_app(session, make_job)
    blocker_payload = _payload(fields=[
        {"key": "start_date", "label": "Earliest start date", "required": True, "value": "", "source": "ai_draft"},
    ])
    preview = save_preview(session, app, blocker_payload)
    assert preview.blocker == "missing_answer"

    # move to approved without an approval row, then attach a consumed approval for the hash
    transition(session, app, Status.APPROVED, actor="user")
    approval = Approval(
        application_id=app.id,
        payload_sha256=preview.payload_sha256,
        approved_at=utcnow(),
        consumed_at=utcnow(),
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)

    before_status = app.status
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, Status.SUBMITTED, actor="system", payload_sha256=preview.payload_sha256)
    session.refresh(app)
    session.refresh(approval)
    assert app.status == before_status == Status.APPROVED
    assert app.applied_at is None
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events


def test_e1_system_submit_voided_approval_raises(session, make_job):
    app, job = _ready_app(session, make_job)
    preview = save_preview(session, app, _payload())
    approval = _approve(session, app, preview)
    assert consume_approval(session, approval.id, payload_sha256=preview.payload_sha256) is True

    approval.voided_at = utcnow()
    session.add(approval)
    session.commit()
    session.refresh(approval)

    before_status = app.status
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, Status.SUBMITTED, actor="system", payload_sha256=preview.payload_sha256)
    session.refresh(app)
    session.refresh(approval)
    assert app.status == before_status == Status.APPROVED
    assert app.applied_at is None
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events


def test_e1_user_submit_does_not_consume_approval(session, make_job):
    app, job = _ready_app(session, make_job)
    preview = save_preview(session, app, _payload())
    approval = _approve(session, app, preview)

    transition(session, app, Status.SUBMITTED, actor="user", detail="applied manually")
    assert app.status == Status.SUBMITTED
    assert app.applied_at is not None
    session.refresh(approval)
    assert approval.consumed_at is None

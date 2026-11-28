"""Tests for Batch 12 P1: AN-1 (sensitive detection, AI drafting, draft endpoint) and CV-2 (TailoredCV keywords)."""
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from internship_agent import documents
from internship_agent.ai import FakeProvider
from internship_agent.application_preview import latest_preview, save_preview
from internship_agent.browser_forms import FormField, FormSnapshot
from internship_agent.db import utcnow
from internship_agent.document_schemas import CVSection, Claim, TailoredCV
from internship_agent.main import create_app
from internship_agent.models import Document, ProfileFact, VerifiedAnswer
from internship_agent.preparation import draft_answer, is_sensitive, prepare_application
from internship_agent.tracker import Status, create_application, transition

TOKEN = "test-token"
TO_REVIEW = [Status.EVALUATED, Status.CV_PREPARED, Status.READY_FOR_REVIEW]


@pytest.fixture
def client(engine, tmp_path):
    app = create_app(engine, TOKEN)
    app.state.document_root = tmp_path / "documents"
    app.state.document_root.mkdir(parents=True, exist_ok=True)
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})


def _make_ready_app(session, make_job, *, source="greenhouse", apply_url="https://boards.greenhouse.io/test/1"):
    job = make_job(source=source, apply_url=apply_url)
    app = create_application(session, job)
    for to in TO_REVIEW:
        transition(session, app, to, actor="system")
    cv_doc = Document(job_id=job.id, kind="cv", sha256="sha256_cv", status="ready")
    cover_doc = Document(job_id=job.id, kind="cover_letter", sha256="sha256_cover", status="ready")
    session.add(cv_doc)
    session.add(cover_doc)
    session.commit()
    app.cv_doc_id = cv_doc.id
    app.cover_doc_id = cover_doc.id
    session.add(app)
    session.commit()
    session.refresh(app)
    return app, job


def _add_fact(session, kind="project", text="Built an intrusion detection lab in Python", data=None):
    fact = ProfileFact(
        kind=kind,
        text=text,
        data_json=json.dumps(data or {"title": text}),
        confirmed_at=utcnow(),
    )
    session.add(fact)
    session.commit()
    session.refresh(fact)
    return fact


@pytest.mark.parametrize(
    "label",
    [
        "Do you require visa sponsorship?",
        "Expected salary (AED)",
        "Gender",
        "I agree to the privacy policy",
        "Notice period",
        "Date of birth",
        "Are you legally eligible to work in the UAE?",
    ],
)
def test_is_sensitive_true(label):
    field = FormField(key="q_1", label=label, kind="text", required=True, options=[])
    assert is_sensitive(field) is True


@pytest.mark.parametrize(
    "label",
    [
        "Why do you want to join Careem?",
        "Describe a security project you are proud of",
        "Which languages do you speak?",
        "How do you manage deadlines?",
    ],
)
def test_is_sensitive_false(label):
    field = FormField(key="q_2", label=label, kind="textarea", required=False, options=[])
    assert is_sensitive(field) is False


def test_is_sensitive_matches_key_too():
    field = FormField(key="visa_sponsorship", label="Question 1", kind="select", required=True, options=["Yes", "No"])
    assert is_sensitive(field) is True


def test_optional_textarea_gets_ai_draft_and_sensitive_skips_provider(session, make_job, tmp_path):
    _add_fact(session)
    app, job = _make_ready_app(session, make_job)

    def fake_snapshot(url, adapter, screenshot_file):
        screenshot_file.parent.mkdir(parents=True, exist_ok=True)
        screenshot_file.write_bytes(b"png")
        return FormSnapshot(
            adapter="greenhouse",
            form_url=url,
            fields=[
                FormField(key="why_careem", label="Why do you want to join Careem?", kind="textarea", required=False, options=[]),
                FormField(key="visa_q", label="Do you require visa sponsorship?", kind="text", required=True, options=[]),
            ],
            blocker=None,
        )

    fake_prov = FakeProvider([{"answer": "I built Python security tooling and want to contribute to Careem."}])
    prev = prepare_application(
        session,
        app,
        root=tmp_path / "docs",
        providers={"fake": fake_prov},
        snapshot=fake_snapshot,
    )
    assert len(fake_prov.calls) == 1
    assert prev.blocker == "missing_answer"
    payload = json.loads(prev.payload_json)
    by_key = {f["key"]: f for f in payload["fields"]}
    assert by_key["why_careem"]["value"] == "I built Python security tooling and want to contribute to Careem."
    assert by_key["why_careem"]["source"] == "ai_draft"
    assert by_key["visa_q"]["value"] == ""


def test_sensitive_required_field_never_calls_provider(session, make_job, tmp_path):
    _add_fact(session)
    app, job = _make_ready_app(session, make_job)

    def fake_snapshot(url, adapter, screenshot_file):
        screenshot_file.parent.mkdir(parents=True, exist_ok=True)
        screenshot_file.write_bytes(b"png")
        return FormSnapshot(
            adapter="greenhouse",
            form_url=url,
            fields=[
                FormField(key="salary_q", label="Expected salary (AED)", kind="text", required=True, options=[]),
            ],
            blocker=None,
        )

    fake_prov = FakeProvider([{"answer": "10000"}])
    prev = prepare_application(
        session,
        app,
        root=tmp_path / "docs",
        providers={"fake": fake_prov},
        snapshot=fake_snapshot,
    )
    assert len(fake_prov.calls) == 0
    payload = json.loads(prev.payload_json)
    assert payload["fields"][0]["value"] == ""
    assert prev.blocker == "missing_answer"


def test_select_draft_not_in_options_is_discarded(session, make_job):
    _add_fact(session)
    job = make_job()
    field = FormField(
        key="lang_level",
        label="English proficiency",
        kind="select",
        required=False,
        options=["Fluent", "Intermediate", "Basic"],
    )
    bad_prov = FakeProvider([{"answer": "Native speaker"}])
    assert draft_answer(session, job, field, {"fake": bad_prov}) == ""

    good_prov = FakeProvider([{"answer": "Fluent"}])
    assert draft_answer(session, job, field, {"fake": good_prov}) == "Fluent"


def test_board_resolve_path_skips_sensitive_and_drafts_optional(session, make_job, tmp_path):
    _add_fact(session)
    app, job = _make_ready_app(
        session,
        make_job,
        source="linkedin",
        apply_url="https://www.linkedin.com/jobs/view/12345",
    )
    prof_dir = tmp_path / "browser-profiles" / "linkedin"
    prof_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    prof_dir.chmod(0o700)
    (prof_dir / "Cookies").write_text("ok")

    def fake_board_read(board, url, *, resolve, screenshot_to, open_context):
        screenshot_to.parent.mkdir(parents=True, exist_ok=True)
        screenshot_to.write_bytes(b"png")
        opt_field = FormField(key="proj_q", label="Describe a security project you are proud of", kind="textarea", required=False, options=[])
        sens_field = FormField(key="notice_q", label="Notice period", kind="text", required=True, options=[])
        assert resolve(opt_field) == "Built an intrusion detection lab in Python."
        assert resolve(sens_field) is None
        return FormSnapshot(
            adapter="linkedin",
            form_url=url,
            fields=[opt_field, sens_field],
            blocker=None,
        )

    fake_prov = FakeProvider([
        {"answer": "Built an intrusion detection lab in Python."},
        {"answer": "Built an intrusion detection lab in Python."},
    ])
    prev = prepare_application(
        session,
        app,
        root=tmp_path / "docs",
        providers={"fake": fake_prov},
        resolve_url=lambda _: None,
        enabled_adapters=["linkedin"],
        board_read=fake_board_read,
        open_context=lambda: None,
    )
    assert len(fake_prov.calls) == 2
    payload = json.loads(prev.payload_json)
    by_key = {f["key"]: f for f in payload["fields"]}
    assert by_key["proj_q"]["value"] == "Built an intrusion detection lab in Python."
    assert by_key["proj_q"]["source"] == "ai_draft"
    assert by_key["proj_q"]["sensitive"] is False
    assert by_key["notice_q"]["value"] == ""
    assert by_key["notice_q"]["sensitive"] is True


def test_draft_endpoint_responses(client, session, make_job):
    _add_fact(session)
    app, job = _make_ready_app(session, make_job)
    save_preview(
        session,
        app,
        {
            "adapter": "greenhouse",
            "apply_url": job.apply_url,
            "fields": [
                {"key": "why_join", "label": "Why do you want to join Careem?", "kind": "textarea", "required": False, "value": "", "source": "", "sensitive": False, "options": []},
                {"key": "visa", "label": "Do you require visa sponsorship?", "kind": "text", "required": True, "value": "", "source": "", "sensitive": True, "options": []},
                {"key": "filled_q", "label": "Which languages do you speak?", "kind": "text", "required": False, "value": "English", "source": "user_edit", "sensitive": False, "options": []},
                {"key": "empty_ai", "label": "Describe your cloud architecture experience", "kind": "textarea", "required": False, "value": "", "source": "", "sensitive": False, "options": []},
            ],
            "files": [],
        },
    )

    client.app.state.ai_providers = {"fake": FakeProvider([{"answer": "I admire Careem's engineering culture."}])}
    resp_ok = client.post(f"/api/review/{app.id}/fields/why_join/draft")
    assert resp_ok.status_code == 200, resp_ok.text
    body = resp_ok.json()
    assert body["value"] == "I admire Careem's engineering culture."
    assert body["source"] == "ai_draft"

    latest = latest_preview(session, app.id)
    stored = next(f for f in json.loads(latest.payload_json)["fields"] if f["key"] == "why_join")
    assert stored["value"] == "I admire Careem's engineering culture."
    assert stored["source"] == "ai_draft"

    resp_sens = client.post(f"/api/review/{app.id}/fields/visa/draft")
    assert resp_sens.status_code == 422
    assert resp_sens.json() == {"detail": "Sensitive question: answer it yourself"}

    resp_conflict = client.post(f"/api/review/{app.id}/fields/filled_q/draft")
    assert resp_conflict.status_code == 409

    resp_missing = client.post(f"/api/review/{app.id}/fields/nonexistent_key/draft")
    assert resp_missing.status_code == 404

    client.app.state.ai_providers = {"fake": FakeProvider([{"answer": ""}])}
    resp_empty = client.post(f"/api/review/{app.id}/fields/empty_ai/draft")
    assert resp_empty.status_code == 422
    assert resp_empty.json() == {"detail": "Your confirmed facts do not answer this question"}


def test_tailored_cv_keyword_defaults_and_filtering(session, make_job, tmp_path):
    legacy = TailoredCV.model_validate({
        "sections": [{"kind": "skills", "items": [{"text": "Python", "source_fact_ids": [1]}]}],
    })
    assert legacy.matched_keywords == []
    assert legacy.missing_keywords == []

    explicit = TailoredCV.model_validate({
        "sections": [{"kind": "skills", "items": [{"text": "Python", "source_fact_ids": [1]}]}],
        "matched_keywords": ["Python"],
        "missing_keywords": ["Kubernetes"],
    })
    assert explicit.matched_keywords == ["Python"]
    assert explicit.missing_keywords == ["Kubernetes"]

    fact = _add_fact(session, kind="skill", text="Python", data={"name": "Python"})
    job = make_job(title="Security Intern", description="Looking for Python and SIEM skills.")
    app = create_application(session, job)
    transition(session, app, Status.EVALUATED, actor="system")

    fake_providers = {
        "fake": FakeProvider([
            {
                "summary": None,
                "sections": [{"kind": "skills", "items": [{"text": "Python", "source_fact_ids": [fact.id], "job_quotes": []}]}],
                "missing_information": [],
                "notes": [],
                "matched_keywords": ["python", "ImaginaryTool"],
                "missing_keywords": ["SIEM", "NonexistentBuzzword"],
            },
            {
                "decisions": [{"claim_id": "skills[0]", "supported": True, "reason": "Exact confirmed skill"}],
            },
        ])
    }
    doc = documents.generate_document(session, job, "cv", tmp_path / "docs", providers=fake_providers)
    meta = json.loads(doc.factcheck_json)
    assert meta["payload"]["matched_keywords"] == ["python"]
    assert meta["payload"]["missing_keywords"] == ["SIEM"]


def test_standard_adapter_payload_includes_sensitive_kind_options(session, make_job, tmp_path):
    _add_fact(session)
    app, job = _make_ready_app(session, make_job)

    def fake_snapshot(url, adapter, screenshot_file):
        screenshot_file.parent.mkdir(parents=True, exist_ok=True)
        screenshot_file.write_bytes(b"png")
        return FormSnapshot(
            adapter="greenhouse",
            form_url=url,
            fields=[
                FormField(key="visa_q", label="Do you require visa sponsorship?", kind="text", required=True, options=[]),
                FormField(key="why_company", label="Why do you want to join this company?", kind="textarea", required=False, options=[]),
            ],
            blocker=None,
        )

    fake_prov = FakeProvider([{"answer": "I want to build reliable security systems here."}])
    prev = prepare_application(
        session,
        app,
        root=tmp_path / "docs",
        providers={"fake": fake_prov},
        snapshot=fake_snapshot,
    )
    assert len(fake_prov.calls) == 1
    assert "visa" not in json.dumps(fake_prov.calls[0]).lower()
    payload = json.loads(prev.payload_json)
    by_key = {f["key"]: f for f in payload["fields"]}
    assert by_key["visa_q"]["sensitive"] is True
    assert by_key["visa_q"]["kind"] == "text"
    assert by_key["visa_q"]["options"] == []
    assert by_key["visa_q"]["value"] == ""
    assert by_key["why_company"]["sensitive"] is False
    assert by_key["why_company"]["kind"] == "textarea"
    assert by_key["why_company"]["options"] == []
    assert by_key["why_company"]["source"] == "ai_draft"

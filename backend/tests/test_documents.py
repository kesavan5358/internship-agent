import json
from pathlib import Path

import pytest
from sqlmodel import select

from internship_agent import ai, documents, factcheck
from internship_agent.db import utcnow
from internship_agent.document_schemas import TailoredCV
from internship_agent.models import AITask, Application, Approval, Document, ProfileFact
from internship_agent.tracker import create_application, transition, Status


@pytest.fixture
def setup_doc(session, make_job, tmp_path, monkeypatch):
    skill = ProfileFact(kind="skill", text="Python", confirmed_at=utcnow())
    project = ProfileFact(kind="project", text="SOC Lab", confirmed_at=utcnow())
    session.add_all([skill, project]); session.commit()
    bullet = ProfileFact(kind="project_bullet", text="Analyzed logs from 3 hosts using Python", data_json=json.dumps({"project_id": project.id}), confirmed_at=utcnow())
    contact = ProfileFact(kind="contact", text="name: Test Candidate", data_json=json.dumps({"field": "name", "value": "Test Candidate"}), confirmed_at=utcnow())
    session.add_all([bullet, contact]); session.commit()
    job = make_job(description="Paid SOC internship in Dubai. Python log analysis with mentoring.")
    app = create_application(session, job)
    transition(session, app, Status.EVALUATED, "system")
    payload = {"sections": [{"kind": "skills", "items": [{"text": "Python", "source_fact_ids": [skill.id]}]}, {"kind": "projects", "items": [{"text": bullet.text, "source_fact_ids": [bullet.id]}]}]}
    judge = {"decisions": [{"claim_id": "skills:0", "supported": True, "reason": "Exact confirmed skill"}, {"claim_id": "projects:0", "supported": True, "reason": "Exact confirmed lab work"}]}
    def fake_pdf(source, target, **kwargs):
        Path(target).write_bytes(b"%PDF-1.4\nsynthetic PDF for service tests")
        return target
    monkeypatch.setattr(documents.rendering, "convert_pdf", fake_pdf)
    return job, app, payload, judge, tmp_path / "artifacts", bullet


def generate(session, setup_doc, responses):
    job, _, _, _, root, _ = setup_doc
    return documents.generate_document(session, job, "cv", root, providers={"fake": ai.FakeProvider(responses)})


def test_success_exports_and_advances(session, setup_doc):
    job, app, payload, judge, root, _ = setup_doc
    doc = generate(session, setup_doc, [payload, judge])
    assert doc.status == "ready"
    assert doc.version == 1 and doc.sha256
    assert documents.download_path(session, doc, root, "docx").is_file()
    assert documents.download_path(session, doc, root, "pdf").is_file()
    assert app.status == "CV Prepared"
    assert "confirmed_master_profile" in doc.change_summary
    assert documents.read_document(session, doc, root)["downloads"]
    letter = {"paragraphs": [{"text": "My Python lab work would support your SOC internship.", "source_fact_ids": [setup_doc[5].id]}]}
    verdict = {"decisions": [{"claim_id": "paragraph:0", "supported": True, "reason": "Supported lab relevance and prospective interest"}]}
    cover = documents.generate_document(session, job, "cover_letter", root, providers={"fake": ai.FakeProvider([letter, verdict])})
    assert cover.status == "ready"
    assert app.status == "Ready for Review"


def test_bad_claim_no_export(session, setup_doc):
    payload, judge, root = setup_doc[2:5]
    payload["sections"][1]["items"][0]["text"] = "Analyzed logs from 9000 hosts"
    doc = generate(session, setup_doc, [payload])
    assert doc.status == "needs_review"
    assert not list(root.rglob("*.docx"))
    assert not documents.read_document(session, doc, root)["downloads"]


def test_negative_and_incomplete_judge_block(session, setup_doc):
    payload, judge, root = setup_doc[2:5]
    judge["decisions"][0]["supported"] = False
    doc = generate(session, setup_doc, [payload, judge])
    assert doc.status == "needs_review"
    doc = generate(session, setup_doc, [payload, {"decisions": []}])
    assert doc.status == "needs_review"
    assert doc.version == 2
    assert not list(root.rglob("*.pdf"))


def test_changed_profile_blocks_download(session, setup_doc):
    payload, judge, root, bullet = setup_doc[2:]
    doc = generate(session, setup_doc, [payload, judge])
    bullet.text += " (corrected)"; session.add(bullet); session.commit()
    with pytest.raises(documents.DocumentError, match="changed"):
        documents.download_path(session, doc, root, "docx")
    assert documents.read_document(session, doc, root)["status"] == "needs_review"


def test_tampered_export_and_path_escape_block(session, setup_doc):
    payload, judge, root = setup_doc[2:5]
    doc = generate(session, setup_doc, [payload, judge])
    path = documents.download_path(session, doc, root, "docx")
    path.write_bytes(b"tampered")
    with pytest.raises(documents.DocumentError, match="changed"):
        documents.download_path(session, doc, root, "docx")
    doc.docx_path = "../escape.docx"
    with pytest.raises(documents.DocumentError, match="escapes"):
        documents.download_path(session, doc, root, "docx")


def test_generation_queue_then_judge_queue_and_complete(session, setup_doc):
    job, app, payload, judge, root, _ = setup_doc
    with pytest.raises(ai.AIQueued) as queued:
        documents.generate_document(session, job, "cv", root, providers={})
    first = queued.value.task_id
    with pytest.raises(ai.AIQueued) as checking:
        ai.submit_task(session, first, payload)
    assert session.get(AITask, first).status == "done"
    doc = session.exec(select(Document)).one()
    assert doc.status == "checking"
    assert not list(root.rglob("*.docx"))
    ai.submit_task(session, checking.value.task_id, judge)
    assert doc.status == "ready"


def test_provider_receives_no_contact_or_nested_unconfirmed_bullets(session, setup_doc):
    payload, judge = setup_doc[2:4]
    project = session.exec(select(ProfileFact).where(ProfileFact.kind == "project")).one()
    project.data_json = json.dumps({"bullets": ["Secret unconfirmed achievement"]})
    session.add(project); session.commit()
    provider = ai.FakeProvider([payload, judge])
    documents.generate_document(session, setup_doc[0], "cv", setup_doc[4], providers={"fake": provider})
    for call in provider.calls:
        assert "Test Candidate" not in call["prompt"]
        assert "Secret unconfirmed" not in call["prompt"]


def test_conversion_failure_and_regeneration_leave_old_version(session, setup_doc, monkeypatch):
    payload, judge, root = setup_doc[2:5]
    doc1 = generate(session, setup_doc, [payload, judge])
    original = documents.download_path(session, doc1, root, "pdf").read_bytes()
    def fail(*args, **kwargs):
        raise documents.rendering.RenderError("Conversion timeout")
    monkeypatch.setattr(documents.rendering, "convert_pdf", fail)
    doc2 = generate(session, setup_doc, [payload, judge])
    assert doc2.status == "failed" and doc2.version == 2
    assert documents.download_path(session, doc1, root, "pdf").read_bytes() == original


def test_queue_completion_api_and_ready_download(engine, session, setup_doc):
    from fastapi.testclient import TestClient
    from internship_agent.main import create_app
    job, _, payload, judge, root, _ = setup_doc
    app = create_app(engine, "token", ai_providers={})
    app.state.document_root = root
    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": "token"})
    generation = client.post(f"/api/jobs/{job.id}/documents", json={"kind": "cv"})
    assert generation.status_code == 202
    first = generation.json()["task_id"]
    check = client.post(f"/api/ai/tasks/{first}/submit", json={"output": payload})
    assert check.status_code == 202, check.text
    finished = client.post(f'/api/ai/tasks/{check.json()["task_id"]}/submit', json={"output": judge})
    assert finished.status_code == 200, finished.text
    doc = client.get(f"/api/jobs/{job.id}/documents").json()[0]
    assert doc["status"] == "ready"
    assert client.get(doc["downloads"]["docx"]).status_code == 200


def test_approved_application_with_consumed_approval_freezes_documents(session, setup_doc):
    job, app, payload, judge, root, _ = setup_doc
    app.status = Status.APPROVED
    session.add(app)
    session.add(Approval(application_id=app.id, payload_sha256="a" * 64, consumed_at=utcnow()))
    session.commit()

    with pytest.raises(documents.DocumentError, match="documents are frozen"):
        documents.generate_document(session, job, "cv", root)
    session.refresh(app)
    assert app.status == Status.APPROVED


def test_resume_returns_409_for_consumed_approval(engine, session, setup_doc):
    from fastapi.testclient import TestClient
    from internship_agent.main import create_app
    job, app, _, _, root, _ = setup_doc
    app.status = Status.APPROVED
    session.add(app)
    session.add(Approval(application_id=app.id, payload_sha256="a" * 64, consumed_at=utcnow()))
    doc = Document(job_id=job.id, kind="cv", version=1)
    session.add(doc)
    session.commit()
    session.refresh(doc)

    web = create_app(engine, "token", ai_providers={})
    web.state.document_root = root
    client = TestClient(web, base_url="http://127.0.0.1", headers={"X-Session-Token": "token"})
    response = client.post(f"/api/documents/{doc.id}/resume")
    assert response.status_code == 409
    assert "documents are frozen" in response.json()["detail"]

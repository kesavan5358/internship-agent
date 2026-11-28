"""Router contract tests; document workflow tests use the real service below."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from internship_agent import ai, document_api, documents
from internship_agent.main import create_app
from internship_agent.models import Document

TOKEN = "document-test-token"


@pytest.fixture
def client(engine, tmp_path):
    app = create_app(engine, TOKEN, ai_providers={"fake": ai.FakeProvider([])})
    # Parent main may already include the router when these tests are integrated.
    if "/api/documents/{document_id}" not in app.openapi()["paths"]:
        app.include_router(document_api.router)
    app.state.document_root = tmp_path / "documents"
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN}) as result:
        yield result


@pytest.fixture
def document(session, make_job):
    row = Document(job_id=make_job().id, kind="cv", status="ready")
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def serialized(session, row, root):
    return {"id": row.id, "job_id": row.job_id, "kind": row.kind,
            "status": row.status, "payload": {"sections": []},
            "factcheck": {"passed": True}, "metadata": {"version": row.version},
            "downloads": {"docx": f"/api/documents/{row.id}/download/docx"}}


@pytest.mark.parametrize("status", ["ready", "needs_review"])
@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_generate_passes_service_inputs(client, make_job, monkeypatch, status, kind):
    job = make_job()

    def generate(session, actual_job, actual_kind, root, providers=None):
        assert actual_job.id == job.id
        assert actual_kind == kind
        assert root == client.app.state.document_root
        assert providers is client.app.state.ai_providers
        row = Document(job_id=job.id, kind=kind, status=status)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row

    monkeypatch.setattr(documents, "generate_document", generate)
    monkeypatch.setattr(documents, "read_document", serialized)
    response = client.post(f"/api/jobs/{job.id}/documents", json={"kind": kind})
    assert response.status_code == 201, response.text
    assert response.json()["status"] == status
    assert response.json()["kind"] == kind
    assert response.json()["payload"] == {"sections": []}
    assert response.json()["factcheck"]["passed"]


def test_queue_recovers_latest_job_and_kind(client, session, document, make_job, monkeypatch):
    job_id = document.job_id
    # A newer unrelated document must not be returned.
    unrelated = Document(job_id=make_job().id, kind="cv")
    session.add(unrelated)
    session.commit()
    created = []

    def generate(session, job, kind, root, providers=None):
        row = Document(job_id=job.id, kind=kind, version=2, status="queued")
        session.add(row)
        session.commit()
        session.refresh(row)
        created.append(row.id)
        session.add(Document(job_id=job.id, kind="cover_letter"))
        session.commit()
        raise ai.AIQueued(123)

    monkeypatch.setattr(documents, "generate_document", generate)
    response = client.post(f"/api/jobs/{job_id}/documents", json={"kind": "cv"})
    assert response.status_code == 202
    assert response.json() == {"queued": True, "task_id": 123, "document_id": created[0]}


def test_list_and_detail_preserve_service_payload(client, document, monkeypatch):
    monkeypatch.setattr(documents, "read_document", serialized)
    detail = client.get(f"/api/documents/{document.id}")
    assert detail.status_code == 200
    listing = client.get(f"/api/jobs/{document.job_id}/documents")
    assert listing.status_code == 200
    assert listing.json() == [detail.json()]
    assert detail.json()["metadata"] == {"version": 1}
    assert "docx" in detail.json()["downloads"]


def test_empty_list_and_missing_resources(client, make_job):
    assert client.get(f"/api/jobs/{make_job().id}/documents").json() == []
    for method, url, kwargs in [
        ("post", "/api/jobs/999999/documents", {"json": {"kind": "cv"}}),
        ("get", "/api/jobs/999999/documents", {}),
        ("get", "/api/documents/999999", {}),
        ("get", "/api/documents/999999/download/pdf", {}),
    ]:
        assert getattr(client, method)(url, **kwargs).status_code == 404


@pytest.mark.parametrize("body", [{}, {"kind": "resume"}, {"kind": "cv", "contact": "private"}])
def test_invalid_request(client, make_job, body):
    assert client.post(f"/api/jobs/{make_job().id}/documents", json=body).status_code == 422


def test_model_validation_error(client, document, monkeypatch):
    def invalid(*args, **kwargs):
        from internship_agent.document_schemas import TailoredCV
        TailoredCV.model_validate({})

    monkeypatch.setattr(documents, "generate_document", invalid)
    assert client.post(f"/api/jobs/{document.job_id}/documents", json={"kind": "cv"}).status_code == 422


@pytest.mark.parametrize("operation", ["generate", "list", "read", "download"])
def test_workflow_conflicts(client, document, monkeypatch, operation):
    def invalid(*args, **kwargs):
        raise documents.DocumentError("Document snapshot is stale")

    target = {"generate": "generate_document", "list": "read_document",
              "read": "read_document", "download": "download_path"}[operation]
    monkeypatch.setattr(documents, target, invalid)
    if operation == "generate":
        response = client.post(f"/api/jobs/{document.job_id}/documents", json={"kind": "cv"})
    else:
        url = {"list": f"/api/jobs/{document.job_id}/documents",
               "read": f"/api/documents/{document.id}",
               "download": f"/api/documents/{document.id}/download/pdf"}[operation]
        response = client.get(url)
    assert response.status_code == 409
    assert response.json()["detail"] == "Document snapshot is stale"


@pytest.mark.parametrize("format", ["docx", "pdf"])
def test_download_validated_path_and_safe_filename(client, document, monkeypatch, tmp_path, format):
    path = tmp_path / f"untrusted name.{format}"
    path.write_bytes(b"document bytes")

    def download(session, row, root, actual_format):
        assert row.id == document.id
        assert root == client.app.state.document_root
        assert actual_format == format
        return path

    monkeypatch.setattr(documents, "download_path", download)
    response = client.get(f"/api/documents/{document.id}/download/{format}")
    assert response.status_code == 200
    assert response.content == b"document bytes"
    assert response.headers["content-type"] == document_api.MEDIA_TYPES[format]
    assert response.headers["content-disposition"] == f'attachment; filename="cv-{document.id}-v1.{format}"'
    assert client.get(f"/api/documents/{document.id}/download/txt").status_code == 422


def test_authentication_covers_all_routes(client, document):
    for method, url, kwargs in [
        ("post", f"/api/jobs/{document.job_id}/documents", {"json": {"kind": "cv"}}),
        ("get", f"/api/jobs/{document.job_id}/documents", {}),
        ("get", f"/api/documents/{document.id}", {}),
        ("get", f"/api/documents/{document.id}/download/pdf", {}),
    ]:
        response = getattr(client, method)(url, headers={"X-Session-Token": "wrong"}, **kwargs)
        assert response.status_code == 403


def test_default_document_root(client):
    del client.app.state.document_root
    from starlette.requests import Request
    request = Request({"type": "http", "app": client.app})
    assert document_api.document_root(request) == Path(__file__).resolve().parents[2] / "data" / "documents"


def test_real_generation_keeps_contact_out_of_provider_prompts(client, session, make_job, monkeypatch):
    from internship_agent import rendering
    from internship_agent.db import utcnow
    from internship_agent.models import ProfileFact

    skill = ProfileFact(kind="skill", text="Python", confirmed_at=utcnow())
    contact = ProfileFact(kind="contact", text="ada@example.test",
                          data_json='{"name":"Ada Example","email":"ada@example.test","phone":"+968 91234567"}',
                          confirmed_at=utcnow())
    session.add_all([skill, contact])
    session.commit()
    session.refresh(skill)
    job = make_job(description="Paid internship. Visa sponsorship available. Required: Python")
    from internship_agent.matching import evaluate_job
    evaluate_job(session, job)
    provider = ai.FakeProvider([
        {"sections": [{"kind": "skills", "items": [
            {"text": "Python", "source_fact_ids": [skill.id]},
        ]}]},
        {"decisions": [{"claim_id": "skills:0", "supported": True,
                        "reason": "Exactly matches the confirmed skill."}]},
    ])
    client.app.state.ai_providers = {"fake": provider}

    def convert(source, target, **kwargs):
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"%PDF-1.7\nmock conversion")
        return target

    monkeypatch.setattr(rendering, "convert_pdf", convert)
    if hasattr(documents, "convert_pdf"):
        monkeypatch.setattr(documents, "convert_pdf", convert)
    response = client.post(f"/api/jobs/{job.id}/documents", json={"kind": "cv"})
    assert response.status_code == 201, response.text
    document_id = response.json()["id"]
    assert response.json()["status"] == "ready"
    assert len(provider.calls) == 2
    for call in provider.calls:
        text = call["system"] + call["prompt"]
        for private in ("Ada Example", "ada@example.test", "+968 91234567"):
            assert private not in text
    assert client.get(f"/api/documents/{document_id}").status_code == 200
    assert client.get(f"/api/documents/{document_id}/download/docx").status_code == 200
    assert client.get(f"/api/documents/{document_id}/download/pdf").status_code == 200

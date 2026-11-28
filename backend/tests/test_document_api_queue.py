"""Queue API failures must preserve document gates and completed work."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from internship_agent.main import create_app
from internship_agent.models import AITask, Document
from internship_agent.tracker import Status
from test_documents import setup_doc  # noqa: F401


@pytest.fixture
def client(engine, setup_doc):
    app = create_app(engine, "token", ai_providers={})
    app.state.document_root = setup_doc[4]
    with TestClient(
        app, base_url="http://127.0.0.1", headers={"X-Session-Token": "token"},
    ) as client:
        yield client


def queue_generation(client, job, kind="cv"):
    response = client.post(f"/api/jobs/{job.id}/documents", json={"kind": kind})
    assert response.status_code == 202, response.text
    return response.json()["task_id"]


def submit(client, task_id, output):
    return client.post(f"/api/ai/tasks/{task_id}/submit", json={"output": output})


@pytest.mark.parametrize("stage", ["generation", "judge"])
def test_stale_facts_block_queued_export(client, session, setup_doc, stage):
    job, app, payload, judge, root, bullet = setup_doc
    task_id = queue_generation(client, job)
    if stage == "judge":
        response = submit(client, task_id, payload)
        assert response.status_code == 202, response.text
        task_id = response.json()["task_id"]

    bullet.text += " (corrected)"
    session.add(bullet)
    session.commit()
    response = submit(client, task_id, payload if stage == "generation" else judge)
    assert response.status_code == (409 if stage == "generation" else 200), response.text
    if stage == "generation":
        assert "changed" in response.json()["detail"]

    session.expire_all()
    task = session.get(AITask, task_id)
    assert task.status == ("pending" if stage == "generation" else "done")
    doc = session.exec(select(Document)).one()
    assert doc.status == ("draft" if stage == "generation" else "needs_review")
    assert doc.docx_path is None and doc.pdf_path is None
    assert not list(root.rglob("*.docx"))
    assert not list(root.rglob("*.pdf"))
    listed = client.get(f"/api/jobs/{job.id}/documents").json()
    assert listed[0]["downloads"] == {}
    if stage == "judge":
        assert any("changed" in issue["reason"] for issue in listed[0]["factcheck"]["issues"])
    session.refresh(app)
    assert app.status == Status.EVALUATED
    assert app.cv_doc_id is None


def test_unknown_submission_does_not_consume_pending_generation(client, session, setup_doc):
    job, _, payload, _, _, _ = setup_doc
    task_id = queue_generation(client, job)
    response = submit(client, task_id + 1000, payload)
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Task not found"
    session.expire_all()
    assert session.get(AITask, task_id).status == "pending"
    assert len(session.exec(select(AITask)).all()) == 1
    assert session.exec(select(Document)).one().status == "draft"


def test_duplicate_submissions_do_not_requeue_or_repeat_exports(client, session, setup_doc):
    job, _, payload, judge, root, _ = setup_doc
    generation_id = queue_generation(client, job)
    response = submit(client, generation_id, payload)
    assert response.status_code == 202, response.text
    judge_id = response.json()["task_id"]
    duplicate = submit(client, generation_id, payload)
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"] == "Task is not pending"
    session.expire_all()
    assert len(session.exec(select(AITask)).all()) == 2
    assert session.get(AITask, judge_id).status == "pending"
    assert session.exec(select(Document)).one().status == "checking"

    finished = submit(client, judge_id, judge)
    assert finished.status_code == 200, finished.text
    exports = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert len(exports) == 2
    duplicate = submit(client, judge_id, judge)
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"] == "Task is not pending"
    session.expire_all()
    assert len(session.exec(select(AITask)).all()) == 2
    assert session.exec(select(Document)).one().status == "ready"
    assert exports == {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_missing_counterpart_allows_successful_completion(client, session, setup_doc, kind):
    job, app, payload, judge, _, bullet = setup_doc
    if kind == "cover_letter":
        payload = {"paragraphs": [{"text": "My Python lab work would support your SOC internship.", "source_fact_ids": [bullet.id]}]}
        judge = {"decisions": [{"claim_id": "paragraph:0", "supported": True, "reason": "Supported lab relevance"}]}
    generation_id = queue_generation(client, job, kind)
    response = submit(client, generation_id, payload)
    assert response.status_code == 202, response.text
    judge_id = response.json()["task_id"]
    finished = submit(client, judge_id, judge)
    assert finished.status_code == 200, finished.text
    assert finished.json() == {"status": "done"}
    session.expire_all()
    assert session.get(AITask, judge_id).status == "done"
    doc = session.exec(select(Document)).one()
    assert doc.kind == kind and doc.status == "ready"
    listed = client.get(f"/api/jobs/{job.id}/documents").json()
    assert len(listed) == 1
    assert set(listed[0]["downloads"]) == {"docx", "pdf"}
    for url in listed[0]["downloads"].values():
        assert client.get(url).status_code == 200
    session.refresh(app)
    assert app.status == (Status.CV_PREPARED if kind == "cv" else Status.EVALUATED)
    assert (app.cv_doc_id, app.cover_doc_id) == ((doc.id, None) if kind == "cv" else (None, doc.id))

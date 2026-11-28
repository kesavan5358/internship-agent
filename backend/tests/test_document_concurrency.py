"""Trust gates must observe other sessions and claim queued work atomically."""
import json

import pytest
from pydantic import ValidationError
from sqlmodel import Session, select

from internship_agent import ai, documents
from internship_agent.models import AICall, AITask, Application, Document, Job, ProfileFact
from internship_agent.tracker import Status
from test_documents import setup_doc  # noqa: F401


def queue_generation(session, setup_doc):
    with pytest.raises(ai.AIQueued) as queued:
        documents.generate_document(session, setup_doc[0], "cv", setup_doc[4], providers={})
    return queued.value.task_id, session.exec(select(Document)).one().id


def test_preloaded_sessions_submit_generation_only_once(engine, session, setup_doc):
    task_id, doc_id = queue_generation(session, setup_doc)
    with Session(engine) as first, Session(engine) as second:
        # Keep strong references so both identity maps retain the stale rows.
        tasks = [s.get(AITask, task_id) for s in (first, second)]
        docs = [s.get(Document, doc_id) for s in (first, second)]
        assert [task.status for task in tasks] == ["pending", "pending"]
        assert [doc.status for doc in docs] == ["draft", "draft"]

        with pytest.raises(ai.AIQueued) as queued:
            ai.submit_task(first, task_id, setup_doc[2])
        assert tasks[1].status == "pending" and docs[1].status == "draft"
        with pytest.raises(ValueError, match="pending"):
            ai.submit_task(second, task_id, setup_doc[2])
        second.rollback()

    with Session(engine) as fresh:
        tasks = fresh.exec(select(AITask).order_by(AITask.id)).all()
        assert [(task.task, task.status) for task in tasks] == [
            ("tailor_cv", "done"), ("factcheck_judge", "pending"),
        ]
        assert tasks[1].id == queued.value.task_id
        assert json.loads(tasks[0].output_json) == setup_doc[2]
        assert tasks[0].done_at is not None
        assert fresh.get(Document, doc_id).status == "checking"
        assert fresh.exec(select(AICall)).all() == []


@pytest.mark.parametrize("changed", ["job", "fact_text", "fact_data", "fact_unconfirmed"])
def test_current_rejects_other_session_committed_changes(engine, session, setup_doc, changed):
    _, doc_id = queue_generation(session, setup_doc)
    with Session(engine) as first, Session(engine) as second:
        doc = first.get(Document, doc_id)
        job = first.get(Job, doc.job_id)
        fact = first.get(ProfileFact, setup_doc[5].id)
        assert documents._current(first, doc) is job
        old_description, old_text, old_data = job.description, fact.text, fact.data_json

        if changed == "job":
            edited = second.get(Job, job.id)
            edited.description += " Updated requirements."
        else:
            edited = second.get(ProfileFact, fact.id)
            if changed == "fact_text":
                edited.text += " corrected"
            elif changed == "fact_data":
                edited.data_json = json.dumps({"project_id": 999})
            else:
                edited.confirmed_at = None
        second.add(edited)
        second.commit()

        assert (job.description, fact.text, fact.data_json) == (old_description, old_text, old_data)
        assert fact.confirmed_at is not None
        with pytest.raises(documents.DocumentError, match="changed"):
            documents._current(first, doc)


@pytest.mark.parametrize("status", [Status.SUBMITTED, Status.INTERVIEW, Status.REJECTED, Status.OFFER])
def test_completion_rejects_fresh_terminal_application(engine, session, setup_doc, status):
    task_id, doc_id = queue_generation(session, setup_doc)
    with Session(engine) as first, Session(engine) as second:
        task = first.get(AITask, task_id)
        doc = first.get(Document, doc_id)
        app = first.get(Application, setup_doc[1].id)
        assert app.status == Status.EVALUATED
        edited = second.get(Application, app.id)
        edited.status = status
        second.add(edited)
        second.commit()

        assert app.status == Status.EVALUATED
        with pytest.raises(documents.DocumentError, match="immutable"):
            ai.submit_task(first, task.id, setup_doc[2])
        first.rollback()
        assert app.status == status
        assert doc.status == "draft"
        assert task.status == "pending" and task.output_json is None and task.done_at is None
        assert len(first.exec(select(AITask)).all()) == 1
        assert first.exec(select(AICall)).all() == []


def test_invalid_submission_leaves_task_pending(session, setup_doc):
    task_id, doc_id = queue_generation(session, setup_doc)
    with pytest.raises(ValidationError):
        ai.submit_task(session, task_id, {"sections": "invalid"})
    session.commit()
    task = session.get(AITask, task_id)
    assert task.status == "pending" and task.output_json is None and task.done_at is None
    assert session.get(Document, doc_id).status == "draft"
    with pytest.raises(ai.AIQueued):
        ai.submit_task(session, task_id, setup_doc[2])

"""Crash boundaries are recoverable without duplicate tasks or provider calls."""
import json

import pytest
from sqlmodel import select

from internship_agent import ai, documents
from internship_agent.models import AITask, Document
from internship_agent.tracker import Status
from test_documents import setup_doc  # noqa: F401
from test_document_api_queue import client  # noqa: F401


class Interrupted(RuntimeError):
    pass


def queued_generation(session, setup_doc):
    with pytest.raises(ai.AIQueued) as queued:
        documents.generate_document(session, setup_doc[0], "cv", setup_doc[4], providers={})
    return session.get(AITask, queued.value.task_id), session.exec(select(Document)).one()


def resume_queued(session, doc, root):
    with pytest.raises(ai.AIQueued) as queued:
        documents.resume_document(session, doc, root)
    return queued.value.task_id


def test_draft_pending_reuses_generation(session, setup_doc):
    task, doc = queued_generation(session, setup_doc)
    assert resume_queued(session, doc, setup_doc[4]) == task.id
    assert resume_queued(session, doc, setup_doc[4]) == task.id
    assert len(session.exec(select(AITask)).all()) == 1


def test_draft_completed_output_replayed(session, setup_doc):
    task, doc = queued_generation(session, setup_doc)
    task.status = "done"
    task.output_json = json.dumps(setup_doc[2])
    session.add(task)
    session.commit()
    judge_id = resume_queued(session, doc, setup_doc[4])
    assert doc.status == "checking"
    assert resume_queued(session, doc, setup_doc[4]) == judge_id
    assert len(session.exec(select(AITask)).all()) == 2


def test_interrupted_before_judge_creation(session, setup_doc, monkeypatch):
    task, doc = queued_generation(session, setup_doc)
    with monkeypatch.context() as patch:
        def crash(*args, **kwargs):
            raise Interrupted()
        patch.setattr(ai, "run_task", crash)
        with pytest.raises(Interrupted):
            ai.submit_task(session, task.id, setup_doc[2])
    session.rollback()
    session.expire_all()
    assert session.get(AITask, task.id).status == "done"
    assert doc.status == "checking"
    judge_id = resume_queued(session, doc, setup_doc[4])
    assert resume_queued(session, doc, setup_doc[4]) == judge_id
    assert len(session.exec(select(AITask)).all()) == 2
    ai.submit_task(session, judge_id, setup_doc[3])
    assert doc.status == "ready"
    with pytest.raises(ValueError):
        ai.submit_task(session, task.id, setup_doc[2])


def test_interrupted_after_judge_queue_commit(session, setup_doc, monkeypatch):
    task, doc = queued_generation(session, setup_doc)
    real_run = ai.run_task
    def crash_after_queue(*args, **kwargs):
        try:
            real_run(*args, **kwargs)
        except ai.AIQueued:
            raise Interrupted() from None
    with monkeypatch.context() as patch:
        patch.setattr(ai, "run_task", crash_after_queue)
        with pytest.raises(Interrupted):
            ai.submit_task(session, task.id, setup_doc[2])
    session.rollback()
    tasks = session.exec(select(AITask).order_by(AITask.id)).all()
    assert len(tasks) == 2
    assert resume_queued(session, doc, setup_doc[4]) == tasks[1].id


@pytest.mark.parametrize("boundary", ["before_handler", "before_export", "after_ready"])
def test_interrupted_judge_completion(session, setup_doc, monkeypatch, boundary):
    task, doc = queued_generation(session, setup_doc)
    with pytest.raises(ai.AIQueued) as queued:
        ai.submit_task(session, task.id, setup_doc[2])
    judge_id = queued.value.task_id
    with monkeypatch.context() as patch:
        def crash(*args, **kwargs):
            if boundary == "before_handler":
                # Simulate a durable completed output before handler execution.
                session.commit()
            raise Interrupted()
        if boundary == "before_handler":
            patch.setitem(ai.HANDLERS, "factcheck_judge", crash)
        else:
            patch.setattr(documents, "_export" if boundary == "before_export" else "_advance", crash)
        with pytest.raises(Interrupted):
            ai.submit_task(session, judge_id, setup_doc[3])
    session.rollback()
    session.expire_all()
    assert session.get(AITask, judge_id).status == "done"
    resumed = documents.resume_document(session, doc, setup_doc[4])
    assert resumed.status == "ready"
    files = {p: p.read_bytes() for p in setup_doc[4].rglob('*') if p.is_file()}
    documents.resume_document(session, doc, setup_doc[4])
    assert files == {p: p.read_bytes() for p in files}
    assert len(session.exec(select(AITask)).all()) == 2
    session.refresh(setup_doc[1])
    assert setup_doc[1].cv_doc_id == doc.id


def test_failed_conversion_retries_without_duplicate_judgment(session, setup_doc, monkeypatch):
    task, doc = queued_generation(session, setup_doc)
    with pytest.raises(ai.AIQueued) as queued:
        ai.submit_task(session, task.id, setup_doc[2])
    with monkeypatch.context() as patch:
        def fail(source, target):
            target.write_bytes(b'partial')
            raise documents.rendering.RenderError('conversion unavailable')
        patch.setattr(documents.rendering, 'convert_pdf', fail)
        ai.submit_task(session, queued.value.task_id, setup_doc[3])
    assert doc.status == 'failed'
    assert documents.read_document(session, doc, setup_doc[4])['downloads'] == {}
    assert documents.resume_document(session, doc, setup_doc[4]).status == 'ready'
    assert json.loads(doc.factcheck_json)['issues'] == []
    assert len(session.exec(select(AITask)).all()) == 2


@pytest.mark.parametrize('guard', ['stale', 'older', 'terminal'])
def test_recovery_guards_before_queue_or_export(session, setup_doc, guard):
    task, doc = queued_generation(session, setup_doc)
    if guard == 'stale':
        setup_doc[5].text += ' corrected'
        session.add(setup_doc[5])
    elif guard == 'older':
        session.add(Document(job_id=doc.job_id, kind=doc.kind, version=2))
    else:
        setup_doc[1].status = Status.SUBMITTED
        session.add(setup_doc[1])
    session.commit()
    with pytest.raises(documents.DocumentError):
        documents.resume_document(session, doc, setup_doc[4])
    assert len(session.exec(select(AITask)).all()) == 1
    assert not list(setup_doc[4].rglob('*.pdf'))


def test_resume_route_pending_and_not_found(client, session, setup_doc):
    response = client.post(f'/api/jobs/{setup_doc[0].id}/documents', json={'kind': 'cv'})
    data = response.json()
    for _ in range(2):
        resumed = client.post(f'/api/documents/{data["document_id"]}/resume')
        assert resumed.status_code == 202
        assert resumed.json() == data
    assert client.post('/api/documents/999999/resume').status_code == 404
    assert len(session.exec(select(AITask)).all()) == 1


def test_missing_provider_config_fails_closed(tmp_path):
    with pytest.raises(ValueError, match="config is missing"):
        ai.configured_providers(tmp_path / 'absent.toml')


def test_codex_child_uses_chatgpt_and_removes_api_keys(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    for key in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'ANTHROPIC_API_KEY', 'AZURE_OPENAI_API_KEY'):
        monkeypatch.setenv(key, 'test-only-secret')
    monkeypatch.setenv('DOCUMENT_RECOVERY_TEST', 'preserved')
    def run(argv, **kwargs):
        assert 'forced_login_method="chatgpt"' in argv
        assert not any(key.upper().endswith(('API_KEY', 'APIKEY')) for key in kwargs['env'])
        assert kwargs['env']['DOCUMENT_RECOVERY_TEST'] == 'preserved'
        Path(argv[argv.index('-o') + 1]).write_text('{"ok": true}')
        return SimpleNamespace(returncode=0, stderr='')
    monkeypatch.setattr(ai.subprocess, 'run', run)
    assert ai.codex_cli('system', 'prompt', {}, model='test', effort='high', timeout=1)[0] == {'ok': True}
    import os
    assert os.environ['OPENAI_API_KEY'] == 'test-only-secret'

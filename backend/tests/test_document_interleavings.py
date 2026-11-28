"""Deterministic queue interleavings; no external AI providers are used."""

import pytest
from sqlmodel import select

from internship_agent import ai, documents
from internship_agent.models import Approval, Document
from internship_agent.tracker import Status, transition
from test_documents import setup_doc  # noqa: F401


def _inputs(setup_doc, kind):
    if kind == "cv":
        return setup_doc[2:4]
    return (
        {"paragraphs": [{"text": setup_doc[5].text, "source_fact_ids": [setup_doc[5].id]}]},
        {"decisions": [{"claim_id": "paragraph:0", "supported": True, "reason": "Confirmed lab work"}]},
    )


def _ready(session, setup_doc, kind):
    return documents.generate_document(
        session, setup_doc[0], kind, setup_doc[4],
        providers={"fake": ai.FakeProvider(_inputs(setup_doc, kind))},
    )


def _pending(session, setup_doc, kind, stage="judge"):
    with pytest.raises(ai.AIQueued) as generation:
        documents.generate_document(session, setup_doc[0], kind, setup_doc[4], providers={})
    doc = session.exec(select(Document).where(Document.kind == kind).order_by(Document.version.desc())).first()
    if stage == "generation":
        return doc, generation.value.task_id
    with pytest.raises(ai.AIQueued) as judge:
        ai.submit_task(session, generation.value.task_id, _inputs(setup_doc, kind)[0])
    return doc, judge.value.task_id


def _finish(session, setup_doc, kind, task_id, stage="judge"):
    if stage == "generation":
        try:
            ai.submit_task(session, task_id, _inputs(setup_doc, kind)[0])
        except ai.AIQueued as judge:
            task_id = judge.task_id
        except documents.DocumentError:
            session.rollback()
            return
        else:
            return
    try:
        ai.submit_task(session, task_id, _inputs(setup_doc, kind)[1])
    except documents.DocumentError:
        # Rejecting an obsolete result and ignoring it are both safe outcomes.
        session.rollback()


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_late_judge_after_submitted_preserves_pointers_and_exports(session, setup_doc, kind):
    app, root = setup_doc[1], setup_doc[4]
    old, task_id = _pending(session, setup_doc, kind)
    _ready(session, setup_doc, "cv")
    _ready(session, setup_doc, "cover_letter")
    transition(session, app, Status.SUBMITTED, "user")
    pointers = app.cv_doc_id, app.cover_doc_id
    exports = {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}

    _finish(session, setup_doc, kind, task_id)

    session.refresh(app)
    session.refresh(old)
    assert app.status == Status.SUBMITTED
    assert (app.cv_doc_id, app.cover_doc_id) == pointers
    assert {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()} == exports
    assert old.docx_path is None and old.pdf_path is None
    assert not documents.read_document(session, old, root)["downloads"]


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
@pytest.mark.parametrize("stage", ["generation", "judge"])
def test_v1_finishing_after_approved_v2_cannot_replace_it(session, setup_doc, kind, stage):
    app = setup_doc[1]
    old, task_id = _pending(session, setup_doc, kind, stage)
    current = _ready(session, setup_doc, kind)
    _ready(session, setup_doc, "cover_letter" if kind == "cv" else "cv")
    assert (old.version, current.version) == (1, 2)
    transition(session, app, Status.APPROVED, "user")
    approval = Approval(application_id=app.id, payload_sha256="a" * 64)
    session.add(approval)
    session.commit()
    pointers = app.cv_doc_id, app.cover_doc_id

    _finish(session, setup_doc, kind, task_id, stage)

    session.refresh(app)
    session.refresh(approval)
    assert (app.cv_doc_id, app.cover_doc_id) == pointers
    assert getattr(app, "cv_doc_id" if kind == "cv" else "cover_doc_id") == current.id
    # An approval may remain live only for the exact documents it approved.
    assert approval.voided_at is None or app.status != Status.APPROVED


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_regeneration_voids_approval_before_queued_completion(session, setup_doc, kind):
    app = setup_doc[1]
    _ready(session, setup_doc, "cv")
    _ready(session, setup_doc, "cover_letter")
    transition(session, app, Status.APPROVED, "user")
    approval = Approval(application_id=app.id, payload_sha256="b" * 64)
    session.add(approval)
    session.commit()

    _, task_id = _pending(session, setup_doc, kind)
    session.refresh(approval)
    assert approval.voided_at is not None
    assert app.status != Status.APPROVED

    _finish(session, setup_doc, kind, task_id)
    session.refresh(app)
    session.refresh(approval)
    assert app.status != Status.APPROVED
    assert approval.voided_at is not None

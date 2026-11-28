"""Document replacement and tracker lifecycle tests using local fake providers."""

import pytest
from sqlmodel import select

from internship_agent import ai, documents
from internship_agent.models import AITask, ApplicationEvent, Approval, Document
from internship_agent.tracker import Status, transition
from test_documents import setup_doc  # noqa: F401


def _ready(session, setup_doc, kind):
    job, _, payload, judge, root, bullet = setup_doc
    if kind == "cover_letter":
        payload = {"paragraphs": [{"text": bullet.text, "source_fact_ids": [bullet.id]}]}
        judge = {"decisions": [{"claim_id": "paragraph:0", "supported": True, "reason": "Confirmed lab work"}]}
    return documents.generate_document(
        session, job, kind, root, providers={"fake": ai.FakeProvider([payload, judge])},
    )


def _reviewable(session, setup_doc):
    return {kind: _ready(session, setup_doc, kind) for kind in ("cv", "cover_letter")}


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_completed_replacement_voids_approved_payload(session, setup_doc, kind):
    app = setup_doc[1]
    originals = _reviewable(session, setup_doc)
    transition(session, app, Status.APPROVED, "user")
    approval = Approval(application_id=app.id, payload_sha256="c" * 64)
    session.add(approval)
    session.commit()

    replacement = _ready(session, setup_doc, kind)

    session.refresh(app)
    session.refresh(approval)
    assert replacement.status == "ready"
    assert replacement.version == originals[kind].version + 1
    assert app.status == Status.READY_FOR_REVIEW
    assert approval.voided_at is not None
    assert approval.consumed_at is None
    assert approval.payload_sha256 == "c" * 64
    assert app.cv_doc_id == (replacement.id if kind == "cv" else originals["cv"].id)
    assert app.cover_doc_id == (replacement.id if kind == "cover_letter" else originals["cover_letter"].id)


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
@pytest.mark.parametrize("status", [Status.SUBMITTED, Status.INTERVIEW, Status.REJECTED, Status.OFFER])
def test_generation_denied_after_submission_without_side_effects(session, setup_doc, kind, status):
    job, app, _, _, root, _ = setup_doc
    _reviewable(session, setup_doc)
    transition(session, app, Status.SUBMITTED, "user")
    if status in {Status.INTERVIEW, Status.OFFER}:
        transition(session, app, Status.INTERVIEW, "user")
    if status in {Status.REJECTED, Status.OFFER}:
        transition(session, app, status, "user")
    pointers = app.cv_doc_id, app.cover_doc_id
    records = {model: [row.id for row in session.exec(select(model)).all()]
               for model in (Document, AITask, ApplicationEvent)}
    exports = {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    provider = ai.FakeProvider([])

    with pytest.raises(documents.DocumentError, match="immutable"):
        documents.generate_document(session, job, kind, root, providers={"fake": provider})

    session.refresh(app)
    assert app.status == status
    assert (app.cv_doc_id, app.cover_doc_id) == pointers
    assert provider.calls == []
    for model, ids in records.items():
        assert [row.id for row in session.exec(select(model)).all()] == ids
    assert {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()} == exports


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_reading_unchanged_superseded_document_preserves_approval_and_tracker(session, setup_doc, kind):
    app, root = setup_doc[1], setup_doc[4]
    old = _reviewable(session, setup_doc)[kind]
    originals = {fmt: documents.download_path(session, old, root, fmt).read_bytes()
                 for fmt in ("docx", "pdf")}
    current = _ready(session, setup_doc, kind)
    transition(session, app, Status.APPROVED, "user")
    approval = Approval(application_id=app.id, payload_sha256="d" * 64)
    session.add(approval)
    session.commit()
    pointers = app.cv_doc_id, app.cover_doc_id
    event_ids = [event.id for event in session.exec(select(ApplicationEvent)).all()]

    result = documents.read_document(session, old, root)
    assert result["status"] == "ready"
    assert set(result["downloads"]) == {"docx", "pdf"}
    for fmt, content in originals.items():
        assert documents.download_path(session, old, root, fmt).read_bytes() == content

    session.refresh(app)
    session.refresh(approval)
    assert app.status == Status.APPROVED
    assert (app.cv_doc_id, app.cover_doc_id) == pointers
    assert getattr(app, "cv_doc_id" if kind == "cv" else "cover_doc_id") == current.id
    assert approval.voided_at is None
    assert [event.id for event in session.exec(select(ApplicationEvent)).all()] == event_ids

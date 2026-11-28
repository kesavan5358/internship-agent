"""Export failures remain inaccessible even when partial artifacts exist."""

from pathlib import Path

import pytest

from internship_agent import ai, documents
from internship_agent.tracker import Status
from test_documents import setup_doc  # noqa: F401


def _generate(session, setup_doc, kind):
    job, _, payload, judge, root, bullet = setup_doc
    if kind == "cover_letter":
        payload = {"paragraphs": [{"text": bullet.text, "source_fact_ids": [bullet.id]}]}
        judge = {"decisions": [{"claim_id": "paragraph:0", "supported": True,
                                "reason": "Confirmed project bullet"}]}
    return documents.generate_document(
        session, job, kind, root,
        providers={"fake": ai.FakeProvider([payload, judge])},
    )


def _break_export(monkeypatch, stage):
    def fail(*args, **kwargs):
        target = Path(args[3] if stage == "render_docx" else args[1])
        target.write_bytes(b"partial export must never be downloadable")
        raise documents.rendering.RenderError(f"{stage} failed")

    monkeypatch.setattr(documents.rendering, stage, fail)


def _assert_failed(session, doc, root, stage):
    session.refresh(doc)
    assert doc.status == "failed"
    assert doc.docx_path is None and doc.pdf_path is None
    assert not doc.sha256
    detail = documents.read_document(session, doc, root)
    assert detail["status"] == "failed"
    assert detail["downloads"] == {}
    assert any(issue["reason"] == f"{stage} failed"
               for issue in detail["factcheck"]["issues"])
    for format in ("docx", "pdf"):
        with pytest.raises(documents.DocumentError, match="ready"):
            documents.download_path(session, doc, root, format)


@pytest.mark.parametrize("stage", ["render_docx", "convert_pdf"])
@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_first_export_failure_cannot_advance_or_publish(
    session, setup_doc, monkeypatch, stage, kind,
):
    app, root = setup_doc[1], setup_doc[4]
    if kind == "cover_letter":
        _generate(session, setup_doc, "cv")
    prior_status = app.status
    pointers = app.cv_doc_id, app.cover_doc_id
    _break_export(monkeypatch, stage)

    failed = _generate(session, setup_doc, kind)

    _assert_failed(session, failed, root, stage)
    assert failed.version == 1
    session.refresh(app)
    assert app.status == prior_status
    assert (app.cv_doc_id, app.cover_doc_id) == pointers


@pytest.mark.parametrize("stage", ["render_docx", "convert_pdf"])
@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_failed_regeneration_preserves_both_prior_exports_and_blocks_review(
    session, setup_doc, monkeypatch, stage, kind,
):
    app, root = setup_doc[1], setup_doc[4]
    prior = {k: _generate(session, setup_doc, k) for k in ("cv", "cover_letter")}
    assert app.status == Status.READY_FOR_REVIEW
    pointers = app.cv_doc_id, app.cover_doc_id
    originals = {
        (k, format): documents.download_path(session, doc, root, format).read_bytes()
        for k, doc in prior.items() for format in ("docx", "pdf")
    }
    with monkeypatch.context() as patch:
        _break_export(patch, stage)
        failed = _generate(session, setup_doc, kind)

    _assert_failed(session, failed, root, stage)
    assert failed.version == 2
    session.refresh(app)
    assert app.status == Status.CV_PREPARED
    assert (app.cv_doc_id, app.cover_doc_id) == pointers
    for (k, format), content in originals.items():
        session.refresh(prior[k])
        assert prior[k].status == "ready"
        assert documents.download_path(session, prior[k], root, format).read_bytes() == content

    # A fresh counterpart must not treat the older ready version as the latest.
    counterpart = "cover_letter" if kind == "cv" else "cv"
    assert _generate(session, setup_doc, counterpart).status == "ready"
    session.refresh(app)
    assert app.status == Status.CV_PREPARED
    _assert_failed(session, failed, root, stage)

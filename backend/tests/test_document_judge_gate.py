"""Semantic rejection and malformed positive judgments must prevent export."""
import json

import pytest

from internship_agent import ai, documents
from internship_agent.tracker import Status
from test_documents import setup_doc  # noqa: F401


@pytest.mark.parametrize("verdict", ["invented-employment", "incomplete", "duplicate"])
def test_semantic_judge_gate_blocks_export(session, setup_doc, monkeypatch, verdict):
    job, app, payload, judge, root, bullet = setup_doc
    # Keep all generated text free of numbers so numeric checks cannot reject it.
    payload["sections"][1]["items"][0]["text"] = "Analyzed logs using Python"
    if verdict == "invented-employment":
        payload["summary"] = {
            "text": "Worked as a professional security analyst at Acme Security.",
            "source_fact_ids": [bullet.id],
        }
        expected_issue = {
            "claim_id": "summary",
            "reason": "Confirmed lab work does not establish professional employment.",
        }
        judge["decisions"].append({**expected_issue, "supported": False})
    else:
        assert all(decision["supported"] for decision in judge["decisions"])
        if verdict == "incomplete":
            judge["decisions"].pop()
        else:
            judge["decisions"].append(dict(judge["decisions"][0]))
        expected_issue = {
            "claim_id": "document",
            "reason": "Judge must cover every claim exactly once",
        }

    def unexpected_export(*args, **kwargs):
        pytest.fail("Rejected judgment reached document rendering")

    monkeypatch.setattr(documents.rendering, "render_docx", unexpected_export)
    monkeypatch.setattr(documents.rendering, "convert_pdf", unexpected_export)
    provider = ai.FakeProvider([payload, judge])
    doc = documents.generate_document(
        session, job, "cv", root, providers={"fake": provider},
    )

    # Both calls prove deterministic checks passed and the semantic gate ran.
    assert len(provider.calls) == 2
    session.refresh(doc)
    meta = json.loads(doc.factcheck_json)
    assert meta["judge"] == judge
    assert meta["issues"] == [expected_issue]
    assert meta["passed"] is False
    assert doc.status == "needs_review"
    assert doc.docx_path is None and doc.pdf_path is None
    assert not list(root.rglob("*.docx"))
    assert not list(root.rglob("*.pdf"))
    assert documents.read_document(session, doc, root)["downloads"] == {}
    for format in ("docx", "pdf"):
        with pytest.raises(documents.DocumentError, match="Only verified, ready"):
            documents.download_path(session, doc, root, format)
    session.refresh(app)
    assert app.status == Status.EVALUATED
    assert app.cv_doc_id is None

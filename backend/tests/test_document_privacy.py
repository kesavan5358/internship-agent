import json

import pytest
from docx import Document

from internship_agent import ai, documents
from internship_agent.db import utcnow
from internship_agent.models import ProfileFact
from test_documents import setup_doc


@pytest.mark.parametrize("kind", ["cv", "cover_letter"])
def test_contact_and_nested_bullet_privacy_through_generation_and_judge(
    session, setup_doc, kind
):
    job, _, payload, judge, root, bullet = setup_doc
    contact = {"email": "private.candidate@example.test", "phone": "+968 91234567"}
    for field, value in contact.items():
        session.add(ProfileFact(
            kind="contact", text=f"{field}: {value}",
            data_json=json.dumps({"field": field, "value": value}),
            confirmed_at=utcnow(),
        ))
    hidden = "Unconfirmed confidential achievement"
    bullet.data_json = json.dumps({
        **json.loads(bullet.data_json),
        "bullets": [{"text": hidden, "confirmed": False}],
        "title": {"bullets": [{"text": hidden, "confirmed": False}]},
    })
    session.add(bullet)
    session.commit()
    if kind == "cover_letter":
        payload = {"paragraphs": [{"text": bullet.text, "source_fact_ids": [bullet.id]}]}
        judge = {"decisions": [{
            "claim_id": "paragraph:0", "supported": True, "reason": "Confirmed lab work",
        }]}
    provider = ai.FakeProvider([payload, judge])

    doc = documents.generate_document(
        session, job, kind, root, providers={"fake": provider}
    )

    assert doc.status == "ready"
    assert len(provider.calls) == 2
    assert "confirmed_candidate_facts" in provider.calls[0]["prompt"]
    assert "claims_and_cited_evidence" in provider.calls[1]["prompt"]
    for call in provider.calls:
        assert bullet.text in call["prompt"]
        for secret in (*contact.values(), hidden):
            assert secret not in call["prompt"]
            assert secret not in call["system"]
    exported = Document(documents.download_path(session, doc, root, "docx"))
    text = "\n".join(paragraph.text for paragraph in exported.paragraphs)
    for value in contact.values():
        assert value in text
    assert hidden not in text

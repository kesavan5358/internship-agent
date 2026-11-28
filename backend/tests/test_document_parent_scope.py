"""Resolved parent scope reaches judge evidence without exposing unconfirmed bullets."""
import json

import pytest

from internship_agent import factcheck
from internship_agent.db import utcnow
from internship_agent.document_schemas import Claim, CoverLetter, TailoredCV
from internship_agent.models import ProfileFact


@pytest.fixture
def fact(session):
    def create(kind, text, *, confirmed=True, **data):
        row = ProfileFact(kind=kind, text=text, data_json=json.dumps(data),
                          confirmed_at=utcnow() if confirmed else None)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row
    return create


def document(text, ids, section="projects", placement="item"):
    claim = Claim(text=text, source_fact_ids=ids)
    if placement == "paragraph":
        return CoverLetter(paragraphs=[claim])
    return TailoredCV.model_validate({
        "summary": claim if placement == "summary" else None,
        "sections": [{"kind": section, "items": [claim]}],
    })


@pytest.mark.parametrize("family,section", [("project", "projects"), ("experience", "experience")])
@pytest.mark.parametrize("placement", ["item", "summary", "paragraph"])
def test_bullet_only_citation_includes_confirmed_parent_scope(
    session, make_job, fact, family, section, placement,
):
    parent = fact(family, "Guided team lab; candidate assisted only", status="coursework")
    bullet = fact(family + "_bullet", "Analyzed traffic", **{family + "_id": parent.id})
    check = factcheck.deterministic_check(
        session, make_job(), document(bullet.text, [bullet.id], section, placement),
    )
    assert check["passed"], check["issues"]
    # This is the serialized evidence supplied to the semantic judge; no judge call.
    for row in json.loads(json.dumps(check["evidence"])):
        assert [source["id"] for source in row["facts"]] == [bullet.id]
        assert row["parent_context"] == [{
            "id": parent.id, "kind": family, "text": parent.text,
            "data": {"status": "coursework"},
        }]
        assert row["facts"][0]["data"][family + "_id"] == parent.id


@pytest.mark.parametrize("family,section", [("project", "projects"), ("experience", "experience")])
@pytest.mark.parametrize("invalid", ["unconfirmed", "missing", "wrong_kind"])
def test_invalid_parent_rejects_and_supplies_no_parent_context(
    session, make_job, fact, family, section, invalid,
):
    parent_id = 999999
    if invalid != "missing":
        parent_id = fact("skill" if invalid == "wrong_kind" else family,
                         "Private parent qualification", confirmed=invalid != "unconfirmed").id
    bullet = fact(family + "_bullet", "Analyzed traffic", **{family + "_id": parent_id})
    check = factcheck.deterministic_check(
        session, make_job(), document(bullet.text, [bullet.id], section),
    )
    assert not check["passed"]
    assert any(issue["reason"] == "Bullet parent is missing or unconfirmed" for issue in check["issues"])
    assert check["evidence"][0]["parent_context"] == []
    assert "Private parent qualification" not in json.dumps(check["evidence"])


@pytest.mark.parametrize("family,section", [("project", "projects"), ("experience", "experience")])
def test_parent_context_cannot_expose_nested_unconfirmed_bullets(session, make_job, fact, family, section):
    hidden = "Independently protected 913 servers"
    parent = fact(family, "Guided team lab; candidate assisted only",
                  name="Team lab", bullets=[{"text": hidden, "confirmed": False}],
                  nested={"text": hidden}, title={"text": hidden}, unknown=hidden)
    fact(family + "_bullet", hidden, confirmed=False, **{family + "_id": parent.id})
    bullet = fact(family + "_bullet", "Analyzed traffic", **{family + "_id": parent.id})
    check = factcheck.deterministic_check(
        session, make_job(), document(hidden, [bullet.id], section),
    )
    assert not check["passed"]
    assert any("number/date" in issue["reason"] for issue in check["issues"])
    evidence = check["evidence"][0]
    assert evidence["parent_context"][0]["text"] == parent.text
    assert evidence["parent_context"][0]["data"] == {"name": "Team lab"}
    assert hidden not in json.dumps(evidence["facts"] + evidence["parent_context"])
    assert "913" not in json.dumps(evidence["facts"] + evidence["parent_context"])


@pytest.mark.parametrize("number_source", ["parent_id", "parent_text", "parent_data"])
def test_context_does_not_expand_numeric_evidence(session, make_job, fact, number_source):
    parent = fact("project", "Team lab with 713 captures", date="2024")
    bullet = fact("project_bullet", "Analyzed traffic", project_id=parent.id)
    number = {"parent_id": str(parent.id), "parent_text": "713", "parent_data": "2024"}[number_source]
    check = factcheck.deterministic_check(
        session, make_job(), document(f"Analyzed {number} captures", [bullet.id]),
    )
    assert not check["passed"]
    assert any("number/date" in issue["reason"] for issue in check["issues"])
    assert check["evidence"][0]["parent_context"][0]["id"] == parent.id


@pytest.mark.parametrize("family,section", [("project", "projects"), ("experience", "experience")])
def test_parent_context_keeps_owner_guard_per_item_and_allows_aggregate_summary(
    session, make_job, fact, family, section,
):
    parents = [fact(family, scope) for scope in [
        "Guided team lab; candidate assisted only", "Independent personal lab",
    ]]
    bullets = [fact(family + "_bullet", text, **{family + "_id": parent.id})
               for parent, text in zip(parents, ["Assisted traffic analysis", "Built a local lab"])]
    payload = TailoredCV.model_validate({
        "summary": {"text": "Assisted team traffic analysis and built a separate personal lab",
                    "source_fact_ids": [bullet.id for bullet in bullets]},
        "sections": [{"kind": section, "items": [
            {"text": bullet.text, "source_fact_ids": [bullet.id]} for bullet in bullets
        ]}],
    })
    job = make_job()
    check = factcheck.deterministic_check(session, job, payload)
    assert check["passed"], check["issues"]
    assert {source["id"] for source in check["evidence"][0]["parent_context"]} == {
        parent.id for parent in parents
    }
    for row, parent in zip(check["evidence"][1:], parents):
        assert [source["id"] for source in row["parent_context"]] == [parent.id]

    payload.sections[0].items[0].source_fact_ids = [bullet.id for bullet in bullets]
    check = factcheck.deterministic_check(session, job, payload)
    assert not check["passed"]
    assert check["issues"] == [{
        "claim_id": f"{section}:0", "reason": "Claim mixes unrelated projects or employers",
    }]

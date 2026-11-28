"""Preview regressions using synthetic facts only; no provider calls."""
import json

import pytest

from internship_agent import factcheck
from internship_agent.db import utcnow
from internship_agent.document_schemas import Claim, CoverLetter, FactcheckResult, TailoredCV
from internship_agent.models import ProfileFact


def source(session, kind, text, *, confirmed=True, **data):
    row = ProfileFact(kind=kind, text=text, data_json=json.dumps(data),
                      confirmed_at=utcnow() if confirmed else None)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def summary_cv(first, second):
    return TailoredCV(summary=Claim(
        text="Built a packet analyzer and, in a separate project, a log parser.",
        source_fact_ids=[first.id, second.id]), sections=[{
            "kind": "projects", "items": [
                {"text": first.text, "source_fact_ids": [first.id]},
                {"text": second.text, "source_fact_ids": [second.id]},
            ]}])


def test_aggregate_summary_preserves_claim_ids_and_requires_complete_judge(session, make_job):
    first = source(session, "project", "Built a packet analyzer")
    second = source(session, "project", "Built a log parser")
    payload = summary_cv(first, second)
    check = factcheck.deterministic_check(session, make_job(), payload)
    assert check["passed"]
    assert [row["claim_id"] for row in check["evidence"]] == ["summary", "projects:0", "projects:1"]
    assert factcheck.validate_judgment(FactcheckResult(decisions=[]), check["evidence"])
    result = FactcheckResult(decisions=[
        {"claim_id": row["claim_id"], "supported": row["claim_id"] != "summary",
         "reason": "Summary transfers a project outcome" if row["claim_id"] == "summary" else "Supported"}
        for row in check["evidence"]])
    assert factcheck.validate_judgment(result, check["evidence"]) == [
        {"claim_id": "summary", "reason": "Summary transfers a project outcome"}]
    payload.sections[0].items[0].source_fact_ids.append(second.id)
    assert any("unrelated" in issue["reason"] for issue in
               factcheck.deterministic_check(session, make_job(), payload)["issues"])


@pytest.mark.parametrize("failure", ["unconfirmed", "orphan", "invented metric"])
def test_aggregate_summary_still_rejects_bad_evidence(session, make_job, failure):
    first = source(session, "project", "Built a packet analyzer")
    second = source(session, "project", "Built a log parser", confirmed=failure != "unconfirmed")
    payload = summary_cv(first, second)
    if failure == "orphan":
        bullet = source(session, "project_bullet", "Parsed logs", project_id=999999)
        payload.summary.source_fact_ids.append(bullet.id)
    if failure == "invented metric":
        payload.summary.text += " covering 913 servers"
    assert not factcheck.deterministic_check(session, make_job(), payload)["passed"]


@pytest.mark.parametrize("quote", ["Example Security", "Security Analyst Intern", "network monitoring"])
def test_company_title_and_description_context_quotes(session, make_job, quote):
    fact = source(session, "project", "Built a packet analyzer")
    job = make_job(company="Example Security", title="Security Analyst Intern",
                   description="An internship in network monitoring.")
    payload = CoverLetter(paragraphs=[Claim(
        text=f"I would welcome the opportunity to contribute to {quote}. I built a packet analyzer.",
        source_fact_ids=[fact.id], job_quotes=[quote])])
    check = factcheck.deterministic_check(session, job, payload)
    assert check["passed"]
    assert check["evidence"][0]["facts"][0]["text"] == fact.text
    assert check["evidence"][0]["job_quotes"] == [quote]


@pytest.mark.parametrize("quote", ["Example", "example Security", "Security Analyst", " "])
def test_company_and_title_require_entire_exact_value(session, make_job, quote):
    fact = source(session, "project", "Built a packet analyzer")
    payload = CoverLetter(paragraphs=[Claim(text=fact.text, source_fact_ids=[fact.id], job_quotes=[quote])])
    check = factcheck.deterministic_check(session, make_job(company="Example Security", title="Security Analyst Intern"), payload)
    assert any("exact excerpt" in issue["reason"] for issue in check["issues"])


def test_company_numbers_cannot_be_borrowed_as_candidate_metrics(session, make_job):
    fact = source(session, "project", "Built a packet analyzer")
    payload = CoverLetter(paragraphs=[Claim(text="I analyzed 913 networks.",
        source_fact_ids=[fact.id], job_quotes=["Security 913"])])
    check = factcheck.deterministic_check(session, make_job(company="Security 913"), payload)
    assert any("number/date" in issue["reason"] for issue in check["issues"])


@pytest.mark.parametrize("kind", ["cv", "letter"])
def test_optional_notes_default_and_do_not_clear_required_missing_information(session, make_job, kind):
    fact = source(session, "project", "Built a packet analyzer")
    item = {"text": fact.text, "source_fact_ids": [fact.id]}
    payload = (TailoredCV(sections=[{"kind": "projects", "items": [item]}])
               if kind == "cv" else CoverLetter(paragraphs=[item]))
    job = make_job()
    assert payload.notes == []
    payload.notes = ["Learning gap: SIEM", "Synthetic preview role", "Availability unconfirmed; omitted"]
    check = factcheck.deterministic_check(session, job, payload)
    assert check["passed"]
    assert len(check["evidence"]) == 1
    payload.missing_information = ["Mandatory candidate qualification confirmation"]
    assert not factcheck.deterministic_check(session, job, payload)["passed"]
    payload.missing_information = []
    payload.notes.append("Analyzed 913 networks")
    next(factcheck.claims(payload))[2].text = "Analyzed 913 networks"
    assert not factcheck.deterministic_check(session, job, payload)["passed"]

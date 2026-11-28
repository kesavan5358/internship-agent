"""Adversarial provenance checks; no generation, renderer, or external judge."""
import json

import pytest

from internship_agent import factcheck
from internship_agent.db import utcnow
from internship_agent.document_schemas import Claim, CoverLetter, FactcheckResult, TailoredCV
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


def cv(text, ids, kind="projects", **kwargs):
    return TailoredCV.model_validate({"sections": [{"kind": kind, "items": [
        {"text": text, "source_fact_ids": ids, **kwargs},
    ]}]})


def letter(text, ids, **kwargs):
    return CoverLetter(paragraphs=[Claim(text=text, source_fact_ids=ids, **kwargs)])


def rejected(check, reason, claim_id=None):
    assert check["passed"] is False
    assert any(reason.casefold() in issue["reason"].casefold()
               and (claim_id is None or issue["claim_id"] == claim_id)
               for issue in check["issues"]), check


def judgment(*decisions):
    return FactcheckResult.model_validate({"decisions": [
        {"claim_id": key, "supported": supported, "reason": "Evidence reviewed"}
        for key, supported in decisions
    ]})


@pytest.mark.parametrize("unconfirmed", [False, True], ids=["unknown", "unconfirmed"])
def test_invalid_citation_survives_positive_judgment(session, make_job, fact, unconfirmed):
    known = fact("skill", "Python")
    invalid_id = fact("skill", "Python", confirmed=False).id if unconfirmed else 999999
    check = factcheck.deterministic_check(session, make_job(), cv("Python", [known.id, invalid_id], "skills"))
    rejected(check, "Unknown or unconfirmed", "skills:0")
    assert {f["id"] for f in check["evidence"][0]["facts"]} == {known.id}
    # A complete, positive semantic result cannot erase the earlier rejection.
    semantic_issues = factcheck.validate_judgment(judgment(("skills:0", True)), check["evidence"])
    assert semantic_issues == []
    assert check["issues"] + semantic_issues
    assert check["passed"] is False


@pytest.mark.parametrize("kind,fact_kind,text", [
    ("skills", "skill", "Python"), ("certifications", "cert", "Security Fundamentals"),
])
def test_skills_and_certifications_are_exact_confirmed_subsets(session, make_job, fact, kind, fact_kind, text):
    source = fact(fact_kind, text)
    job = make_job()
    assert factcheck.deterministic_check(session, job, cv(text, [source.id], kind))["passed"]
    rejected(factcheck.deterministic_check(session, job, cv(text + " expert", [source.id], kind)), "exactly match")
    wrong_kind = fact("project", text)
    rejected(factcheck.deterministic_check(session, job, cv(text, [wrong_kind.id], kind)), "kind")


def test_invented_metric_cannot_borrow_from_an_uncited_fact(session, make_job, fact):
    source = fact("project", "Built a packet analyzer")
    fact("achievement", "Reduced latency by 37%")
    rejected(factcheck.deterministic_check(session, make_job(),
             cv("Built a packet analyzer reducing latency by 37%", [source.id])), "number/date")


def test_relationship_id_is_context_not_numeric_evidence(session, make_job, fact):
    parent = fact("project", "Packet analyzer")
    bullet = fact("project_bullet", "Analyzed network traffic", project_id=parent.id)
    check = factcheck.deterministic_check(session, make_job(),
            cv(f"Analyzed {parent.id} networks", [bullet.id]))
    rejected(check, "number/date")
    assert check["evidence"][0]["facts"][0]["data"]["project_id"] == parent.id


def test_parent_json_cannot_launder_unconfirmed_bullets(session, make_job, fact):
    parent = fact("project", "Packet analyzer", name="Packet analyzer",
                  bullets=[{"text": "Protected 913 servers", "confirmed": False}])
    fact("project_bullet", "Protected 913 servers", confirmed=False, project_id=parent.id)
    check = factcheck.deterministic_check(session, make_job(), cv("Protected 913 servers", [parent.id]))
    rejected(check, "number/date")
    assert "913" not in json.dumps(check["evidence"][0]["facts"])


def test_safe_fact_data_strips_nested_candidate_assertions(fact):
    source = fact("project_bullet", "Analyzed traffic", project_id=712,
                  experience_id=824, name="Analyzer", status="in progress",
                  bullets=["Invented achievement"], nested={"text": "Invented achievement"},
                  title={"text": "Hidden claim"}, unknown="Invented achievement")
    assert factcheck.safe_fact_data(source) == {
        "project_id": 712, "experience_id": 824, "name": "Analyzer", "status": "in progress",
    }


@pytest.mark.parametrize("family,section", [("project", "projects"), ("experience", "experience")])
def test_parent_and_bullet_must_have_same_owner(session, make_job, fact, family, section):
    first = fact(family, "Alpha work")
    second = fact(family, "Beta work")
    bullet = fact(family + "_bullet", "Analyzed traffic", **{family + "_id": second.id})
    job = make_job()
    rejected(factcheck.deterministic_check(session, job,
             cv("Analyzed traffic", [first.id, bullet.id], section)), "unrelated")
    assert factcheck.deterministic_check(session, job,
           cv("Analyzed traffic", [second.id, bullet.id], section))["passed"]


@pytest.mark.parametrize("missing", [False, True], ids=["unconfirmed-parent", "missing-parent"])
def test_confirmed_bullet_requires_confirmed_parent(session, make_job, fact, missing):
    parent_id = 999999 if missing else fact("project", "Analyzer", confirmed=False).id
    bullet = fact("project_bullet", "Analyzed traffic", project_id=parent_id)
    rejected(factcheck.deterministic_check(session, make_job(), cv(bullet.text, [bullet.id])), "parent")


@pytest.mark.parametrize("status", ["in progress", "pursuing", "expected"])
def test_education_must_preserve_in_progress_status(session, make_job, fact, status):
    source = fact("education", "BSc Computer Science", status=status)
    job = make_job()
    rejected(factcheck.deterministic_check(session, job,
             cv(source.text, [source.id], "education")), "status was dropped")
    assert factcheck.deterministic_check(session, job,
           cv(f"BSc Computer Science ({status})", [source.id], "education"))["passed"]


@pytest.mark.parametrize("quote", ["python", "Python experience!", "   "])
def test_job_quotes_must_be_nonempty_exact_excerpts(session, make_job, fact, quote):
    source = fact("skill", "Python")
    rejected(factcheck.deterministic_check(session, make_job(description="Python experience required."),
             cv("Python", [source.id], "skills", job_quotes=[quote])), "exact excerpt")


def test_exact_job_quote_is_not_candidate_metric_evidence(session, make_job, fact):
    source = fact("project", "Analyzed traffic")
    quote = "Managed 913 servers"
    rejected(factcheck.deterministic_check(session, make_job(description=quote),
             letter(quote, [source.id], job_quotes=[quote])), "number/date")


def test_honest_quote_baseline_and_confirmed_evidence(session, make_job, fact):
    source = fact("project", "Analyzed traffic")
    fact("project", "Unconfirmed invention", confirmed=False)
    quote = "network monitoring"
    check = factcheck.deterministic_check(session, make_job(description=f"Internship in {quote}."),
            letter("I analyzed traffic and would like to contribute to network monitoring.",
                   [source.id], job_quotes=[quote]))
    assert check["passed"] is True
    assert check["issues"] == []
    assert check["evidence"][0]["job_quotes"] == [quote]
    assert check["evidence"][0]["facts"] == [
        {"id": source.id, "kind": "project", "text": source.text, "data": {}},
    ]
    assert factcheck.validate_judgment(judgment(("paragraph:0", True)), check["evidence"]) == []


def test_generic_cover_letter_phrase_fails_with_valid_citation(session, make_job, fact):
    source = fact("project", "Analyzed traffic")
    rejected(factcheck.deterministic_check(session, make_job(),
             letter("I am writing to express interest. I analyzed traffic.", [source.id])), "banned generic")


def test_in_progress_certification_cannot_be_presented_as_completed(session, make_job, fact):
    source = fact("cert", "Security Fundamentals (in progress)", status="in progress")
    job = make_job()
    assert factcheck.deterministic_check(session, job,
           cv(source.text, [source.id], "certifications"))["passed"]
    rejected(factcheck.deterministic_check(session, job,
             cv("Security Fundamentals", [source.id], "certifications")), "status was dropped")


def test_confirmed_metric_passes_without_borrowing_other_evidence(session, make_job, fact):
    parent = fact("project", "Packet analyzer")
    bullet = fact("project_bullet", "Analyzed 37 packet captures", project_id=parent.id)
    check = factcheck.deterministic_check(session, make_job(), cv(bullet.text, [bullet.id]))
    assert check["passed"] is True
    assert check["issues"] == []


def test_contact_fact_cannot_support_candidate_claim(session, make_job, fact):
    source = fact("contact", "Python")
    rejected(factcheck.deterministic_check(session, make_job(),
             letter("Python", [source.id])), "Contact details cannot support")


@pytest.mark.parametrize("contact", ["https://example.test/work", "www.example.test", "ada@example.test"])
def test_claim_links_and_emails_fail_even_when_present_in_source(session, make_job, fact, contact):
    source = fact("project", f"Analyzer {contact}")
    rejected(factcheck.deterministic_check(session, make_job(), cv(source.text, [source.id])), "contact details or links")


@pytest.mark.parametrize("document_kind", ["cv", "cover_letter"])
def test_missing_information_requires_review(session, make_job, fact, document_kind):
    source = fact("skill", "Python")
    payload = cv("Python", [source.id], "skills") if document_kind == "cv" else letter("Python", [source.id])
    payload.missing_information = ["Confirm qualification completion date"]
    check = factcheck.deterministic_check(session, make_job(), payload)
    rejected(check, "requires review", "document")
    assert next(i for i in check["issues"] if i["claim_id"] == "document")["missing"] == payload.missing_information


@pytest.mark.parametrize("decisions", [
    [], [("summary", True)], [("summary", True), ("skills:0", True), ("invented", True)],
    [("summary", True), ("summary", True), ("skills:0", True)],
    [("summary", True), ("invented", True)],
], ids=["empty", "missing", "extra", "duplicate", "substituted"])
def test_judge_requires_complete_exact_coverage_without_duplicates(session, make_job, fact, decisions):
    source = fact("skill", "Python")
    payload = cv("Python", [source.id], "skills")
    payload.summary = Claim(text="Python", source_fact_ids=[source.id])
    evidence = factcheck.deterministic_check(session, make_job(), payload)["evidence"]
    issues = factcheck.validate_judgment(judgment(*decisions), evidence)
    assert issues and issues[0]["claim_id"] == "document"
    assert "exactly once" in issues[0]["reason"]


def test_semantic_rejection_retains_claim_identity_and_reason():
    evidence = [{"claim_id": "summary"}, {"claim_id": "skills:0"}]
    assert factcheck.validate_judgment(judgment(("skills:0", True), ("summary", True)), evidence) == []
    result = judgment(("skills:0", True), ("summary", False))
    result.decisions[1].reason = "The job requires leadership; no cited candidate fact establishes it."
    assert factcheck.validate_judgment(result, evidence) == [
        {"claim_id": "summary", "reason": result.decisions[1].reason},
    ]

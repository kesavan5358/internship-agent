"""Adversarial text contracts against the real schemas and deterministic gate.

No generation, rendering, external judge, or network access is required.
"""
import json

import pytest
from pydantic import ValidationError

from internship_agent import factcheck
from internship_agent.document_schemas import CoverLetter, FactcheckResult, TailoredCV
from internship_agent.models import ProfileFact
from test_documents import setup_doc  # noqa: F401


def document_claim(location, claim):
    if location == "paragraph":
        return CoverLetter, {"paragraphs": [claim]}
    payload = {"sections": [{"kind": "projects", "items": [claim]}]}
    if location == "summary":
        payload["summary"] = claim
        payload["sections"][0]["items"] = [
            {"text": "Analyzed logs", "source_fact_ids": [1]},
        ]
    return TailoredCV, payload


@pytest.mark.parametrize("location", ["summary", "item", "paragraph"])
@pytest.mark.parametrize("text", [" \t\r\n", "\u00a0\u2003"], ids=["ascii", "unicode"])
def test_whitespace_only_candidate_claim_is_rejected(location, text):
    schema, payload = document_claim(location, {"text": text, "source_fact_ids": [1]})
    with pytest.raises(ValidationError):
        schema.model_validate(payload)


@pytest.mark.parametrize("location", ["summary", "item", "paragraph"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), None, {}, []],
                         ids=["nan", "inf", "negative-inf", "null", "object", "array"])
@pytest.mark.parametrize("field", ["text", "source_fact_ids", "job_quotes"])
def test_nontext_and_nonfinite_claim_inputs_are_schema_errors(location, value, field):
    claim = {"text": "Analyzed logs", "source_fact_ids": [1]}
    claim[field] = value if field == "text" else [value]
    schema, payload = document_claim(location, claim)
    with pytest.raises(ValidationError) as error:
        schema.model_validate(payload)
    assert any(row["loc"][-1 if field == "text" else -2] == field
               for row in error.value.errors())


@pytest.mark.parametrize("location", ["summary", "item", "paragraph"])
@pytest.mark.parametrize("metric", ["37.5%", "2028"], ids=["decimal-percent", "year"])
def test_candidate_numbers_cannot_be_borrowed_from_valid_job_quote(
    session, setup_doc, location, metric,
):
    job, _, _, _, _, bullet = setup_doc
    quote = f"Analyze {metric} of traffic" if "%" in metric else f"Graduate in {metric}"
    job.description = quote
    schema, payload = document_claim(location, {
        "text": quote, "source_fact_ids": [bullet.id], "job_quotes": [quote],
    })
    check = factcheck.deterministic_check(session, job, schema.model_validate(payload))
    key = {"summary": "summary", "item": "projects:0", "paragraph": "paragraph:0"}[location]
    assert check["passed"] is False
    assert {"claim_id": key, "reason": "Claim introduces a number/date absent from its cited facts"} in check["issues"]
    row = next(row for row in check["evidence"] if row["claim_id"] == key)
    assert row["job_quotes"] == [quote]
    assert not any("exact excerpt" in issue["reason"] for issue in check["issues"])


def test_project_title_does_not_supply_unconfirmed_nonnumeric_bullet(session, setup_doc):
    job, _, _, _, _, bullet = setup_doc
    project = session.get(ProfileFact, json.loads(bullet.data_json)["project_id"])
    unsupported = "Led the incident response team"
    project.data_json = json.dumps({"title": "SOC Lab", "bullets": [unsupported]})
    unconfirmed = ProfileFact(kind="project_bullet", text=unsupported,
                              data_json=json.dumps({"project_id": project.id}))
    session.add_all([project, unconfirmed])
    session.commit()
    payload = TailoredCV.model_validate({"sections": [{"kind": "projects", "items": [
        {"text": unsupported, "source_fact_ids": [project.id, unconfirmed.id]},
    ]}]})
    check = factcheck.deterministic_check(session, job, payload)
    assert check["passed"] is False
    assert check["issues"] == [{"claim_id": "projects:0", "reason": "Unknown or unconfirmed source fact ID"}]
    assert check["evidence"][0]["facts"] == [
        {"id": project.id, "kind": "project", "text": project.text, "data": {"title": "SOC Lab"}},
    ]
    positive = FactcheckResult.model_validate({"decisions": [
        {"claim_id": "projects:0", "supported": True, "reason": "Title matches"},
    ]})
    assert factcheck.validate_judgment(positive, check["evidence"]) == []
    assert check["issues"]  # Positive semantics cannot clear deterministic rejection.

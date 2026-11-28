"""Validate document payload limits without generation or external providers."""

import pytest
from pydantic import ValidationError

from internship_agent.document_schemas import CoverLetter, TailoredCV


def claim(text="Python"):
    return {"text": text, "source_fact_ids": [1]}


def test_duplicate_cv_sections_are_rejected():
    sections = [
        {"kind": "skills", "items": [claim()]},
        {"kind": "projects", "items": [claim("Built a log analyzer")]},
    ]
    assert len(TailoredCV.model_validate({"sections": sections}).sections) == 2
    sections.append({"kind": "skills", "items": [claim("Linux")]})
    with pytest.raises(ValidationError, match="Each section may appear only once"):
        TailoredCV.model_validate({"sections": sections})


@pytest.mark.parametrize("paragraph_count", [1, 5])
def test_cover_letter_word_limit_counts_the_entire_body(paragraph_count):
    paragraphs = [claim(" ".join(["word"] * (285 // paragraph_count)))
                  for _ in range(paragraph_count)]
    # Whitespace must not count as words, including between paragraphs.
    paragraphs[0]["text"] = "\t" + paragraphs[0]["text"] + "\n"
    assert len(CoverLetter.model_validate({"paragraphs": paragraphs}).paragraphs) == paragraph_count
    paragraphs[-1]["text"] += " extra"
    with pytest.raises(ValidationError, match="at most 285 words"):
        CoverLetter.model_validate({"paragraphs": paragraphs})


@pytest.mark.parametrize("schema,path", [
    (TailoredCV, ()),
    (TailoredCV, ("summary",)),
    (TailoredCV, ("sections", 0)),
    (TailoredCV, ("sections", 0, "items", 0)),
    (CoverLetter, ()),
    (CoverLetter, ("paragraphs", 0)),
], ids=["cv", "summary", "section", "item", "letter", "paragraph"])
def test_unknown_keys_are_rejected_at_each_document_level(schema, path):
    payload = ({"summary": claim(), "sections": [{"kind": "skills", "items": [claim()]}]}
               if schema is TailoredCV else {"paragraphs": [claim()]})
    schema.model_validate(payload)
    target = payload
    for key in path:
        target = target[key]
    target["unexpected"] = "Unverified candidate assertion"
    with pytest.raises(ValidationError) as error:
        schema.model_validate(payload)
    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [
        ((*path, "unexpected"), "extra_forbidden"),
    ]


@pytest.mark.parametrize("location", ["summary", "item", "paragraph"])
def test_empty_citations_are_rejected_in_every_claim_location(location):
    uncited = {"text": "Python", "source_fact_ids": []}
    if location == "paragraph":
        schema, payload = CoverLetter, {"paragraphs": [uncited]}
        path = ("paragraphs", 0, "source_fact_ids")
    else:
        schema = TailoredCV
        payload = {"sections": [{"kind": "skills", "items": [claim()]}]}
        if location == "summary":
            payload["summary"] = uncited
            path = ("summary", "source_fact_ids")
        else:
            payload["sections"][0]["items"] = [uncited]
            path = ("sections", 0, "items", 0, "source_fact_ids")
    with pytest.raises(ValidationError) as error:
        schema.model_validate(payload)
    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [(path, "too_short")]


def test_invalid_cv_section_kind_is_rejected():
    with pytest.raises(ValidationError) as error:
        TailoredCV.model_validate({"sections": [{"kind": "hobbies", "items": [claim()]}]})
    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [
        (("sections", 0, "kind"), "literal_error"),
    ]

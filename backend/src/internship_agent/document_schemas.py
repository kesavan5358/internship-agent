"""Every generated candidate claim must cite confirmed source facts."""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2500)
    source_fact_ids: list[int] = Field(min_length=1, max_length=30)
    job_quotes: list[str] = Field(default_factory=list, max_length=5)
    title: str | None = Field(default=None, max_length=200)

    @field_validator("text")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Claim text must not be blank")
        return value.strip()

    @field_validator("title")
    @classmethod
    def clean_title(cls, value):
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


SectionKind = Literal[
    "education", "skills", "projects", "certifications",
    "experience", "achievements", "languages",
]


class CVSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: SectionKind
    items: list[Claim] = Field(min_length=1, max_length=80)


class TailoredCV(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: Claim | None = None
    sections: list[CVSection] = Field(min_length=1, max_length=7)
    # Missing mandatory candidate data blocks export; notes are advisory only.
    missing_information: list[str] = Field(default_factory=list, max_length=20)
    notes: list[str] = Field(default_factory=list, max_length=20)
    matched_keywords: list[str] = Field(default_factory=list, max_length=25)
    missing_keywords: list[str] = Field(default_factory=list, max_length=25)

    @model_validator(mode="after")
    def unique_sections(self):
        if len({s.kind for s in self.sections}) != len(self.sections):
            raise ValueError("Each section may appear only once")
        return self


def _norm_ws(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip()).lower()


def validate_cv_titles(cv: TailoredCV, fact_texts_by_id: dict[int, str]) -> TailoredCV:
    """Keep a claim title only if it appears in the joined text of its cited facts."""
    updated_sections = []
    for section in cv.sections:
        updated_items = []
        for item in section.items:
            if item.title is not None:
                joined = _norm_ws(" ".join(fact_texts_by_id.get(fid, "") for fid in item.source_fact_ids))
                if _norm_ws(item.title) not in joined:
                    item = item.model_copy(update={"title": None})
            updated_items.append(item)
        updated_sections.append(section.model_copy(update={"items": updated_items}))
    return cv.model_copy(update={"sections": updated_sections})


class CoverLetter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    salutation: Literal["Dear Hiring Team,"] = "Dear Hiring Team,"
    paragraphs: list[Claim] = Field(min_length=1, max_length=5)
    closing: Literal["Kind regards,"] = "Kind regards,"
    # Missing mandatory candidate data blocks export; notes are advisory only.
    missing_information: list[str] = Field(default_factory=list, max_length=20)
    notes: list[str] = Field(default_factory=list, max_length=20)
    matched_keywords: list[str] = Field(default_factory=list, max_length=25)
    missing_keywords: list[str] = Field(default_factory=list, max_length=25)

    @model_validator(mode="after")
    def concise(self):
        if len(" ".join(p.text for p in self.paragraphs).split()) > 285:
            raise ValueError("Cover letter body must be at most 285 words (300 including greeting and signature)")
        return self


class JudgeDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim_id: str
    supported: bool
    reason: str = Field(min_length=1, max_length=1000)


class FactcheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: list[JudgeDecision]

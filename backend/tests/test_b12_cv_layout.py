"""Tests for Batch 12 P4: CV layout, date stripping, Claim.title, and contact edit precedence."""

import json
import re
from zipfile import ZipFile
import xml.etree.ElementTree as ET

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches
from pydantic import ValidationError
import pytest

from internship_agent.document_schemas import Claim, TailoredCV, validate_cv_titles
from internship_agent.models import ProfileFact, utcnow
from internship_agent.preparation import get_confirmed_contact
from internship_agent.profile import FactEdit, edit_fact
from internship_agent.rendering import render_docx

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}

SYNTHETIC_CONTACT = {
    "name": "Alex Example",
    "email": "alex@example.com",
    "phone": "+971 50 000 0000",
    "location": "Example City",
    "linkedin": "https://linkedin.com/in/alex-example",
}


def _xml_text(docx_path):
    with ZipFile(docx_path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    return "\n".join(node.text or "" for node in root.findall(".//w:t", NS))


def test_cv_styles_margins_header_and_heading_borders(tmp_path):
    payload = {
        "summary": {"text": "Focused security student."},
        "sections": [
            {"kind": "skills", "items": [{"text": "Python"}, {"text": "Linux"}]},
        ],
    }
    path = render_docx("cv", payload, SYNTHETIC_CONTACT, tmp_path / "cv.docx")
    doc = Document(path)

    sec = doc.sections[0]
    assert sec.top_margin == Inches(0.6)
    assert sec.bottom_margin == Inches(0.6)
    assert sec.left_margin == Inches(0.6)
    assert sec.right_margin == Inches(0.6)

    for style_name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet"):
        style = doc.styles[style_name]
        assert style.font.name == "Noto Sans"
        assert style.font.size.pt == 10
        assert str(style.font.color.rgb) == "000000"

    name_p = doc.paragraphs[0]
    assert name_p.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert name_p.runs[0].bold is True
    assert name_p.runs[0].font.size.pt == 22

    contact_p = doc.paragraphs[1]
    assert contact_p.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert contact_p.runs[0].font.size.pt == 9
    assert str(contact_p.runs[0].font.color.rgb) == "555555"

    with ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
        rels = ET.fromstring(archive.read("word/_rels/document.xml.rels"))

    hyperlinks = root.findall(".//w:hyperlink", NS)
    assert len(hyperlinks) == 1
    link_text = "".join(t.text or "" for t in hyperlinks[0].findall(".//w:t", NS))
    assert link_text == "LinkedIn"
    rel_id = hyperlinks[0].get(f"{R_NS}id")
    targets = {rel.get("Id"): rel.get("Target") for rel in rels}
    assert targets[rel_id] == SYNTHETIC_CONTACT["linkedin"]
    link_color = hyperlinks[0].find(".//w:color", NS)
    assert link_color is not None and link_color.get(f"{W_NS}val") == "2B6CB0"

    heading_p = next(p for p in doc.paragraphs if p.text == "Professional Summary")
    assert heading_p.paragraph_format.space_before.pt == 10
    assert heading_p.paragraph_format.space_after.pt == 4
    assert heading_p.runs[0].bold is False
    assert heading_p.runs[0].font.size.pt == 13
    assert str(heading_p.runs[0].font.color.rgb) == "222222"
    bottom = heading_p._p.find("./w:pPr/w:pBdr/w:bottom", NS)
    assert bottom is not None
    assert bottom.get(f"{W_NS}val") == "single"
    assert bottom.get(f"{W_NS}sz") == "8"


def test_cv_fixed_section_order_and_languages_skills_comma_separated(tmp_path):
    shuffled_payload = {
        "summary": {"text": "Summary body."},
        "sections": [
            {"kind": "languages", "items": [{"text": "English (Fluent)"}, {"text": "Tamil (Native)"}]},
            {"kind": "achievements", "items": [{"text": "CTF Finalist"}]},
            {"kind": "projects", "items": [{"title": "Log Scanner", "text": "Design: Built parser.\nTesting: Verified output."}]},
            {"kind": "skills", "items": [{"text": "Python"}, {"text": "SQL"}]},
            {"kind": "certifications", "items": [{"title": "Cloud Foundations", "text": "Cloud Foundations (in progress)"}]},
            {"kind": "experience", "items": [{"title": "Lab Assistant", "text": "Support: Maintained testbed."}]},
            {"kind": "education", "items": [{"title": "Example University", "text": "BSc Computer Science (Current)"}]},
        ],
    }
    path = render_docx("cv", shuffled_payload, SYNTHETIC_CONTACT, tmp_path / "shuffled.docx")
    doc = Document(path)
    texts = [p.text for p in doc.paragraphs]

    expected_headings = [
        "Professional Summary",
        "Education",
        "Experience",
        "Certifications",
        "Skills",
        "Projects",
        "Achievements",
        "Languages",
    ]
    indices = [texts.index(h) for h in expected_headings]
    assert indices == sorted(indices)

    skills_idx = texts.index("Skills")
    assert texts[skills_idx + 1] == "Python, SQL"
    lang_idx = texts.index("Languages")
    assert texts[lang_idx + 1] == "English (Fluent), Tamil (Native)"


def test_cv_titles_education_italic_and_project_label_bullets(tmp_path):
    payload = {
        "summary": None,
        "sections": [
            {
                "kind": "education",
                "items": [{"title": "Example University (2024 - 2027)", "text": "BSc Security, in progress"}],
            },
            {
                "kind": "projects",
                "items": [
                    {
                        "title": "Packet Inspector (12/2/2026 - 21/2/2026)",
                        "text": "Architecture: Built a modular decoder.\nValidation: Tested against 500 synthetic captures.",
                    },
                    {"text": "Untitled project bullet"},
                ],
            },
        ],
    }
    path = render_docx("cv", payload, SYNTHETIC_CONTACT, tmp_path / "titles.docx")
    doc = Document(path)

    edu_idx, edu_title = next(
        (i, p) for i, p in enumerate(doc.paragraphs) if p.text == "Example University"
    )
    assert edu_title.runs[0].bold is True
    assert "\t" not in edu_title.text
    edu_body = doc.paragraphs[edu_idx + 1]
    assert edu_body.text == "BSc Security, in progress"
    assert edu_body.runs[0].italic is True

    proj_title = next(p for p in doc.paragraphs if p.text == "Packet Inspector")
    assert proj_title.runs[0].bold is True
    assert "\t" not in proj_title.text

    arch_p = next(p for p in doc.paragraphs if p.text.startswith("Architecture:"))
    assert arch_p.style.name == "List Bullet"
    assert arch_p.runs[0].text == "Architecture:"
    assert arch_p.runs[0].bold is True
    assert arch_p.runs[1].bold is not True

    untitled_p = next(p for p in doc.paragraphs if p.text == "Untitled project bullet")
    assert untitled_p.style.name == "List Bullet"


def test_cv_strips_all_date_patterns_and_keeps_status_words(tmp_path):
    payload = {
        "summary": {"text": "Graduated 2024; started in Jan 2025 and continuing."},
        "sections": [
            {
                "kind": "education",
                "items": [
                    {"title": "Example Institute, 1999 - 2003", "text": "BSc Computing (Current)"},
                    {"title": "Another College", "text": "Diploma (in progress), 2026-05-01 - 2026-05-16"},
                ],
            },
            {
                "kind": "projects",
                "items": [
                    {
                        "title": "Scanner (May 2023 to August 2024)",
                        "text": "Scope: Tested 12/2/2026 - 21/2/2026 and 3/4/2025.\nResult: Built 2026-01-15 report.",
                    }
                ],
            },
        ],
    }
    path = render_docx("cv", payload, SYNTHETIC_CONTACT, tmp_path / "nodates.docx")
    full_text = _xml_text(path)
    assert re.search(r"\b(?:19|20)\d{2}\b", full_text) is None
    assert "12/2/2026" not in full_text
    assert "2026-05-01" not in full_text
    assert "May 2023" not in full_text
    assert "Jan 2025" not in full_text
    assert "in progress" in full_text
    assert "Current" in full_text


def test_cover_letter_unchanged(tmp_path):
    payload = {
        "salutation": "Dear Hiring Team,",
        "paragraphs": [{"text": "Graduated in 2025 and built tools."}],
        "closing": "Kind regards,",
    }
    path = render_docx("cover_letter", payload, SYNTHETIC_CONTACT, tmp_path / "cl.docx", company="Co", role="Intern")
    doc = Document(path)
    assert doc.styles["Normal"].font.name == "Arial"
    assert doc.styles["Normal"].font.size.pt == 11
    assert any("2025" in p.text for p in doc.paragraphs)


def test_claim_title_schema_and_citation_validator():
    legacy = TailoredCV.model_validate({
        "sections": [{"kind": "skills", "items": [{"text": "Python", "source_fact_ids": [1]}]}],
    })
    assert legacy.sections[0].items[0].title is None

    with pytest.raises(ValidationError):
        Claim(text="Built tool", source_fact_ids=[1], title="x" * 201)

    cv = TailoredCV.model_validate({
        "sections": [
            {
                "kind": "projects",
                "items": [
                    {"title": "Packet  Inspector", "text": "Built decoder", "source_fact_ids": [10]},
                    {"title": "Invented Title", "text": "Built scanner", "source_fact_ids": [11]},
                ],
            },
            {
                "kind": "languages",
                "items": [{"text": "English (Fluent)", "source_fact_ids": [12]}],
            },
        ],
    })
    facts = {
        10: "packet inspector tool using python",
        11: "network scanner script",
        12: "English (Fluent)",
    }
    validated = validate_cv_titles(cv, facts)
    assert validated.sections[0].items[0].title == "Packet  Inspector"
    assert validated.sections[0].items[1].title is None


def test_e1_edit_fact_updates_data_json_and_text_wins_over_stale_data_json(session, tmp_path):
    fact = ProfileFact(
        kind="contact",
        text="email: old@example.com",
        data_json=json.dumps({"field": "email", "value": "old@example.com"}),
        confirmed_at=utcnow(),
    )
    session.add(fact)
    session.commit()
    session.refresh(fact)

    edit_fact(fact.id, FactEdit(text="email: new@example.com"), session)
    session.refresh(fact)
    assert json.loads(fact.data_json) == {"field": "email", "value": "new@example.com"}

    contact = get_confirmed_contact(session)
    assert contact["email"] == "new@example.com"

    # Render CV with the contact from get_confirmed_contact
    cv_path = render_docx(
        "cv",
        {"summary": None, "sections": [{"kind": "skills", "items": [{"text": "Python"}]}]},
        contact,
        tmp_path / "e1.docx",
    )
    assert "new@example.com" in _xml_text(cv_path)
    assert "old@example.com" not in _xml_text(cv_path)

    # Stale data_json disagreeing with text: text must win in get_confirmed_contact
    stale_fact = ProfileFact(
        kind="contact",
        text="phone: +971 50 999 8888",
        data_json=json.dumps({"field": "phone", "value": "+971 50 111 0000"}),
        confirmed_at=utcnow(),
    )
    session.add(stale_fact)
    session.commit()

    contact2 = get_confirmed_contact(session)
    assert contact2["phone"] == "+971 50 999 8888"


def test_r1_documents_generation_validates_cv_titles(session, make_job, tmp_path, monkeypatch):
    from internship_agent import ai, documents
    from internship_agent.tracker import Status, create_application, transition

    contact = ProfileFact(
        kind="contact",
        text="name: Alex Example",
        data_json=json.dumps({"field": "name", "value": "Alex Example"}),
        confirmed_at=utcnow(),
    )
    fact1 = ProfileFact(
        kind="project_bullet",
        text="Built Packet Inspector tool for network analysis",
        confirmed_at=utcnow(),
    )
    fact2 = ProfileFact(
        kind="project_bullet",
        text="Developed log parser script",
        confirmed_at=utcnow(),
    )
    session.add_all([contact, fact1, fact2])
    session.commit()
    session.refresh(fact1)
    session.refresh(fact2)

    job = make_job(description="Security internship with network analysis and log parsing.")
    app = create_application(session, job)
    transition(session, app, Status.EVALUATED, "system")

    def fake_pdf(source, target, **kwargs):
        target.write_bytes(b"%PDF-1.4\nsynthetic PDF")
        return target

    monkeypatch.setattr(documents.rendering, "convert_pdf", fake_pdf)

    payload = {
        "sections": [
            {
                "kind": "projects",
                "items": [
                    {
                        "title": "Packet Inspector",
                        "text": "Built Packet Inspector tool for network analysis",
                        "source_fact_ids": [fact1.id],
                    },
                    {
                        "title": "Invented Project Title",
                        "text": "Developed log parser script",
                        "source_fact_ids": [fact2.id],
                    },
                ],
            }
        ]
    }
    judge = {
        "decisions": [
            {"claim_id": "projects:0", "supported": True, "reason": "Supported"},
            {"claim_id": "projects:1", "supported": True, "reason": "Supported"},
        ]
    }

    doc = documents.generate_document(
        session,
        job,
        "cv",
        tmp_path / "docs",
        providers={"fake": ai.FakeProvider([payload, judge])},
    )
    assert doc.status == "ready"
    saved_payload = json.loads(doc.factcheck_json)["payload"]
    items = saved_payload["sections"][0]["items"]
    assert items[0]["title"] == "Packet Inspector"
    assert items[1]["title"] is None


def test_r2_edited_contact_text_first_in_documents_operations_and_pii(session, make_job, tmp_path, monkeypatch):
    from datetime import timedelta
    from internship_agent import ai, documents, operations, profile, security
    from internship_agent.tracker import Status, create_application, transition

    email_fact = ProfileFact(
        kind="contact",
        text="email: new-r2@example.com",
        data_json=json.dumps({"field": "email", "value": "old-r2@example.com"}),
        confirmed_at=utcnow(),
    )
    name_fact = ProfileFact(
        kind="contact",
        text="name: New R2 Name",
        data_json=json.dumps({"field": "name", "value": "Old R2 Name"}),
        confirmed_at=utcnow(),
    )
    skill = ProfileFact(kind="skill", text="Python", confirmed_at=utcnow())
    session.add_all([email_fact, name_fact, skill])
    session.commit()
    session.refresh(skill)

    job = make_job(description="Python engineering internship.")
    app = create_application(session, job)
    transition(session, app, Status.EVALUATED, "system")

    def fake_pdf(source, target, **kwargs):
        target.write_bytes(b"%PDF-1.4\nsynthetic PDF")
        return target

    monkeypatch.setattr(documents.rendering, "convert_pdf", fake_pdf)

    payload = {
        "sections": [
            {"kind": "skills", "items": [{"text": "Python", "source_fact_ids": [skill.id]}]},
        ]
    }
    judge = {
        "decisions": [
            {"claim_id": "skills:0", "supported": True, "reason": "Confirmed skill"},
        ]
    }

    root = tmp_path / "docs"
    doc = documents.generate_document(
        session,
        job,
        "cv",
        root,
        providers={"fake": ai.FakeProvider([payload, judge])},
    )
    assert doc.status == "ready"
    docx_text = _xml_text(documents.download_path(session, doc, root, "docx"))
    assert "new-r2@example.com" in docx_text
    assert "old-r2@example.com" not in docx_text
    assert "New R2 Name" in docx_text
    assert "Old R2 Name" not in docx_text

    # operations.followups also uses text-first name
    job2 = make_job(description="Another Python role.")
    app2 = create_application(session, job2)
    transition(session, app2, Status.EVALUATED, "system")
    transition(session, app2, Status.CV_PREPARED, "system")
    transition(session, app2, Status.READY_FOR_REVIEW, "system")
    transition(session, app2, Status.APPROVED, "user")
    transition(session, app2, Status.SUBMITTED, "user")
    app2.applied_at = utcnow() - timedelta(days=8)
    session.add(app2)
    session.commit()

    followups = operations.followups(session, include_upcoming=True)
    assert any("New R2 Name" in row["draft"] and "Old R2 Name" not in row["draft"] for row in followups)

    # profile.load_known_pii also uses text-first
    profile.load_known_pii(session)
    assert "new-r2@example.com" in security.KNOWN_PII
    assert "old-r2@example.com" not in security.KNOWN_PII


def test_r3_strip_dates_removes_dangling_prepositions():
    from internship_agent.rendering import _strip_dates

    assert _strip_dates("Built tooling in 2025.") == "Built tooling."
    assert _strip_dates("Led a team since Mar 2024, shipping X") == "Led a team, shipping X"
    assert _strip_dates("500 synthetic event streams in 2023.") == "500 synthetic event streams."
    assert _strip_dates("Built tooling, in 2025.") == "Built tooling."
    assert _strip_dates("Work in progress since Jan 2024") == "Work in progress"


def test_r2_strip_dates_collapses_bracket_and_edge_separators():
    from internship_agent.rendering import _strip_dates

    assert _strip_dates("Validator (Jan 2024 - Current)") == "Validator (Current)"
    assert _strip_dates("Validator (2023 – 2024)") == "Validator"
    assert _strip_dates("(Mar 2024 to present)") == "(present)"
    assert _strip_dates("BSc, in progress") == "BSc, in progress"
    assert _strip_dates("500 synthetic event streams") == "500 synthetic event streams"

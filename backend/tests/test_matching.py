import json

import pytest
from pydantic import ValidationError
from sqlmodel import select

from internship_agent import ai
from internship_agent.db import utcnow
from internship_agent.matching import (
    Settings, Explanation, apply_explanation, canonical_skill, check_eligibility, evaluate_job,
)
from internship_agent.models import AICall, AITask, Application, ApplicationEvent, Match, ProfileFact
from internship_agent.tracker import Status, transition


def fact(session, kind, text, confirmed=True, data=None):
    obj = ProfileFact(kind=kind, text=text, data_json=json.dumps(data or {}),
                      confirmed_at=utcnow() if confirmed else None)
    session.add(obj)
    session.commit()
    return obj


def job_with(make_job, **kwargs):
    return make_job(description="Paid internship. Visa sponsorship available.\nRequired: Python and Burp Suite\nPreferred: Wireshark", **kwargs)


def test_normalized_score_confirmed_skills_projects_and_no_ai(session, make_job):
    fact(session, "skill", "python")
    fact(session, "skill", "burp")
    fact(session, "skill", "Wireshark", confirmed=False)
    project = fact(session, "project", "Python scanner")
    fact(session, "project", "Burp scanner", confirmed=False)
    job = job_with(make_job)
    result = evaluate_job(session, job, settings=Settings(match_weights={
        "required": 4, "role": 2, "location": 1.5, "eligibility": 1.5, "preferred": 1,
    }))
    assert result.det_score == result.score == 90
    assert result.ai_adjust == 0
    assert json.loads(result.matched_json) == ["burp suite", "python"]
    assert json.loads(result.missing_json) == ["wireshark"]
    assert json.loads(result.projects_json) == [project.id]
    assert result.eligibility == "eligible"
    assert session.get(Match, job.id) == result
    assert not session.exec(select(AICall)).all()
    assert not session.exec(select(AITask)).all()
    assert canonical_skill("Burp") == "burp suite"


def test_skill_boundaries_c_cpp_and_unknown_skills(session, make_job):
    fact(session, "skill", "C")
    fact(session, "skill", "Rust")
    job = make_job(description="Required: C++ and Rust", skills_json='["C++", "Rust"]')
    result = evaluate_job(session, job)
    assert json.loads(result.matched_json) == ["rust"]
    assert json.loads(result.missing_json) == ["c++"]
    cpp = fact(session, "skill", "C++")
    job.description = "Required: C and C++"
    job.skills_json = "[]"
    result = evaluate_job(session, job)
    assert json.loads(result.matched_json) == ["c", "c++"]
    assert cpp.confirmed_at


@pytest.mark.parametrize("title", [
    "Cloud Security Intern", "IT Risk Graduate", "GRC Trainee", "SOC Analyst Intern",
    "Junior Information Security Analyst",
])
def test_target_roles(make_job, title):
    excluded, _ = check_eligibility(make_job(title=title))
    assert not excluded


@pytest.mark.parametrize("overrides, reason", [
    ({"title": "Senior Cybersecurity Engineer"}, "entry level"),
    ({"title": "Marketing Intern"}, "cybersecurity"),
    ({"location": "London"}, "outside UAE"),
    ({"description": "Unpaid internship"}, "Unpaid"),
    ({"description": "Minimum 2 years of experience required"}, "one year"),
    ({"description": "3 years required; 5 years preferred"}, "one year"),
    ({"title": "Cybersecurity Intern - UAE National"}, "Nationality"),
    ({"description": "Emiratisation internship"}, "Nationality"),
    ({"description": "الجنسية الإماراتية"}, "Nationality"),
    ({"description": "للمواطنين فقط"}, "Nationality"),
    ({"description": "مواطن إماراتي"}, "Nationality"),
    ({"eligibility": "GCC nationals only"}, "Nationality"),
])
def test_exclusions_persist(session, make_job, overrides, reason):
    job = make_job(**overrides)
    match = evaluate_job(session, job)
    assert match.eligibility == "excluded"
    assert reason in job.filtered_reason
    assert reason in match.reasoning
    assert reason in json.loads(match.breakdown_json)["exclusions"][0]


@pytest.mark.parametrize("description", [
    "3 years experience preferred", "No 3 years experience required",
    "4-year degree required", "Experience is not required", "Fluent English and Arabic required",
    "All nationalities welcome; Arabic preferred", "1 year experience required",
])
def test_do_not_exclude_preferences_negation_degree_languages(make_job, description):
    excluded, _ = check_eligibility(make_job(description=description))
    assert not excluded


def test_pay_visa_review_manual_unpaid_and_explicit_learning(session, make_job):
    job = make_job(description="Required: Python\nMentorship and structured training provided.")
    result = evaluate_job(session, job)
    assert result.eligibility == "review"
    breakdown = json.loads(result.breakdown_json)
    assert any("Pay unstated" in r for r in breakdown["review_reasons"])
    assert any("Visa" in r for r in breakdown["review_reasons"])
    assert breakdown["learning_opportunities"] == {
        "missing_skills": ["python"],
        "explicit_support": ["Mentorship and structured training provided"],
    }
    assert "Python" not in result.matched_json
    job.description = "Unpaid internship"
    assert evaluate_job(session, job).eligibility == "excluded"
    assert evaluate_job(session, job, settings={"paid_only": False}).eligibility == "review"
    assert Settings().paid_only is True
    assert job.filtered_reason is None
    assert json.loads(result.breakdown_json)["learning_opportunities"]["explicit_support"] == []


@pytest.mark.parametrize("location, description, expected", [
    ("Remote - Dubai, UAE", "", "review"),
    ("Remote - Dubai, UAE", "Remote applicants based in UAE eligible. Paid. Visa sponsorship available.", "eligible"),
    ("Remote worldwide - Dubai, UAE", "Paid. Visa sponsorship available.", "excluded"),
    ("US only", "", "excluded"),
])
def test_remote_eligibility(session, make_job, location, description, expected):
    result = evaluate_job(session, make_job(remote=True, location=location, description=description))
    assert result.eligibility == expected


def test_transition_only_discovered_idempotent(session, make_job):
    job = job_with(make_job)
    evaluate_job(session, job)
    app = session.exec(select(Application).where(Application.job_id == job.id)).one()
    assert app.status == "Evaluated"
    evaluate_job(session, job)
    assert len(session.exec(select(ApplicationEvent)).all()) == 1
    transition(session, app, Status.CV_PREPARED, "system")
    evaluate_job(session, job)
    assert app.status == "CV Prepared"
    assert len(session.exec(select(ApplicationEvent)).all()) == 2


def test_optional_ai_bounded_and_confirmed_ids(session, make_job):
    fact(session, "skill", "Python")
    project = fact(session, "project", "Python tool")
    result = evaluate_job(session, job_with(make_job), explain=True, providers={"fake": ai.FakeProvider([
        {"adjustment": 10, "reasoning": "Relevant confirmed project", "project_ids": [project.id]},
    ])})
    assert result.ai_adjust == 10
    assert result.score == min(100, result.det_score + 10)
    assert json.loads(result.projects_json) == [project.id]
    unconfirmed = fact(session, "project", "Unconfirmed", confirmed=False)
    with pytest.raises(ValueError, match="unconfirmed"):
        apply_explanation(session, Explanation(adjustment=0, reasoning="x", project_ids=[unconfirmed.id]),
                          {"job_id": result.job_id, "det_score": result.det_score})
    for value in (11, -11, float("nan")):
        with pytest.raises(ValidationError):
            Explanation(adjustment=value, reasoning="x")


def test_ai_queue_and_score_gate(session, make_job):
    fact(session, "skill", "Python")
    result = evaluate_job(session, job_with(make_job), explain=True, providers={})
    queued = session.exec(select(AITask)).one()
    assert queued.task == "explain_match"
    assert result.ai_adjust == 0
    ai.submit_task(session, queued.id, {"adjustment": -5, "reasoning": "Skill gap", "project_ids": []})
    assert result.ai_adjust == -5
    evaluate_job(session, make_job(description="Unpaid"), explain=True, providers={})
    evaluate_job(session, make_job(), settings={"ai_min_score": 100}, explain=True, providers={})
    assert len(session.exec(select(AITask)).all()) == 1


@pytest.mark.parametrize("weights", [dict(required=1), {k: 0 for k in Settings().match_weights},
    {**Settings().match_weights, "role": -1}, {**Settings().match_weights, "role": float("inf")}])
def test_invalid_weights(weights):
    with pytest.raises(ValidationError):
        Settings(match_weights=weights)


def test_real_style_skills_and_confirmed_project_children(session, make_job):
    for skill in ("Python (intermediate)", "C++ (intermediate)", "English (Fluent)",
                  "Cryptographic Hashing (SHA-256, MD5)", "OWASP Top 10"):
        fact(session, "skill", skill)
    project = fact(session, "project", "Security capstone")
    fact(session, "project_bullet", "Built a Python scanner", data={"project_id": project.id})
    other = fact(session, "project", "Other work")
    fact(session, "project_bullet", "Used OWASP Top 10", confirmed=False, data={"project_id": other.id})
    job = make_job(description="Required: Python, C++, C, English, SHA-256, MD5, OWASP Top 10")
    result = evaluate_job(session, job)
    assert set(json.loads(result.matched_json)) == {"python", "c++", "english", "sha-256", "md5", "owasp top 10"}
    assert json.loads(result.missing_json) == ["c"]
    assert json.loads(result.projects_json) == [project.id]


def test_queued_invalid_project_is_validation_error(session, make_job):
    fact(session, "skill", "Python")
    evaluate_job(session, job_with(make_job), explain=True, providers={})
    task = session.exec(select(AITask)).one()
    with pytest.raises(ValidationError, match="unknown project IDs"):
        ai.submit_task(session, task.id, {"adjustment": 0, "reasoning": "x", "project_ids": [99999]})
    session.rollback()
    assert session.get(AITask, task.id).status == "pending"


def test_remote_foreign_only_overrides_company_uae_mention(make_job):
    excluded, _ = check_eligibility(make_job(remote=True, location="Remote",
        description="Company office Dubai UAE. US residents only."))
    assert "Remote role restricted outside UAE" in excluded


def test_required_years_not_hidden_by_preferred_sibling(make_job):
    excluded, _ = check_eligibility(make_job(description="3 years experience required, 5 years preferred"))
    assert "Requires more than one year of experience" in excluded


@pytest.mark.parametrize("description, expected", [
    ("Paid leave and paid time off", "review"),
    ("Paid internship with unpaid overtime", "review"),
    ("Salary: 0", "excluded"),
    ("Salary: AED 0", "excluded"),
    ("Salary: AED 2000", "review"),
])
def test_pay_context(session, make_job, description, expected):
    job = make_job(description=description)
    result = evaluate_job(session, job)
    assert result.eligibility == expected
    review = json.loads(result.breakdown_json)["review_reasons"]
    if description == "Paid internship with unpaid overtime":
        assert not any("Pay unstated" in r for r in review)
    if description == "Paid leave and paid time off":
        assert any("Pay unstated" in r for r in review)


def test_expired_deadline_utc(session, make_job):
    from datetime import datetime, timedelta, timezone
    for deadline in (datetime.now(timezone.utc) - timedelta(days=1), utcnow() - timedelta(days=1)):
        job = make_job(deadline=deadline)
        assert evaluate_job(session, job).eligibility == "excluded"
        assert "deadline expired" in job.filtered_reason


@pytest.mark.parametrize("text", ["UAE nationals encouraged to apply", "UAE nationals preferred",
    "UAE nationals preferred; all nationalities welcome"])
def test_nationality_preference_not_exclusive(make_job, text):
    exclusions, _ = check_eligibility(make_job(description=text))
    assert not exclusions


@pytest.mark.parametrize("title", [
    "SOC Analyst L1", "SOC Analyst Tier 1", "Security Analyst I", "Security Intern",
])
def test_entry_level_security_titles_paid_dubai(session, make_job, title):
    job = make_job(title=title, location="Dubai, UAE",
                   description="Paid role. Visa sponsorship available.")
    result = evaluate_job(session, job)
    assert result.eligibility == "eligible"
    assert job.filtered_reason is None
    assert json.loads(result.breakdown_json)["factors"]["role"] == 1


@pytest.mark.parametrize("title, description, reason", [
    ("Security Guard Intern", "Paid internship", "cybersecurity"),
    ("Senior SOC Analyst L1", "Paid role", "entry level"),
    ("SOC Analyst Tier 1", "Minimum 3 years experience required", "one year"),
    ("Security Analyst II", "Paid role", "entry level"),
])
def test_entry_title_support_retains_exclusions(session, make_job, title, description, reason):
    job = make_job(title=title, description=description)
    assert evaluate_job(session, job).eligibility == "excluded"
    assert reason in job.filtered_reason


@pytest.mark.parametrize("title, expected_present", [
    ("Security Compliance Engineer Intern", False),
    ("Junior Security Management Engineer", False),
    ("Cyber Defense Intern", False),
    ("Commercial Graduate Scheme, Junior Data Scientist", False),
    ("Tamara Internship Program", False),
    ("Binance Accelerator Program - Internal Audit (Technology)", False),
    ("IT Support Intern", False),
    ("Junior IT Analyst", False),
    ("Junior Risk Analyst", False),
    ("Junior Data Scientist", False),
    ("Data Analyst Intern", False),
    ("Data Engineering Intern", False),
    ("Analytics Intern", False),
    ("Animator Intern", True),
    ("Instore Operations Intern", True),
    ("Junior Market Analyst", True),
    ("Make It Happen Intern", True),
    ("Product Counsel - Tokenized Securities Intern", True),
    ("Sales Associate", True),
    ("Data Entry Intern", True),
])
def test_role_eligibility_expanded_rules(make_job, title, expected_present):
    job = make_job(title=title, location="Dubai, UAE", description="")
    excluded, _ = check_eligibility(job)
    role_reason = "Role is not cybersecurity or tech-adjacent"
    assert (role_reason in excluded) is expected_present


@pytest.mark.parametrize("location, remote, expect_dubai_reason", [
    ("Dubai, UAE", False, False),
    ("Riyadh Saudi Arabia, Dubai United Arab Emirates", False, False),
    ("Abu Dhabi, UAE", False, True),
    ("Hong Kong; United Arab Emirates", False, True),
    ("Remote", True, True),
])
def test_location_dubai_requirement(make_job, location, remote, expect_dubai_reason):
    job = make_job(title="Cybersecurity Intern", location=location, remote=remote)
    excluded, _ = check_eligibility(job)
    dubai_reason = "Location is not Dubai"
    assert (dubai_reason in excluded) is expect_dubai_reason


def test_evaluate_role_score_cyber_higher_than_adjacent(session, make_job):
    cyber_job = job_with(make_job, title="Cybersecurity Intern", location="Dubai, UAE")
    adjacent_job = job_with(make_job, title="IT Support Intern", location="Dubai, UAE")
    cyber_match = evaluate_job(session, cyber_job)
    adjacent_match = evaluate_job(session, adjacent_job)
    cyber_role = json.loads(cyber_match.breakdown_json)["factors"]["role"]
    adjacent_role = json.loads(adjacent_match.breakdown_json)["factors"]["role"]
    assert cyber_role == 1.0
    assert adjacent_role == 0.6
    assert cyber_role > adjacent_role



@pytest.mark.parametrize('title, detail, eligibility, role', [
    ('Internal Audit Specialist', '', 'review', .6),
    ('International Cybersecurity Consultant', '', 'review', 1),
    ('Accelerator Program - Cybersecurity', '', 'eligible', 1),
    ('Information Security Analyst', '0-1 years experience required', 'eligible', 1),
    ('Information Security Analyst', '0-2 years experience required', 'eligible', 1),
    ('Information Security Analyst', '1-2 years experience required', 'eligible', 1),
    ('Information Security Analyst', '0 to 2 years experience required', 'eligible', 1),
    ('Information Security Analyst', 'Fresh graduates welcome', 'eligible', 1),
    ('Information Security Analyst', 'No experience required', 'eligible', 1),
    ('Information Security Analyst', 'Entry level', 'eligible', 1),
    ('Information Security Analyst', '', 'review', 1),
    ('IT Support Analyst', '0-1 years experience required', 'eligible', .6),
    ('it support intern', '', 'eligible', .6),
    ('Make It Happen Intern', '', 'excluded', 0),
    ('Graduate Programme', '', 'review', .6),
    ('Graduate Programme', 'Technology department', 'eligible', .6),
    ('Graduate Programme', 'Cybersecurity department', 'eligible', 1),
    ('Mechanical Engineering Intern', '', 'excluded', 0),
    ('Physical Security Officer Intern', '', 'excluded', 0),
    ('Security Officer Intern', '', 'excluded', 0),
    ('Information Security Officer Intern', '', 'eligible', 1),
    ('Cybersecurity Intern', '3 years experience required and Python preferred', 'excluded', 1),
    ('Cybersecurity Intern', 'three years experience required', 'excluded', 1),
    ('Cybersecurity Intern', 'Minimum 2+ years required', 'excluded', 1),
    ('Cybersecurity Intern', 'Several years experience required', 'review', 1),
    ('Cybersecurity Intern', '3 years experience required preferred', 'review', 1),
    ('Senior Cybersecurity Intern', 'No experience required', 'excluded', 1),
])
def test_b6_final_eligibility_and_role(session, make_job, title, detail, eligibility, role):
    job = make_job(title=title, description='Paid role. Visa sponsorship available. ' + detail)
    result = evaluate_job(session, job)
    assert result.eligibility == eligibility
    assert json.loads(result.breakdown_json)['factors']['role'] == role
    assert result.score == result.det_score


@pytest.mark.parametrize('district', ['DIFC', 'Dubai Internet City', 'Dubai Silicon Oasis', 'DMCC',
    'JLT', 'Jumeirah Lake Towers', 'Dubai Media City', 'Dubai Marina', 'Business Bay', 'DXB',
    'Dubai Knowledge Park', 'Dubai Production City'])
def test_b6_dubai_aliases(session, make_job, district):
    result = evaluate_job(session, job_with(make_job, location=district))
    assert result.eligibility == 'eligible'
    assert json.loads(result.breakdown_json)['factors']['location'] == 1


@pytest.mark.parametrize('location, expected', [('UAE', 'review'), ('United Arab Emirates', 'review'),
    ('Abu Dhabi', 'excluded'), ('Sharjah, UAE', 'excluded'), ('London', 'excluded'),
    ('Worldwide remote', 'excluded'), ('Global remote - Dubai', 'excluded'), ('DIFCakes', 'excluded')])
def test_b6_location_boundary(session, make_job, location, expected):
    result = evaluate_job(session, job_with(make_job, location=location, remote='remote' in location))
    assert result.eligibility == expected
    if expected == 'review':
        assert 'UAE location without city; confirm it is Dubai' in result.reasoning
        assert json.loads(result.breakdown_json)['factors']['location'] == .5


@pytest.mark.parametrize('description, expected', [
    ('Paid internship. Volunteer days offered. Visa sponsorship available.', 'eligible'),
    ('Paid internship. No visa sponsorship available; own visa required', 'review'),
    ('Paid internship. Visa sponsorship is not available.', 'review'),
    ('Unpaid internship. Visa sponsorship available.', 'excluded'),
    ('Unpaid internship. Paid role. Visa sponsorship available.', 'review'),
    ('Paid role. Visa sponsorship available. UAE nationals only.', 'excluded'),
    ('Paid role. Visa sponsorship available. Required: unfamiliar-tool.', 'eligible'),
])
def test_b6_pay_visa_requirements(session, make_job, description, expected):
    result = evaluate_job(session, make_job(description=description))
    assert result.eligibility == expected


@pytest.mark.parametrize('discipline', ['civil', 'electrical', 'chemical', 'petroleum', 'structural', 'biomedical', 'mechatronics'])
def test_b6_non_it_engineering(session, make_job, discipline):
    result = evaluate_job(session, job_with(make_job, title=f'{discipline} Engineering Intern'))
    assert result.eligibility == 'excluded'
    assert json.loads(result.breakdown_json)['factors']['role'] == 0


def test_detached_profile_snapshot_reused_for_bulk_matching(session, make_job):
    skill = fact(session, 'skill', 'Python')
    snapshot = [ProfileFact.model_validate(skill)]
    job = make_job(description='Paid. Visa sponsorship available. Required: Python')
    skill.text = 'JavaScript'
    session.add(skill)
    session.commit()
    snap_result = evaluate_job(session, job, facts=snapshot)
    assert snap_result.eligibility == 'eligible' and snap_result.det_score == 90
    assert json.loads(snap_result.matched_json) == ['python']
    live_result = evaluate_job(session, job)
    assert live_result.eligibility == 'eligible' and live_result.det_score == 50
    assert json.loads(live_result.missing_json) == ['python']


@pytest.mark.parametrize('title, description, expected', [
    ('Cybersecurity Analyst', '0-1 years', 'eligible'),
    ('Cybersecurity Analyst', '0 to 2 years', 'eligible'),
    ('Cybersecurity Analyst', 'No prior experience required', 'eligible'),
    ('Cybersecurity Analyst', 'No prior professional experience required', 'eligible'),
    ('it supports intern', 'No experience required', 'excluded'),
    ('Cybersecurity Intern', 'Visa sponsorship available and no experience required', 'eligible'),
])
def test_b6_local_requirement_boundaries(session, make_job, title, description, expected):
    result = evaluate_job(session, make_job(title=title,
        description='Paid role. Visa sponsorship available. ' + description))
    assert result.eligibility == expected


def test_unknown_unstructured_requirements_remain_an_explicit_extraction_limit(session, make_job):
    job = make_job(description='Paid role. Visa sponsorship available. Required: unfamiliar-tool.')
    result = evaluate_job(session, job)
    assert result.eligibility == 'eligible'
    assert json.loads(result.breakdown_json)['required_skills'] == []
    assert result.det_score == 50
    job.skills_json = '{"required": ["unfamiliar-tool"]}'
    result = evaluate_job(session, job)
    assert result.eligibility == 'eligible'
    assert json.loads(result.missing_json) == ['unfamiliar-tool']
    assert result.det_score == 50  # Missing skills affect suitability, not a hard eligibility gate.


def test_nationality_unset_by_default_and_configurable(make_job):
    assert Settings().nationality == ""
    job = make_job(eligibility="UAE nationals only")
    assert any("Nationality" in r for r in check_eligibility(job)[0])
    assert not any("Nationality" in r for r in check_eligibility(job, Settings(nationality="Emirati"))[0])
    other = make_job(eligibility="English nationals only")
    assert "Nationality restricted to English nationals" in check_eligibility(other, Settings(nationality="Canadian"))[0]

"""Deterministic suitability ranking. Scores are not hiring probabilities."""
import json
import math
import re
from collections.abc import Mapping
from datetime import timezone

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlmodel import select

from . import ai
from .db import utcnow
from .models import Application, Job, Match
from .profile import confirmed_facts
from .tracker import Status, create_application, transition


DEFAULT_WEIGHTS = dict(required=40, role=20, location=15, eligibility=15, preferred=10)
ALIASES = {
    "burp suite": ("burp suite", "burp"),
    "penetration testing": ("penetration testing", "pentesting", "pentest", "pen testing"),
    "cybersecurity": ("cybersecurity", "cyber security", "information security", "infosec"),
    "siem": ("siem", "security information and event management"),
    "soc": ("soc", "security operations center", "security operations centre"),
    "python": ("python", "python3"),
    "javascript": ("javascript", "js"),
    "c++": ("c++", "cpp"),
    "c#": ("c#", "csharp"),
    "c": ("c",),
    "linux": ("linux",), "wireshark": ("wireshark",), "nmap": ("nmap",),
    "sql": ("sql",), "networking": ("networking", "computer networks"),
}


LOCAL_NATIONALITIES = {"emirati", "uae", "gcc"}


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nationality: str = ""  # empty = not a UAE/GCC national, so national-only roles stay excluded
    paid_only: bool = True
    match_weights: dict[str, float] = Field(default_factory=lambda: DEFAULT_WEIGHTS.copy())
    ai_min_score: float = Field(default=40, ge=0, le=100)

    @field_validator("match_weights")
    @classmethod
    def valid_weights(cls, value):
        if set(value) != set(DEFAULT_WEIGHTS):
            raise ValueError("Weights must contain required, role, location, eligibility, preferred")
        if any(not math.isfinite(v) or v < 0 for v in value.values()) or sum(value.values()) <= 0:
            raise ValueError("Weights must be finite, nonnegative and have a positive total")
        return value


class Explanation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adjustment: float = Field(ge=-10, le=10, allow_inf_nan=False)
    reasoning: str = Field(min_length=1)
    project_ids: list[int] = Field(default_factory=list)


def _contains(text, term):
    # Symbols are part of skill tokens: C must never match C++ or C#.
    return bool(re.search(r"(?<![\w+#])" + re.escape(term) + r"(?![\w+#])", text, re.I))


def canonical_skill(value):
    value = " ".join(value.lower().split())
    value = re.sub(
        r"\s*\((?:beginner|basic|intermediate|advanced|expert|proficient|fluent|native)(?:\s+(?:level|proficiency))?\)\s*$",
        "", value, flags=re.I,
    ).strip()
    return next((name for name, aliases in ALIASES.items() if value in aliases), value)


def _profile_skills(facts):
    skills = set()
    for fact in facts:
        if fact.kind != "skill":
            continue
        name = canonical_skill(fact.text)
        group = re.fullmatch(r"([^()]+)\(([^()]+)\)", name)
        if group:
            skills.add(canonical_skill(group[1].strip()))
            skills.update(canonical_skill(s.strip()) for s in group[2].split(",") if s.strip())
        else:
            skills.add(name)
    return skills


def _has_skill(text, skill):
    return any(_contains(text, alias) for alias in ALIASES.get(skill, (skill,)))


UAE = r"\b(?:uae|u\.?a\.?e\.?|united arab emirates|dubai|abu dhabi|sharjah|ajman|fujairah|ras al khaimah|umm al quwain)\b"
CYBER = r"\b(?:cyber\s*security|cyber\w*|information security|infosec|soc|penetration test\w*|pentest\w*|(?<!social\s)security(?:\s+(?!guard\b)\w+){0,2}\s+(?:analyst|engineer|operations|specialist|consultant|architect|officer|intern(?:s|ship|ships)?)|application security|network security|cloud security|it risk|threat|vulnerability|incident response|digital forensics|grc|iam|identity\s+(?:and|&)\s+access|dfir|red\s*team\w*|blue\s*team\w*|siem|malware)\b"
ADJACENT = r"\b(?:(?-i:IT)|it\s+(?=(?:support|helpdesk|service desk|audit|risk|security|infrastructure|operations|analyst|intern|graduate|trainee)\b)|(?:support|helpdesk|service desk|audit|risk|security|infrastructure|operations|analyst|intern|graduate|trainee) it|information technology|technology|tech|software|data (?:scien\w*|analy\w*|engineer\w*|platform|infrastructure)|analytics|cloud|devops|network\w*|systems?|infrastructure|risk|audit\w*|compliance|fraud|aml|governance|developer|computer science)\b"
PROGRAM = r"\b(?:internship|graduate|accelerator|trainee)\s+(?:program\w*|programme|scheme)\b"
ENTRY = r"\b(?:intern(?:s|ship|ships)?|entry[ -]level|junior|graduate|trainee|associate|apprentice|(?:soc|security)\s+analyst\s+(?:l\s*1|tier\s*1|i))\b"

DUBAI = r"\b(?:dubai|difc|dmcc|jlt|jumeirah lake towers|business bay|dxb)\b"
NON_IT = r"\b(?:(?:mechanical|civil|electrical|chemical|petroleum|structural|biomedical|mechatronics) engineer\w*|physical security|security guard|security officer)\b"
SENIOR = r"\b(?:senior|lead|principal|manager|director|head)\b|\banalyst\s+(?:ii|iii|[2-9]|l[2-9]|tier [2-9])\b"


def role_domain(title, description=""):
    """Shared conservative candidate classification; programmes may need JD evidence."""
    if re.search(NON_IT, title, re.I) and not re.search(r"cyber|information security", title, re.I):
        return "other"
    text = title + ("\n" + description if re.search(PROGRAM, title, re.I) else "")
    if re.search(CYBER, text, re.I):
        return "cyber"
    if re.search(ADJACENT, text, re.I):
        return "adjacent"
    return "programme" if re.search(PROGRAM, title, re.I) else "other"


def dubai_location(location):
    return bool(re.search(DUBAI, location, re.I))


def _experience(text):
    entry, required, uncertain = False, False, False
    numbers = dict(zero=0, one=1, two=2, three=3, four=4, five=5,
                   six=6, seven=7, eight=8, nine=9, ten=10)
    text = re.sub(r"\b(?:" + "|".join(numbers) + r")\b",
                  lambda m: str(numbers[m[0].lower()]), text, flags=re.I)
    for clause in re.split(r"[,;\n.!?]|\b(?:but|and)\b", text, flags=re.I):
        if re.search(r"\b(?:no (?:prior (?:professional )?)?experience required|experience (?:is )?not required|fresh graduates?|entry[ -]level)\b", clause, re.I):
            entry = True
        if re.search(r"\b(?:no|not|without)\b.{0,25}\b(?:experience|years?)\b|not required", clause, re.I):
            continue
        years = list(re.finditer(r"\b(\d+)(?:\s*(?:[-–]|to)\s*(\d+))?\s*\+?\s*(?:years?|yrs?)\b", clause, re.I))
        if re.search(r"preferred|desirable|optional|advantage|nice to have", clause, re.I):
            if re.search(r"required|minimum|at least|must", clause, re.I):
                uncertain = True
            continue
        for match in years:
            if re.search(r"experience|required|minimum|at least|must", clause, re.I) or match[2]:
                required |= int(match[1]) >= 2
                entry |= int(match[1]) <= 1
        if not years and re.search(r"\b(?:several|many|multiple|some) years?\b", clause, re.I):
            uncertain = True
    return entry, required, uncertain


def _clauses(text):
    return [s.strip() for s in re.split(r"[\n;.!?]+", text) if s.strip()]


def check_eligibility(job, settings=None):
    """Return (excluded reasons, review reasons); no external inference or AI."""
    settings = settings or Settings()
    excluded, review = [], []
    if job.deadline is not None:
        deadline = job.deadline.replace(tzinfo=timezone.utc) if job.deadline.tzinfo is None else job.deadline
        if deadline < utcnow().replace(tzinfo=timezone.utc):
            excluded.append("Application deadline expired")
    title = job.title.lower()
    text = "\n".join((job.title, job.description, job.eligibility))
    domain = role_domain(job.title, job.description)
    if domain == "other":
        excluded.append("Role is not cybersecurity or tech-adjacent")
    elif domain == "programme":
        review.append("Programme department unclear")
    entry, experience_required, experience_uncertain = _experience(text)
    if re.search(SENIOR, title, re.I):
        excluded.append("Role is not internship or entry level")
    elif not (entry or re.search(ENTRY, title, re.I) or re.search(PROGRAM, title, re.I)):
        review.append("Seniority unstated; verify")
    if experience_required:
        excluded.append("Requires more than one year of experience")
    if experience_uncertain:
        review.append("Experience requirement unclear; verify")
    in_dubai = dubai_location(job.location)
    in_uae = in_dubai or bool(re.search(UAE, job.location, re.I))
    if not in_uae and not job.remote:
        excluded.append("Onsite location outside UAE")
    # Only UAE without any city is ambiguous; foreign/multi-country text is not evidence of Dubai.
    uae_only = bool(re.fullmatch(r"[\s,()/-]*(?:(?:remote|onsite|hybrid)[\s,()/-]*)?(?:uae|u\.?a\.?e\.?|united arab emirates)[\s,()/-]*", job.location, re.I))
    if not in_dubai:
        if uae_only:
            review.append("UAE location without city; confirm it is Dubai")
        else:
            excluded.append("Location is not Dubai")
    if job.remote:
        if re.search(r"\b(?:worldwide|global(?:ly)?|anywhere in the world|all countries)\b", job.location, re.I):
            excluded.append("Remote role restricted outside Dubai")
        if re.search(r"\b(?:us|usa|united states|uk|united kingdom|eu|europe|india|canada)\s+(?:residents?\s+)?only\b|\bmust (?:reside|be based|live) in (?:the )?(?:us|usa|united states|uk|united kingdom|eu|india|canada)\b", job.location + "\n" + text, re.I):
            excluded.append("Remote role restricted outside UAE")
    # Restrict nationality only where the posting actually states a restriction.
    nat = settings.nationality.strip().lower()
    local = nat in LOCAL_NATIONALITIES
    for clause in _clauses(text):
        if re.search(r"\b(?:not restricted|no nationality restriction|all nationalities|any nationality)\b", clause, re.I):
            continue
        national_target = bool(re.search(
            r"\b(?:uae|gcc)\s+(?:nationals?|citizens?)\b|\bemirati(?:s|sation|zation)?\b"
            r"|الجنسية\s+الإماراتية|للمواطنين\s+فقط|مواطن\s+إماراتي|مواطني\s+دول\s+مجلس\s+التعاون", clause, re.I))
        if national_target and re.search(r"preferred|encouraged|welcome", clause, re.I) and not re.search(r"only|exclusively|restricted|must be", clause, re.I):
            review.append("Nationality preference stated; verify applications are open")
            continue
        if national_target and not local:
            excluded.append("Nationality restricted to UAE/GCC nationals")
        if re.search(r"\b(?:only|exclusively|must be|restricted to)\b", clause, re.I):
            if re.search(r"\b(?:uae|gcc|emirati)\b.{0,25}\b(?:nationals?|citizens?|nationalit\w*)\b|\b(?:emiratis|emirati nationals)\b", clause, re.I) and not local:
                excluded.append("Nationality restricted to UAE/GCC nationals")
            elif m := re.search(r"\b(english|arabic)\b.{0,15}\b(?:nationals?|citizens?)\b", clause, re.I):
                if nat != m.group(1).lower():
                    excluded.append(f"Nationality restricted to {m.group(1).title()} nationals")
    pay_text = job.description + "\n" + job.eligibility
    pay_text = re.sub(r"\b(?:paid (?:leave|time off|holidays?|vacation|sick leave)|unpaid overtime)\b", "", pay_text, flags=re.I)
    pay_text = re.sub(r"\bvolunteer(?:ing)? (?:days?|time off|opportunities)\b", "", pay_text, flags=re.I)
    zero_pay = bool(re.search(r"\b(?:salary|stipend|compensation)\s*:\s*(?:aed\s*)?0(?:\.0+)?(?:\s|$|[;,.])", pay_text, re.I))
    unpaid = zero_pay or bool(re.search(r"\b(?:unpaid|unremunerated|volunteer|without (?:pay|compensation)|no (?:pay|salary|stipend)|non[ -]paid)\b", pay_text, re.I))
    paid = bool(re.search(r"\bpaid\b|\b(?:salary|stipend|compensation)\s*(?::|of|is|provided|offered|aed|\d)|\baed\s*\d", pay_text, re.I))
    if settings.paid_only and unpaid and paid and not zero_pay:
        review.append("Contradictory compensation statements; verify paid role")
    elif settings.paid_only and unpaid:
        excluded.append("Unpaid role excluded by paid-only preference")
    elif settings.paid_only and not paid:
        review.append("Pay unstated; confirm paid compensation")
    sponsorship = False
    visa_stated = False
    for clause in _clauses(pay_text):
        if re.search(r"visa|work (?:permit|authorization)|right to work", clause, re.I):
            visa_stated = True
        if re.search(r"visa sponsorship|visa (?:provided|sponsored)|sponsor(?:ship)? (?:available|provided)", clause, re.I):
            if re.search(r"\b(?:no|not|without)\s+(?:visa\s+)?sponsor(?:ship|ed)?\b|\b(?:visa|sponsorship)\b.{0,25}\b(?:not available|not provided|unavailable)\b", clause, re.I):
                review.append("Verify stated visa/work authorization requirements against confirmed answers")
            else:
                sponsorship = True
    if not visa_stated and not sponsorship:
        review.append("Visa/work authorization unstated; verify eligibility")
    elif not sponsorship:
        review.append("Verify stated visa/work authorization requirements against confirmed answers")
    return list(dict.fromkeys(excluded)), list(dict.fromkeys(review))


def _requirements(job, known):
    required, preferred = set(), set()
    section = "required"
    for line in job.description.splitlines():
        if re.search(r"preferred|nice.to.have|desirable|bonus|optional", line, re.I):
            section = "preferred"
        elif re.search(r"required|requirements|must.have|essential", line, re.I):
            section = "required"
        target = preferred if section == "preferred" else required
        for skill in set(ALIASES) | known:
            if _has_skill(line, skill):
                target.add(skill)
    try:
        structured = json.loads(job.skills_json)
    except (ValueError, TypeError):
        structured = []
    if isinstance(structured, list):
        required.update(canonical_skill(s) for s in structured if isinstance(s, str))
    elif isinstance(structured, dict):
        for key, target in (("required", required), ("preferred", preferred)):
            values = structured.get(key, [])
            if isinstance(values, list):
                target.update(canonical_skill(s) for s in values if isinstance(s, str))
    preferred -= required
    return required, preferred


def evaluate_job(session, job, *, settings=None, explain=False, providers=None, facts=None) -> Match:
    """Persist a repeatable suitability result; optionally request a bounded explanation.

    Settings may be a Settings instance or mapping. AI failure queues an explain_match
    task and returns the persisted deterministic Match. Caller supplies a persisted Job.
    Bulk deterministic callers may supply a detached confirmed-facts snapshot.
    """
    settings = Settings.model_validate(settings) if isinstance(settings, Mapping) else settings or Settings()
    if job.id is None or session.get(Job, job.id) is None:
        raise ValueError("Job must be persisted before evaluation")
    facts = confirmed_facts(session) if facts is None else facts
    skills = _profile_skills(facts)
    projects = [f for f in facts if f.kind == "project"]
    required, preferred = _requirements(job, skills)
    matched = sorted((required | preferred) & skills)
    missing = sorted((required | preferred) - skills)
    exclusions, review = check_eligibility(job, settings)
    eligibility = "excluded" if exclusions else "review" if review else "eligible"
    learning = {"missing_skills": missing, "explicit_support": [
        clause for clause in _clauses(job.description)
        if re.search(r"\b(?:mentor\w*|training|structured learning|learning opportunities)\b", clause, re.I)
        and not re.search(r"\b(?:no|not|without)\b", clause, re.I)
    ]}
    factors = dict(
        required=len(required & skills) / len(required) if required else 0,
        preferred=len(preferred & skills) / len(preferred) if preferred else 0,
        role={"cyber": 1.0, "adjacent": 0.6, "programme": 0.6}.get(role_domain(job.title, job.description), 0.0),
        location=0.5 if any("location" in r.lower() for r in review) else float(not any("location" in r.lower() or "Remote" in r for r in exclusions)),
        eligibility=0 if exclusions else 0.5 if review else 1,
    )
    total = sum(settings.match_weights.values())
    normalized = {key: value * 100 / total for key, value in settings.match_weights.items()}
    det_score = round(sum(factors[k] * normalized[k] for k in factors), 2)
    project_text = {p.id: p.text for p in projects}
    for f in facts:
        if f.kind != "project_bullet":
            continue
        try:
            parent_id = json.loads(f.data_json).get("project_id")
        except (ValueError, TypeError, AttributeError):
            continue
        if parent_id in project_text:
            project_text[parent_id] += " " + f.text
    relevant = [pid for pid, text in project_text.items() if any(_has_skill(text, s) for s in matched)]
    breakdown = dict(domain=role_domain(job.title, job.description), factors=factors, weights=normalized,
                     contributions={k: round(factors[k] * normalized[k], 2) for k in factors},
                     required_skills=sorted(required), preferred_skills=sorted(preferred),
                     exclusions=exclusions, review_reasons=review, learning_opportunities=learning)
    result = session.get(Match, job.id) or Match(job_id=job.id)
    result.det_score = det_score
    result.ai_adjust = 0
    result.score = det_score
    result.breakdown_json = json.dumps(breakdown)
    result.matched_json = json.dumps(matched)
    result.missing_json = json.dumps(missing)
    result.projects_json = json.dumps(relevant)
    result.eligibility = eligibility
    result.priority = "excluded" if exclusions else "review" if review else "high" if det_score >= 70 else "normal"
    result.reasoning = "Suitability score, not hiring probability. " + "; ".join(exclusions + review)
    if missing:
        result.reasoning += ". Learning opportunities (missing skills): " + ", ".join(missing)
    if learning["explicit_support"]:
        result.reasoning += ". JD explicitly states: " + "; ".join(learning["explicit_support"])
    result.created_at = utcnow()
    job.filtered_reason = "; ".join(exclusions) or None
    session.add(job)
    session.add(result)
    session.flush()
    app = session.exec(select(Application).where(Application.job_id == job.id)).first()
    if app is None:
        app = create_application(session, job)
    if app.status == Status.DISCOVERED:
        transition(session, app, Status.EVALUATED, "system", "Deterministic matching completed")
    session.commit()
    if explain and not exclusions and det_score >= settings.ai_min_score:
        try:
            output = ai.run_task(
                session, "explain_match", trusted="Explain deterministic suitability using only supplied confirmed facts.",
                untrusted=[("job", job.model_dump_json()), ("confirmed_facts", json.dumps([
                    {"id": f.id, "kind": f.kind, "text": f.text} for f in facts if f.kind in {"skill", "project", "project_bullet"}
                ])), ("match", result.model_dump_json())],
                context={"job_id": job.id, "det_score": det_score}, providers=providers,
            )
        except ai.AIQueued:
            return result
        apply_explanation(session, output, {"job_id": job.id, "det_score": det_score})
        session.commit()
    return result


def apply_explanation(session, output, context):
    result = session.get(Match, context["job_id"])
    if result is None or result.det_score != context.get("det_score"):
        raise ValueError("Match missing or changed; evaluate again")
    valid_ids = {f.id for f in confirmed_facts(session) if f.kind == "project"}
    if not set(output.project_ids) <= valid_ids:
        raise ValidationError.from_exception_data("Explanation", [{
            "type": "value_error", "loc": ("project_ids",), "input": output.project_ids,
            "ctx": {"error": ValueError("Explanation references unconfirmed or unknown project IDs")},
        }])
    if result.eligibility == "excluded":
        raise ValueError("Cannot explain an excluded match")
    result.ai_adjust = output.adjustment
    result.score = round(max(0, min(100, result.det_score + output.adjustment)), 2)
    result.projects_json = json.dumps(sorted(set(output.project_ids)))
    result.reasoning += "\nAI explanation: " + output.reasoning
    session.add(result)
    return result


ai.TASKS["explain_match"] = ai.TaskConfig(schema=Explanation, prompt="explain_match")
ai.HANDLERS["explain_match"] = apply_explanation

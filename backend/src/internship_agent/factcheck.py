"""Deterministic rejection checks plus a mandatory per-claim semantic judge."""
import hashlib
import json
import re
from . import ai
from .document_schemas import FactcheckResult, TailoredCV
from .profile import confirmed_facts
from .security import EMAIL, NUMBERS

BANNED = ("i am writing to express", "passionate about", "delve", "tapestry", "fast-paced environment", "perfect candidate", "uniquely qualified", "esteemed company")
SECTION_KINDS = {"education": {"education"}, "skills": {"skill"}, "projects": {"project", "project_bullet"}, "certifications": {"cert"}, "experience": {"experience", "experience_bullet"}, "achievements": {"achievement"}}


def claims(payload):
    if isinstance(payload, TailoredCV):
        if payload.summary:
            yield "summary", "summary", payload.summary
        for section in payload.sections:
            for index, item in enumerate(section.items):
                yield f"{section.kind}:{index}", section.kind, item
    else:
        for index, item in enumerate(payload.paragraphs):
            yield f"paragraph:{index}", "cover_letter", item


def snapshot(session, job):
    facts = [{"id": f.id, "kind": f.kind, "text": f.text, "data": f.data_json, "confirmed_at": str(f.confirmed_at)} for f in confirmed_facts(session)]
    return hashlib.sha256(json.dumps({"facts": facts, "job": job.model_dump(mode="json")}, sort_keys=True).encode()).hexdigest()


def numbers(text):
    return set(re.findall(r"(?<![\w])\d+(?:[.,]\d+)*(?:%|\+)?", text))


def safe_fact_data(fact):
    # Parent profile JSON also contains independently confirmable bullets; never use them as evidence.
    data = json.loads(fact.data_json)
    allowed = {"degree", "institution", "field", "start", "end", "name", "status", "issuer", "date", "url", "title", "org", "project_id", "experience_id"}
    return {k: v for k, v in data.items() if k in allowed and isinstance(v, (str, int, float, type(None)))}


def deterministic_check(session, job, payload):
    facts = {f.id: f for f in confirmed_facts(session)}
    issues, evidence = [], []
    for key, section, item in claims(payload):
        cited = [facts[i] for i in set(item.source_fact_ids) if i in facts]
        errors = []
        if len(set(item.source_fact_ids)) != len(cited):
            errors.append("Unknown or unconfirmed source fact ID")
        if any(f.kind == "contact" for f in cited):
            errors.append("Contact details cannot support candidate claims")
        if section in SECTION_KINDS and any(f.kind not in SECTION_KINDS[section] for f in cited):
            errors.append("Source fact kind does not match section")
        if section in {"skills", "certifications"} and not any(item.text.casefold().strip() == f.text.casefold().strip() for f in cited):
            errors.append("Skill/certification must exactly match a confirmed fact")
        if any(not quote.strip() or not (quote in job.description or quote == job.company or quote == job.title)
               for quote in item.job_quotes):
            errors.append("Job quote is not an exact excerpt from the description or exact company/title")
        parents = {"project": set(), "experience": set()}
        parent_context = {}
        for fact in cited:
            if fact.kind in parents:
                parents[fact.kind].add(fact.id)
            for family in parents:
                if fact.kind == family + "_bullet":
                    parent_id = safe_fact_data(fact).get(family + "_id")
                    if parent_id is not None:
                        parents[family].add(parent_id)
                        if parent_id not in facts or facts[parent_id].kind != family:
                            errors.append("Bullet parent is missing or unconfirmed")
                        else:
                            parent_context[parent_id] = facts[parent_id]
        if section != "summary" and any(len(ids) > 1 for ids in parents.values()):
            errors.append("Claim mixes unrelated projects or employers")
        source_text = "\n".join(f.text + " " + json.dumps({k: v for k, v in safe_fact_data(f).items() if not k.endswith("_id") and k != "url"}) for f in cited)
        if not numbers(item.text) <= numbers(source_text):
            errors.append("Claim introduces a number/date absent from its cited facts")
        if EMAIL.search(item.text) or re.search(r"https?://|\bwww\.", item.text, re.I) or any(m.group("phone") or m.group("emirates_id") for m in NUMBERS.finditer(item.text)):
            errors.append("Generated claim includes contact details or links")
        if section == "cover_letter" and any(term in item.text.casefold() for term in BANNED):
            errors.append("Cover letter contains a banned generic phrase")
        if re.search(r"\b(?:in progress|studying|pursuing|candidate|expected)\b", source_text, re.I) and section in {"education", "certifications"} and not re.search(r"\b(?:in progress|studying|pursuing|candidate|expected|current)\b", item.text, re.I):
            errors.append("Student/in-progress status was dropped")
        for error in errors:
            issues.append({"claim_id": key, "reason": error})
        # Resolved parents constrain ownership/scope for the judge. Keep their nested
        # bullets out of context and their uncited numbers out of deterministic checks.
        evidence.append({"claim_id": key, "text": item.text, "facts": [{"id": f.id, "kind": f.kind, "text": f.text, "data": safe_fact_data(f)} for f in cited], "parent_context": [{"id": f.id, "kind": f.kind, "text": f.text, "data": safe_fact_data(f)} for f in parent_context.values()], "job_quotes": item.job_quotes})
    if payload.missing_information:
        issues.append({"claim_id": "document", "reason": "Missing information requires review", "missing": payload.missing_information})
    return {"passed": not issues, "issues": issues, "evidence": evidence}


def validate_judgment(result, evidence):
    expected = {row["claim_id"] for row in evidence}
    received = [d.claim_id for d in result.decisions]
    if len(received) != len(set(received)) or set(received) != expected:
        return [{"claim_id": "document", "reason": "Judge must cover every claim exactly once"}]
    return [{"claim_id": d.claim_id, "reason": d.reason} for d in result.decisions if not d.supported]


ai.TASKS["factcheck_judge"] = ai.TaskConfig(FactcheckResult, "factcheck_judge", timeout=180)

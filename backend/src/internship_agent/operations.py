"""Local tracker, aggregate analytics and copy-only follow-ups."""
from collections import Counter
from datetime import datetime, timedelta
import json
import re
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from . import security
from .db import utcnow
from .models import Application, Document, Job, Match, ProfileFact
from .preparation import get_confirmed_contact
from .profile import SessionDep
from .tracker import IllegalTransition, Status, transition

router = APIRouter(prefix="/api")
SENT = {Status.SUBMITTED, Status.INTERVIEW, Status.REJECTED, Status.OFFER}
RESPONDED = {Status.INTERVIEW, Status.REJECTED, Status.OFFER}


def application_json(session, app, job):
    match = session.get(Match, job.id)
    return dict(id=app.id, job_id=job.id, company=job.company, role=job.title,
                location=job.location, application_url=job.apply_url,
                score=match.score if match else None, **app.model_dump(exclude={"id", "job_id"}))


@router.get("/applications")
def applications(session: SessionDep, company: str = "", role: str = "", location: str = "", status: str = "", min_score: Annotated[float, Query(ge=0, le=100)] = 0, pursuing: bool = True, offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=500)] = 100):
    query = select(Application, Job).join(Job).outerjoin(Match, Match.job_id == Job.id).order_by(Match.score.desc().nulls_last(), Application.id.desc())
    for column, value in ((Job.company, company), (Job.title, role), (Job.location, location)):
        if value:
            query = query.where(column.icontains(value, autoescape=True))
    if pursuing and not status:
        query = query.where(Application.status.not_in([Status.DISCOVERED, Status.EVALUATED]))
    if status:
        query = query.where(Application.status == status)
    if min_score:
        query = query.where(Match.score >= min_score)
    return [application_json(session, app, job) for app, job in session.exec(query.offset(offset).limit(limit))]


class ApplicationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Status | None = None
    interview_status: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=10000)
    followup_at: datetime | None = None


@router.patch("/applications/{application_id}")
def edit_application(application_id: int, body: ApplicationEdit, session: SessionDep):
    app = session.get(Application, application_id)
    if app is None:
        raise HTTPException(404, "Application not found")
    for field in ("interview_status", "notes"):
        if field in body.model_fields_set and getattr(body, field) is None:
            raise HTTPException(422, f"{field} cannot be null")
    if body.status == Status.APPROVED:
        raise HTTPException(409, "Approval requires a verified application preview")
    if body.status is not None and body.status != app.status:
        try:
            transition(session, app, body.status, "user", "User updated tracker")
        except IllegalTransition as error:
            raise HTTPException(409, str(error)) from None
    for field in ("interview_status", "notes", "followup_at"):
        if field in body.model_fields_set:
            value = getattr(body, field)
            if value is None and field != "followup_at":
                raise HTTPException(422, f"{field} cannot be null")
            if field == "followup_at" and value is not None and value.tzinfo:
                from datetime import UTC
                value = value.astimezone(UTC).replace(tzinfo=None)
            setattr(app, field, value)
    session.add(app)
    security.audit(session, "user", "edit_application", f"application:{app.id}")
    session.commit()
    return application_json(session, app, session.get(Job, app.job_id))


# First failure only, in this order; denominator is stored jobs, not raw provider rows.
REJECTION_ORDER = (
    ("location", r"location|remote"),
    ("domain", r"cybersecurity|tech-adjacent"),
    ("seniority_experience", r"entry level|experience"),
    ("nationality", r"nationality"),
    ("pay", r"unpaid"),
    ("deadline", r"deadline"),
    ("other", r".*"),
)


def classification_counts(session, jobs):
    matches = {match.job_id: match for match in session.exec(select(Match))}
    counts = dict(unscored=0, eligible=0, review=0, excluded=0)
    rejected = {name: 0 for name, _ in REJECTION_ORDER}
    for job in jobs:
        match = matches.get(job.id)
        state = match.eligibility if match and match.eligibility in counts else "unscored"
        counts[state] += 1
        if state != "excluded":
            continue
        try:
            breakdown = json.loads(match.breakdown_json)
            reasons = breakdown.get("exclusions", [])
            text = "; ".join(str(reason) for reason in reasons) if isinstance(reasons, list) else ""
        except (ValueError, TypeError, AttributeError):
            text = ""
        text = text or job.filtered_reason or ""
        bucket = next(name for name, pattern in REJECTION_ORDER if re.search(pattern, text, re.I))
        rejected[bucket] += 1
    return counts, rejected


def metrics(session):
    apps = session.exec(select(Application)).all()
    jobs = session.exec(select(Job)).all()
    status = Counter(app.status for app in apps)
    counts, rejected = classification_counts(session, jobs)
    sent = sum(app.applied_at is not None or app.status in SENT for app in apps)
    responses = sum(app.status in RESPONDED for app in apps)
    prepared = len({doc.job_id for doc in session.exec(select(Document).where(Document.kind == "cv", Document.status == "ready"))})
    interviews = sum(app.status in {Status.INTERVIEW, Status.OFFER} or bool(app.interview_status.strip()) for app in apps)
    return dict(jobs_discovered=len(jobs), qualified_opportunities=counts["eligible"],
                eligibility_counts=counts, rejection_waterfall=rejected,
                classification_as_of=utcnow().isoformat(),
                qualification_definition="Qualified means eligible in stored Match results; review and unscored are separate. Re-score to apply current rules.",
                rejection_definition="Stored jobs; each excluded job counted once at its first failure: location, domain, seniority/experience, nationality, pay, deadline, other. Counts are not raw fetched provider rows.",
                applications_prepared=prepared, applications_submitted=sent,
                interviews=interviews, responses=responses,
                response_rate=round(responses / sent * 100, 2) if sent else 0,
                by_status=dict(status), response_rate_definition="Applications currently marked Interview, Rejected or Offer / all submitted applications")


@router.get("/overview")
@router.get("/analytics")
def overview(session: SessionDep):
    return metrics(session)


@router.get("/followups")
def followups(session: SessionDep, include_upcoming: bool = False):
    now = utcnow()
    name = get_confirmed_contact(session).get("name", "")
    results = []
    for app, job in session.exec(select(Application, Job).join(Job).where(Application.status == Status.SUBMITTED)):
        if app.applied_at is None:
            continue
        due = app.followup_at or app.applied_at + timedelta(days=7)
        if not include_upcoming and due > now:
            continue
        draft = f"Hello Hiring Team,\n\nI’m following up on my application for {job.title} at {job.company}. I remain interested in the opportunity and would appreciate any update on the recruitment timeline. Please let me know if I can provide further information.\n\nKind regards,\n{name}"
        results.append(dict(application_id=app.id, company=job.company, role=job.title, due_at=due, draft=draft, delivery="copy_only"))
    return sorted(results, key=lambda row: row["due_at"])

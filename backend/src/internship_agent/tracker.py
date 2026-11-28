from datetime import timedelta
from enum import StrEnum

from sqlmodel import Session, select

from . import security
from .db import utcnow
from .dedup import norm_company, norm_title
from .models import Application, ApplicationEvent, ApplicationPreview, Approval, Job


class Status(StrEnum):
    DISCOVERED = "Discovered"
    EVALUATED = "Evaluated"
    CV_PREPARED = "CV Prepared"
    READY_FOR_REVIEW = "Ready for Review"
    APPROVED = "Approved"
    SUBMITTED = "Submitted"
    INTERVIEW = "Interview"
    REJECTED = "Rejected"
    OFFER = "Offer"


# "auto" may never approve or submit (see TRANSITIONS); asserted in tests/test_tracker.py.
ACTORS = {"user", "system", "auto"}


class IllegalTransition(ValueError):
    pass


class DuplicateApplication(ValueError):
    pass


def has_consumed_approval(session: Session, application_id: int) -> bool:
    # A consumed approval means the employer submit click may already have happened.
    return session.exec(select(Approval.id).where(Approval.application_id == application_id, Approval.consumed_at.is_not(None))).first() is not None


TRANSITIONS = {
    (Status.DISCOVERED, Status.EVALUATED): ACTORS,
    (Status.EVALUATED, Status.CV_PREPARED): ACTORS,
    (Status.CV_PREPARED, Status.READY_FOR_REVIEW): ACTORS,
    (Status.READY_FOR_REVIEW, Status.CV_PREPARED): ACTORS,
    # Only the user may approve. A stored `mode: "auto"` is configuration, not
    # submission authority; an unattended path needs a future scoped opt-in policy.
    (Status.READY_FOR_REVIEW, Status.APPROVED): {"user"},
    (Status.APPROVED, Status.READY_FOR_REVIEW): {"user", "system"},
    # System submit is recorded only after apply_runner consumed the user Approval for this exact
    # payload hash (consume_approval, right before the click). Human approval is always required.
    (Status.APPROVED, Status.SUBMITTED): {"user", "system"},
    (Status.DISCOVERED, Status.SUBMITTED): {"user"},
    (Status.EVALUATED, Status.SUBMITTED): {"user"},
    (Status.CV_PREPARED, Status.SUBMITTED): {"user"},
    (Status.READY_FOR_REVIEW, Status.SUBMITTED): {"user"},
    (Status.SUBMITTED, Status.INTERVIEW): {"user", "system"},
    (Status.SUBMITTED, Status.REJECTED): {"user", "system"},
    (Status.INTERVIEW, Status.OFFER): {"user", "system"},
    (Status.INTERVIEW, Status.REJECTED): {"user", "system"},
}


def transition(
    session: Session, app: Application, to: Status, actor: str, detail: str = "",
    *, payload_sha256: str | None = None,
) -> Application:
    if actor not in ACTORS:
        raise ValueError(f"Unknown actor: {actor}")
    from_status = app.status
    if actor not in TRANSITIONS.get((from_status, to), set()):
        raise IllegalTransition(f"{actor} cannot move {from_status} to {to}")
    if from_status == Status.APPROVED and to == Status.READY_FOR_REVIEW and has_consumed_approval(session, app.id):
        raise IllegalTransition("Submission may already have been sent; verify on the employer portal, then mark it Submitted")
    # System submit gate (Package E1): requires an already claimed (consumed)
    # approval for the exact payload hash, plus any unblocked preview that recorded that
    # same payload. A newer preview must not invalidate the payload already submitted.
    if actor == "system" and to == Status.SUBMITTED:
        if not payload_sha256:
            raise IllegalTransition("System submit needs an approved payload")
        matching_preview = session.exec(
            select(ApplicationPreview).where(
                ApplicationPreview.application_id == app.id,
                ApplicationPreview.payload_sha256 == payload_sha256,
                ApplicationPreview.blocker.is_(None),
            )
        ).first()
        if matching_preview is None:
            raise IllegalTransition("No unblocked preview matches the claimed payload")
        approval = session.exec(
            select(Approval)
            .where(
                Approval.application_id == app.id,
                Approval.payload_sha256 == payload_sha256,
                Approval.consumed_at.is_not(None),
                Approval.voided_at.is_(None),
            )
            .order_by(Approval.id.desc())
        ).first()
        if approval is None:
            raise IllegalTransition("No valid consumed approval for this payload")
    at = utcnow()
    app.status = str(to)
    if to == Status.SUBMITTED:
        app.applied_at = at
    if from_status == Status.APPROVED and to == Status.READY_FOR_REVIEW:
        approvals = session.exec(select(Approval).where(
            Approval.application_id == app.id,
            Approval.consumed_at.is_(None),
            Approval.voided_at.is_(None),
        )).all()
        for approval in approvals:
            approval.voided_at = at
            session.add(approval)
    session.add(app)
    session.add(ApplicationEvent(
        application_id=app.id, from_status=from_status, to_status=str(to),
        actor=actor, at=at, detail=detail,
    ))
    security.audit(session, actor, "transition", f"application:{app.id}", f"{from_status}->{to} {detail}")
    session.commit()
    session.refresh(app)
    return app


def create_application(session: Session, job: Job) -> Application:
    existing = session.exec(select(Application).where(Application.job_id == job.id)).first()
    if existing is not None:
        raise DuplicateApplication(f"An application already exists for job {job.id}")
    app = Application(job_id=job.id)
    session.add(app)
    session.commit()
    session.refresh(app)
    return app


def recent_similar_applications(session: Session, job: Job, days: int = 90) -> list[Application]:
    candidates = session.exec(select(Application, Job).join(Job).where(
        Application.job_id != job.id,
        Application.status.in_([Status.SUBMITTED, Status.INTERVIEW, Status.REJECTED, Status.OFFER]),
        Application.applied_at >= utcnow() - timedelta(days=days),
    )).all()
    company, title = norm_company(job.company), norm_title(job.title)
    return [
        app for app, other in candidates
        if norm_company(other.company) == company and norm_title(other.title) == title
    ]

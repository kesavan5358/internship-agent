from datetime import timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from internship_agent.db import utcnow
from internship_agent.models import Application, ApplicationEvent, ApplicationPreview, Approval, AuditLog
from internship_agent.tracker import (
    TRANSITIONS,
    DuplicateApplication,
    IllegalTransition,
    Status as S,
    create_application,
    recent_similar_applications,
    transition,
)

TO_REVIEW = [S.EVALUATED, S.CV_PREPARED, S.READY_FOR_REVIEW]


def walk(session, app, path, actor="system"):
    for to in path:
        extra_kwargs = {}
        if actor == "system" and to == S.SUBMITTED:
            extra_kwargs["payload_sha256"] = "dummy-approved-hash"
        transition(session, app, to, actor=actor, **extra_kwargs)


def approved(session, job):
    app = create_application(session, job)
    walk(session, app, TO_REVIEW)
    transition(session, app, S.APPROVED, actor="user")
    preview = ApplicationPreview(
        application_id=app.id,
        adapter="mock",
        apply_url="https://example.test",
        payload_sha256="dummy-approved-hash",
        payload_json="{}",
    )
    session.add(preview)
    approval = Approval(
        application_id=app.id,
        payload_sha256="dummy-approved-hash",
        approved_at=utcnow(),
        consumed_at=utcnow(),
    )
    session.add(approval)
    session.commit()
    session.refresh(app)
    return app


def test_status_values_match_spec():
    assert [s.value for s in S] == [
        "Discovered", "Evaluated", "CV Prepared", "Ready for Review", "Approved",
        "Submitted", "Interview", "Rejected", "Offer",
    ]


def test_new_application_starts_discovered(session, make_job):
    assert create_application(session, make_job()).status == S.DISCOVERED


def test_happy_path_records_events_and_audit(session, make_job):
    app = approved(session, make_job())
    walk(session, app, [S.SUBMITTED, S.INTERVIEW, S.OFFER])
    assert app.status == S.OFFER
    path = [*TO_REVIEW, S.APPROVED, S.SUBMITTED, S.INTERVIEW, S.OFFER]
    events = session.exec(
        select(ApplicationEvent).where(ApplicationEvent.application_id == app.id).order_by(ApplicationEvent.id)
    ).all()
    assert [(e.from_status, e.to_status) for e in events] == list(zip([S.DISCOVERED, *path[:-1]], path))
    assert [e.actor for e in events] == ["system"] * 3 + ["user"] + ["system"] * 3
    assert len(session.exec(select(AuditLog).where(AuditLog.action == "transition")).all()) == len(path)


@pytest.mark.parametrize(
    "path,bad",
    [
        ([], S.SUBMITTED),  # the system can't submit without an approval
        ([], S.OFFER),
        ([], S.APPROVED),
        ([], S.DISCOVERED),  # same status
        ([S.EVALUATED], S.READY_FOR_REVIEW),  # skips CV Prepared
        ([S.EVALUATED], S.REJECTED),  # Rejected only after submission
        (TO_REVIEW, S.INTERVIEW),
    ],
)
def test_illegal_transitions_raise_and_change_nothing(session, make_job, path, bad):
    app = create_application(session, make_job())
    walk(session, app, path)
    before = app.status
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, bad, actor="system")
    session.refresh(app)
    assert app.status == before
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events


@pytest.mark.parametrize("actor,allowed", [("system", False), ("user", True), ("auto", False)])
def test_who_can_approve(session, make_job, actor, allowed):
    app = create_application(session, make_job())
    walk(session, app, TO_REVIEW)
    before = (app.status, app.applied_at)
    n_events = len(session.exec(select(ApplicationEvent)).all())
    n_approvals = len(session.exec(select(Approval)).all())
    if allowed:
        transition(session, app, S.APPROVED, actor=actor)
        assert app.status == S.APPROVED
    else:
        with pytest.raises(IllegalTransition):
            transition(session, app, S.APPROVED, actor=actor)
        session.refresh(app)
        assert (app.status, app.applied_at) == before == (S.READY_FOR_REVIEW, None)
        assert len(session.exec(select(ApplicationEvent)).all()) == n_events
        assert len(session.exec(select(Approval)).all()) == n_approvals


def test_auto_cannot_approve_ready_for_review(session, make_job):
    # A stored `mode: "auto"` never grants approval authority in this package.
    app = create_application(session, make_job())
    walk(session, app, TO_REVIEW)
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition, match="auto cannot move"):
        transition(session, app, S.APPROVED, actor="auto")
    session.refresh(app)
    assert app.status == S.READY_FOR_REVIEW
    assert app.applied_at is None
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events
    assert session.exec(select(Approval)).all() == []


def test_unknown_actor_rejected(session, make_job):
    app = create_application(session, make_job())
    with pytest.raises(ValueError):
        transition(session, app, S.EVALUATED, actor="codex")


def test_only_user_can_mark_submitted_without_approval(session, make_job):
    app = create_application(session, make_job())
    with pytest.raises(IllegalTransition):
        transition(session, app, S.SUBMITTED, actor="auto")
    transition(session, app, S.SUBMITTED, actor="user", detail="applied manually on LinkedIn")
    assert app.status == S.SUBMITTED
    assert app.applied_at is not None


def test_submit_after_approval_sets_applied_at(session, make_job):
    app = approved(session, make_job())
    assert app.applied_at is None
    transition(session, app, S.SUBMITTED, actor="system", payload_sha256="dummy-approved-hash")
    assert app.applied_at is not None


def test_auto_cannot_submit_approved_application(session, make_job):
    # Even with a stored approval, `auto` is not a submission authority.
    app = approved(session, make_job())
    approval = Approval(application_id=app.id, payload_sha256="c" * 64)
    session.add(approval)
    session.commit()
    session.refresh(approval)
    before = (app.status, app.applied_at)
    n_events = len(session.exec(select(ApplicationEvent)).all())
    n_audit = len(session.exec(select(AuditLog)).all())
    with pytest.raises(IllegalTransition, match="auto cannot move"):
        transition(session, app, S.SUBMITTED, actor="auto")
    session.refresh(app)
    session.refresh(approval)
    assert (app.status, app.applied_at) == before == (S.APPROVED, None)
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events
    assert len(session.exec(select(AuditLog)).all()) == n_audit
    assert approval.consumed_at is None
    assert approval.voided_at is None


def test_system_can_invalidate_stale_approval_but_not_approve(session, make_job):
    app = create_application(session, make_job())
    walk(session, app, TO_REVIEW)
    transition(session, app, S.APPROVED, actor="user")
    stale = Approval(application_id=app.id, payload_sha256="d" * 64)
    session.add(stale)
    session.commit()
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition):
        transition(session, app, S.APPROVED, actor="system")
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events
    transition(session, app, S.READY_FOR_REVIEW, actor="system", detail="stale inputs")
    assert app.status == S.READY_FOR_REVIEW
    session.refresh(stale)
    assert stale.voided_at is not None


@pytest.mark.parametrize("extra", [[], [S.INTERVIEW]])
def test_rejected_reachable_after_submission(session, make_job, extra):
    app = approved(session, make_job())
    walk(session, app, [S.SUBMITTED, *extra, S.REJECTED])
    assert app.status == S.REJECTED


def test_regenerate_cv_from_review(session, make_job):
    app = create_application(session, make_job())
    walk(session, app, [*TO_REVIEW, S.CV_PREPARED])
    assert app.status == S.CV_PREPARED


def test_back_to_review_voids_open_approval(session, make_job):
    app = create_application(session, make_job())
    walk(session, app, TO_REVIEW)
    transition(session, app, S.APPROVED, actor="user")
    open_appr = Approval(application_id=app.id, payload_sha256="a" * 64)
    session.add(open_appr)
    session.commit()
    transition(session, app, S.READY_FOR_REVIEW, actor="user", detail="edited cover letter")
    session.refresh(open_appr)
    assert app.status == S.READY_FOR_REVIEW
    assert open_appr.voided_at is not None


def test_duplicate_application_blocked(session, make_job):
    job = make_job()
    create_application(session, job)
    with pytest.raises(DuplicateApplication):
        create_application(session, job)


def test_db_enforces_unique_job_id(session, make_job):
    job = make_job()
    session.add(Application(job_id=job.id))
    session.commit()
    session.add(Application(job_id=job.id))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_recent_similar_applications(session, make_job):
    old = make_job(company="Help AG", title="SOC Analyst Intern", location="Dubai")
    app = create_application(session, old)
    transition(session, app, S.SUBMITTED, actor="user")
    app.applied_at = utcnow() - timedelta(days=30)
    session.add(app)
    session.commit()

    repost = make_job(company="Help AG LLC", title="SOC  Analyst Intern", location="Abu Dhabi")
    assert [a.id for a in recent_similar_applications(session, repost)] == [app.id]
    assert recent_similar_applications(session, old) == []  # never matches itself

    app.applied_at = utcnow() - timedelta(days=120)
    session.add(app)
    session.commit()
    assert recent_similar_applications(session, repost) == []


def test_unsubmitted_applications_are_not_similar(session, make_job):
    create_application(session, make_job(company="CPX", title="GRC Intern"))
    repost = make_job(company="CPX", title="GRC Intern", location="Abu Dhabi")
    assert recent_similar_applications(session, repost) == []


def test_consumed_approval_blocks_return_to_review(session, make_job):
    app = approved(session, make_job())
    n_events = len(session.exec(select(ApplicationEvent)).all())
    with pytest.raises(IllegalTransition, match="Submission may already have been sent"):
        transition(session, app, S.READY_FOR_REVIEW, actor="system")
    session.refresh(app)
    assert app.status == S.APPROVED
    assert len(session.exec(select(ApplicationEvent)).all()) == n_events
    assert all(a.voided_at is None for a in session.exec(select(Approval).where(Approval.application_id == app.id)).all())


def test_unconsumed_approval_allows_return_to_review_and_voids_it(session, make_job):
    app = create_application(session, make_job())
    walk(session, app, TO_REVIEW)
    transition(session, app, S.APPROVED, actor="user")
    open_appr = Approval(application_id=app.id, payload_sha256="a" * 64)
    session.add(open_appr)
    session.commit()
    transition(session, app, S.READY_FOR_REVIEW, actor="system", detail="stale inputs")
    session.refresh(open_appr)
    assert app.status == S.READY_FOR_REVIEW
    assert open_appr.voided_at is not None


def test_auto_actor_cannot_approve_or_submit():
    for (_, to), actors in TRANSITIONS.items():
        if to in (S.APPROVED, S.SUBMITTED):
            assert "auto" not in actors
    assert TRANSITIONS[(S.READY_FOR_REVIEW, S.APPROVED)] == {"user"}

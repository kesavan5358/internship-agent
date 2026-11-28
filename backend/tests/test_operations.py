from datetime import timedelta
import pytest
from fastapi.testclient import TestClient
from internship_agent.main import create_app
from internship_agent.db import utcnow
from internship_agent import application_preview
from internship_agent.models import Application
from internship_agent.tracker import Status, create_application, transition


PAYLOAD = {
    "adapter": "mock",
    "apply_url": "https://example.test/apply",
    "fields": [
        {"key": "first_name", "label": "First Name", "required": True, "value": "Alice", "source": "fact"},
    ],
}


def approved_application(session, make_job):
    job = make_job()
    app = create_application(session, job)
    for to in (Status.EVALUATED, Status.CV_PREPARED, Status.READY_FOR_REVIEW):
        transition(session, app, to, "system")
    prev = application_preview.save_preview(session, app, PAYLOAD)
    approval = application_preview.approve(session, app, prev.payload_sha256)
    session.refresh(app)
    return app, approval, prev


@pytest.fixture
def client(engine):
    return TestClient(create_app(engine,"token"),base_url="http://127.0.0.1",headers={"X-Session-Token":"token"})


def test_tracker_manual_submission_and_metrics(client, session, make_job):
    job=make_job(); app=create_application(session,job)
    assert client.patch(f"/api/applications/{app.id}",json={"status":"Submitted","notes":"Applied manually"}).status_code==200
    assert client.patch(f"/api/applications/{app.id}",json={"status":"Interview"}).status_code==200
    data=client.get("/api/analytics").json()
    assert data["applications_submitted"]==1 and data["interviews"]==1 and data["response_rate"]==100
    assert client.get("/api/applications?company=Company&status=Interview").json()[0]["notes"]=="Applied manually"
    assert client.get("/api/applications?company=%25").json()==[]


def test_approvals_cannot_bypass_preview(client,session,make_job):
    app=create_application(session,make_job())
    assert client.patch(f"/api/applications/{app.id}",json={"status":"Approved"}).status_code==409
    assert client.patch(f"/api/applications/{app.id}",json={"status":"Offer"}).status_code==409
    assert client.patch("/api/applications/9999",json={"notes":"x"}).status_code==404
    assert client.get("/api/applications?limit=501").status_code==422


def test_followup_is_copy_only_and_only_for_submitted(client,session,make_job):
    app=Application(job_id=make_job().id,status="Submitted",applied_at=utcnow()-timedelta(days=8))
    session.add(app);session.commit()
    results=client.get("/api/followups").json()
    assert len(results)==1 and results[0]["delivery"]=="copy_only"
    assert "following up" in results[0]["draft"]
    client.patch(f"/api/applications/{app.id}",json={"status":"Rejected"})
    assert client.get("/api/followups").json()==[]


def test_empty_analytics_no_division_by_zero(client):
    assert client.get("/api/analytics").json()["response_rate"]==0


def test_invalid_metadata_does_not_partially_transition(client,session,make_job):
    app=create_application(session,make_job())
    response=client.patch(f"/api/applications/{app.id}",json={"status":"Submitted","notes":None})
    assert response.status_code==422
    session.refresh(app)
    assert app.status=="Discovered" and app.applied_at is None


def test_classification_waterfall_counts_once_and_preserves_submitted_history(client, session, make_job):
    import json
    from internship_agent.models import Match
    from internship_agent.matching import evaluate_job
    from internship_agent.tracker import Status
    unscored = make_job()
    eligible = make_job(description='Paid. Visa sponsorship available.')
    review = make_job(description='Paid.')
    overlap = make_job(location='London', description='Unpaid role. Minimum 3 years experience required. UAE nationals only.')
    assert evaluate_job(session, eligible).eligibility == 'eligible'
    assert evaluate_job(session, review).eligibility == 'review'
    assert evaluate_job(session, overlap).eligibility == 'excluded'
    from sqlmodel import select
    app = session.exec(select(Application).where(Application.job_id == overlap.id)).one()
    app.status = Status.SUBMITTED
    app.applied_at = utcnow()
    session.add(app)
    session.commit()
    data = client.get('/api/analytics').json()
    assert data['eligibility_counts'] == dict(unscored=1, eligible=1, review=1, excluded=1)
    assert data['qualified_opportunities'] == 1
    assert data['jobs_discovered'] == sum(data['eligibility_counts'].values()) == 4
    assert data['applications_submitted'] == 1
    assert data['by_status']['Submitted'] == 1
    assert data['rejection_waterfall']['location'] == 1
    assert sum(data['rejection_waterfall'].values()) == 1
    assert data['classification_as_of'] and 'stored Match' in data['qualification_definition']


@pytest.mark.parametrize('reason, bucket', [
    ('Role is not cybersecurity or tech-adjacent; Requires more than one year of experience', 'domain'),
    ('Role is not internship or entry level; Nationality restriction', 'seniority_experience'),
    ('Nationality restricted to UAE/GCC nationals; Unpaid role excluded by paid-only preference', 'nationality'),
    ('Unpaid role excluded by paid-only preference; Application deadline expired', 'pay'),
    ('Application deadline expired', 'deadline'), ('Unknown historical reason', 'other'),
])
def test_rejection_order_from_stored_reasons(client, session, make_job, reason, bucket):
    import json
    from internship_agent.models import Match
    job = make_job(filtered_reason=reason)
    session.add(Match(job_id=job.id, eligibility='excluded', breakdown_json=json.dumps({'exclusions':reason.split('; ')})))
    session.commit()
    result = client.get('/api/analytics').json()
    assert result['eligibility_counts']['excluded'] == 1
    assert result['rejection_waterfall'][bucket] == 1
    assert sum(result['rejection_waterfall'].values()) == 1
    assert result['qualified_opportunities'] == 0


def test_applications_default_shows_only_pursued(client, session, make_job):
    from internship_agent.models import Match
    evaluated, submitted_low, submitted_high = make_job(), make_job(), make_job()
    for job, status, score in ((evaluated, 'Evaluated', 90), (submitted_low, 'Submitted', 20), (submitted_high, 'Submitted', 70)):
        session.add(Application(job_id=job.id, status=status))
        session.add(Match(job_id=job.id, score=score))
    session.commit()
    assert [row['job_id'] for row in client.get('/api/applications').json()] == [submitted_high.id, submitted_low.id]
    assert evaluated.id in [row['job_id'] for row in client.get('/api/applications?status=Evaluated').json()]
    assert {row['job_id'] for row in client.get('/api/applications?pursuing=false').json()} == {evaluated.id, submitted_low.id, submitted_high.id}


def test_patch_back_to_review_after_consumed_approval_returns_409(client, session, make_job):
    app, approval, prev = approved_application(session, make_job)
    assert application_preview.consume_approval(session, approval.id, payload_sha256=prev.payload_sha256) is True

    resp = client.patch(f"/api/applications/{app.id}", json={"status": "Ready for Review"})
    assert resp.status_code == 409
    assert "Submission may already have been sent" in resp.json()["detail"]
    session.refresh(app)
    assert app.status == Status.APPROVED


def test_patch_back_to_review_with_unconsumed_approval_returns_200(client, session, make_job):
    app, approval, prev = approved_application(session, make_job)

    resp = client.patch(f"/api/applications/{app.id}", json={"status": "Ready for Review"})
    assert resp.status_code == 200
    session.refresh(app)
    session.refresh(approval)
    assert app.status == Status.READY_FOR_REVIEW
    assert approval.voided_at is not None


def test_patch_submitted_after_consumed_approval_returns_200(client, session, make_job):
    app, approval, prev = approved_application(session, make_job)
    assert application_preview.consume_approval(session, approval.id, payload_sha256=prev.payload_sha256) is True

    resp = client.patch(f"/api/applications/{app.id}", json={"status": "Submitted"})
    assert resp.status_code == 200
    session.refresh(app)
    assert app.status == Status.SUBMITTED
    assert app.applied_at is not None

import pytest
from fastapi.testclient import TestClient

from internship_agent.main import create_app

TOKEN = "test-token"


@pytest.fixture
def client(engine, tmp_path):
    app = create_app(engine, TOKEN)
    app.state.settings_path = tmp_path / "settings.json"
    app.state.document_root = tmp_path / "documents"
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})


def posting(**overrides):
    return dict(company="Example Lab", title="SOC Analyst Intern", location="Dubai, UAE", apply_url="https://example.com/jobs/soc", description="Paid internship. No experience required. Learn Python, Linux and Nmap under a mentor.", **overrides)


def test_manual_intake_dedup_and_match(client):
    response = client.post("/api/jobs", json=posting())
    assert response.status_code == 201, response.text
    job = response.json()["job"]
    assert job["match"]["score"] >= 0
    assert isinstance(job["match"]["breakdown"], dict)
    assert job["status"] == "Evaluated"
    assert client.post("/api/jobs", json=posting()).json()["created"] is False
    assert len(client.get("/api/jobs").json()) == 1
    assert client.get(f'/api/jobs/{job["id"]}').json()["company"] == "Example Lab"


def test_excluded_job_visible_only_when_requested(client):
    body = posting()
    body["description"] = "Unpaid internship. UAE nationals only."
    result = client.post("/api/jobs", json=body)
    assert result.status_code == 201
    assert result.json()["job"]["filtered_reason"]
    assert client.get("/api/jobs").json() == []
    assert len(client.get("/api/jobs?include_filtered=true").json()) == 1


def test_list_filters_and_pagination(client):
    client.post("/api/jobs", json=posting())
    assert len(client.get("/api/jobs?company=example&location=dubai&role=soc").json()) == 1
    assert client.get("/api/jobs?company=missing").json() == []
    assert client.get("/api/jobs?company=%25").json() == []
    assert client.get("/api/jobs?offset=1").json() == []
    assert client.get("/api/jobs?min_score=101").status_code == 422
    assert client.get("/api/jobs?limit=201").status_code == 422


def test_intake_does_not_fetch_and_rejects_unsafe_urls(client):
    body = posting()
    body["apply_url"] = "file:///etc/passwd"
    assert client.post("/api/jobs", json=body).status_code == 422
    body["apply_url"] = "https://example.com/job"
    body["company"] = " "
    assert client.post("/api/jobs", json=body).status_code == 422


def test_evaluation_validates_settings_and_missing_job(client):
    assert client.post("/api/jobs/999/evaluate", json={}).status_code == 404
    job_id = client.post("/api/jobs", json=posting()).json()["job"]["id"]
    response = client.post(f"/api/jobs/{job_id}/evaluate", json={})
    assert response.status_code == 200
    assert response.json()["match"]["score"] >= 0


def test_discovery_uses_config_and_requires_token(client):
    sources = client.get("/api/discovery/sources")
    assert sources.status_code == 200
    assert isinstance(sources.json(), list)
    assert client.post("/api/discovery/scan", json={"sources": ["invented"]}).status_code == 422
    assert client.post("/api/discovery/scan", json={}, headers={"X-Session-Token": "wrong"}).status_code == 403


def test_concurrent_scans_are_rejected(client):
    with client.app.state.discovery_lock:
        response = client.post("/api/discovery/scan", json={})
    assert response.status_code == 409


def test_scan_integration_and_repeat_dedup(client, monkeypatch):
    import httpx
    from internship_agent import discovery, jobs
    monkeypatch.setattr(jobs.discovery, "load_sources", lambda _: [discovery.Source("Example", "greenhouse", "example")])
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"jobs": [{"id": 123, "title": "SOC Analyst Intern", "location": {"name": "Dubai, UAE"}, "absolute_url": "https://example.com/soc", "content": "Paid internship. Python and Linux. Training with a mentor."}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        fetcher = discovery.Fetcher(http, sleep=lambda _: None)
        client.app.state.discovery_fetcher = fetcher
        response = client.post("/api/discovery/scan", json={})
        assert response.status_code == 200, response.text
        assert response.json()["created"] == 1
        job = client.get("/api/jobs").json()[0]
        assert job["match"] and job["status"] == "Evaluated"
        response = client.post("/api/discovery/scan", json={})
        assert response.json()["duplicates"] == 1
        assert response.json()["created"] == 0


def test_ai_unavailable_returns_queued_and_keeps_deterministic_score(client):
    client.app.state.ai_providers = {}
    job_id = client.post("/api/jobs", json=posting()).json()["job"]["id"]
    response = client.post(f"/api/jobs/{job_id}/evaluate", json={"explain": True})
    assert response.status_code == 202, response.text
    assert response.json()["queued"] is True
    assert response.json()["job"]["match"]["score"] > 0
    assert response.json()["task_id"]


def test_intake_with_broken_settings_writes_nothing(engine, tmp_path):
    app = create_app(engine, TOKEN)
    settings_path = tmp_path / "settings.json"
    app.state.settings_path = settings_path
    settings_path.write_text("{not json")
    broken_client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN}, raise_server_exceptions=False)
    response = broken_client.post("/api/jobs", json=posting())
    assert response.status_code == 500
    assert broken_client.get("/api/jobs").json() == []
    if settings_path.exists():
        settings_path.unlink()
    response = broken_client.post("/api/jobs", json=posting())
    assert response.status_code == 201
    assert response.json()["job"]["status"] == "Evaluated"


def test_scan_recovers_unscored_after_db_failure(client, monkeypatch):
    from internship_agent import discovery, jobs, matching
    from internship_agent.models import Job
    from sqlalchemy.exc import OperationalError
    from sqlmodel import Session, select
    monkeypatch.setattr(jobs.discovery, 'load_sources', lambda _: [discovery.Source('Example', 'greenhouse', 'example')])
    class Fetcher:
        def get_json(self, url):
            return {'jobs': [dict(id=i, title=f'Cybersecurity Intern {i}', location={'name': 'Dubai'},
                absolute_url=f'https://example.com/{i}', content='Paid internship. Visa sponsorship available.') for i in (1, 2)]}
    client.app.state.discovery_fetcher = Fetcher()
    original = matching.evaluate_job
    def fail_first(session, job, **kwargs):
        if job.source_id == '1':
            raise OperationalError('synthetic', {}, Exception('private SQL must not leak'))
        return original(session, job, **kwargs)
    monkeypatch.setattr(matching, 'evaluate_job', fail_first)
    first = client.post('/api/discovery/scan', json={}).json()
    assert first['status'] == 'partial'
    assert (first['created'], first['evaluated'], first['unscored']) == (2, 1, 1)
    assert 'private SQL' not in str(first)
    assert client.get('/api/discovery/status', headers={'X-Session-Token': 'bad'}).status_code == 403
    monkeypatch.setattr(matching, 'evaluate_job', original)
    second = client.post('/api/discovery/scan', json={}).json()
    assert (second['created'], second['duplicates'], second['evaluated'], second['unscored']) == (0, 2, 1, 0)
    assert all(j['match']['eligibility'] == 'eligible' for j in client.get('/api/jobs').json())
    with Session(client.app.state.engine) as session:
        assert len(session.exec(select(Job)).all()) == 2


def test_disabled_scan_and_shared_lock(client, monkeypatch):
    from internship_agent import discovery, jobs
    monkeypatch.setattr(jobs.discovery, 'load_sources', lambda _: [discovery.Source('Disabled', 'ashby', 'example', False)])
    class NeverFetch:
        def get_json(self, url):
            pytest.fail('Disabled source fetched')
    client.app.state.discovery_fetcher = NeverFetch()
    result = client.post('/api/discovery/scan', json={}).json()
    assert result['status'] == result['sources'][0]['status'] == 'disabled'
    assert result['evaluated'] == 0
    with discovery.discovery_lock(client.app.state.settings_path):
        assert client.post('/api/discovery/scan', json={}).status_code == 409


def test_progress_published_before_next_source(client, monkeypatch):
    from internship_agent import discovery, jobs
    monkeypatch.setattr(jobs.discovery, 'load_sources', lambda _: [
        discovery.Source('First', 'greenhouse', 'first'), discovery.Source('Second', 'greenhouse', 'second')])
    class Fetcher:
        def get_json(self, url):
            if 'second' in url:
                state = client.get('/api/discovery/status').json()
                assert state['status'] == 'running'
                assert state['current_source'] == 'Second'
                assert state['evaluated'] == 1
                assert state['sources'][0]['eligible'] == 1
                return {'jobs': []}
            return {'jobs': [dict(id=1, title='Cybersecurity Intern', location={'name':'Dubai'},
                absolute_url='https://example.com/1', content='Paid role. Visa sponsorship available.')]}
    client.app.state.discovery_fetcher = Fetcher()
    result = client.post('/api/discovery/scan', json={}).json()
    assert result['status'] == 'completed' and not result['errors']
    assert result['discovery_running'] is False


def test_matches_ordered_in_sql_before_pagination(client, session, make_job):
    import json
    from internship_agent.models import Match
    from internship_agent.matching import evaluate_job
    expected = []
    for i in range(32):
        job = make_job(title='Cybersecurity Intern' if i % 2 else 'IT Support Intern',
            description='Paid. Visa sponsorship available.' if i % 3 else 'Pay unstated')
        match = evaluate_job(session, job)
        match.score = 10 if i % 2 else 99  # cyber must precede higher scoring adjacent
        session.add(match)
        expected.append((match.eligibility != 'eligible', i % 2 == 0, -match.score, -job.id, job.id))
    excluded = make_job(description='Unpaid role')
    assert evaluate_job(session, excluded).eligibility == 'excluded'
    unscored = make_job()
    session.commit()
    results = []
    for offset in (0, 13, 26):
        response = client.get(f'/api/jobs?mode=matches&include_filtered=true&limit=13&offset={offset}')
        assert response.status_code == 200
        results.extend(response.json())
    assert [j['id'] for j in results] == [row[-1] for row in sorted(expected)]
    assert excluded.id not in [j['id'] for j in results]
    assert unscored.id not in [j['id'] for j in results]
    assert all(j['match']['eligibility'] in ('eligible', 'review') for j in results)
    assert all(j['match']['score'] >= 20 for j in client.get('/api/jobs?mode=matches&min_score=20').json())


def test_offline_rescore_fixed_range_snapshot_and_idempotent_cursor(client, session, make_job, monkeypatch):
    from internship_agent import ai, discovery, matching
    from internship_agent.models import Application, Match
    from sqlmodel import select
    monkeypatch.setattr(ai, 'run_task', lambda *a, **kw: pytest.fail('No AI during re-score'))
    monkeypatch.setattr(discovery, 'scan', lambda *a, **kw: pytest.fail('No network during re-score'))
    jobs = [make_job(description='Paid role. Visa sponsorship available.') for _ in range(5)]
    later = Application(job_id=jobs[0].id, status='Submitted', notes='Keep history')
    session.add(later)
    session.commit()
    first = client.post('/api/jobs/rescore', json={'limit': 2}).json()
    assert first['evaluated'] == 2 and first['remaining'] == 3
    new_job = make_job(description='Paid role. Visa sponsorship available.')
    body = dict(run_id=first['run_id'], after_id=first['next_after_id'], limit=2)
    second = client.post('/api/jobs/rescore', json=body).json()
    assert second['evaluated'] == 4 and second['remaining'] == 1
    assert client.post('/api/jobs/rescore', json=body).json() == second
    last = client.post('/api/jobs/rescore', json=dict(run_id=second['run_id'], after_id=second['next_after_id'])).json()
    assert last['status'] == 'completed' and last['evaluated'] == 5
    session.expire_all()
    assert session.get(Match, new_job.id) is None
    assert all(session.get(Match, j.id).eligibility == 'eligible' for j in jobs)
    assert session.get(Application, later.id).status == 'Submitted'
    assert session.get(Application, later.id).notes == 'Keep history'
    again = client.post('/api/jobs/rescore', json={}).json()
    assert again['evaluated'] == 6 and again['status'] == 'completed'
    assert client.post('/api/jobs/rescore', json=body).status_code == 410
    assert client.post('/api/jobs/rescore', json={'limit': 201}).status_code == 422
    assert client.post('/api/jobs/rescore', json={'explain': True}).status_code == 422
    assert client.post('/api/jobs/rescore', json={}, headers={'X-Session-Token': 'bad'}).status_code == 403


@pytest.mark.parametrize('change', ['settings', 'profile'])
def test_rescore_rejects_context_change(client, session, make_job, change):
    from internship_agent.settings import Settings, save_settings
    from internship_agent.models import ProfileFact
    from internship_agent.db import utcnow
    for _ in range(2):
        make_job()
    first = client.post('/api/jobs/rescore', json={'limit': 1}).json()
    if change == 'settings':
        settings = Settings()
        settings.matching.paid_only = False
        save_settings(client.app.state.settings_path, settings)
    else:
        session.add(ProfileFact(kind='skill', text='Python', confirmed_at=utcnow()))
        session.commit()
    response = client.post('/api/jobs/rescore', json={'run_id': first['run_id'], 'after_id': first['next_after_id']})
    assert response.status_code == 409 and 'restart' in response.json()['detail']
    assert client.post('/api/jobs/rescore', json={}).json()['status'] == 'completed'


def test_rescore_failure_retry_preserves_cursor_and_later_statuses(client, session, make_job, monkeypatch):
    from internship_agent import matching
    from internship_agent.models import Application, Match, Approval
    jobs = [make_job(description='Paid role. Visa sponsorship available.') for _ in range(3)]
    app = Application(job_id=jobs[1].id, status='Approved', notes='Existing approval')
    session.add(app)
    session.commit()
    approval = Approval(application_id=app.id, payload_sha256='unchanged-payload')
    session.add(approval)
    session.commit()
    approval_id = approval.id
    original = matching.evaluate_job
    def fail(session, job, **kwargs):
        if job.id == jobs[1].id:
            raise ValueError('synthetic failure')
        return original(session, job, **kwargs)
    monkeypatch.setattr(matching, 'evaluate_job', fail)
    first = client.post('/api/jobs/rescore', json={}).json()
    assert first['status'] == 'partial' and first['evaluated'] == 1
    assert first['next_after_id'] == jobs[0].id and first['remaining'] == 2
    monkeypatch.setattr(matching, 'evaluate_job', original)
    final = client.post('/api/jobs/rescore', json={'run_id': first['run_id'], 'after_id': first['next_after_id']}).json()
    assert final['status'] == 'completed' and final['evaluated'] == 3
    rows = client.get('/api/jobs?mode=matches').json()
    assert len(rows) == 3 and all(j['match']['eligibility'] == 'eligible' for j in rows)
    assert next(j for j in rows if j['id'] == jobs[1].id)['status'] == 'Approved'

    session.expire_all()
    saved = session.get(Approval, approval_id)
    assert saved.payload_sha256 == 'unchanged-payload'
    assert saved.consumed_at is None and saved.voided_at is None


def test_manual_inventory_validates_links_without_fetching(client, tmp_path, monkeypatch):
    import httpx
    from internship_agent import jobs
    path = tmp_path / 'sources.toml'
    path.write_text('''
[[employers]]
name = "<script>alert(1)</script>"
method = "manual"
careers_url = "https://example.com/careers"
checked_date = "2026-11-08"
notes = "Inventory only; eligibility unverified."
[[employers]]
name = "Unsafe"
method = "manual"
careers_url = "javascript:alert(1)"
[[employers]]
name = "Credentials"
method = "manual"
careers_url = "https://user:pass@example.com/"
[[employers]]
name = "HTTP allowed"
method = "manual"
careers_url = "http://example.com/"
''')
    monkeypatch.setattr(jobs, 'SOURCE_CONFIG', path)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', lambda *a, **kw: pytest.fail('Inventory must not fetch URLs'))
    response = client.get('/api/discovery/employers')
    assert response.status_code == 200
    assert response.headers['content-type'] == 'application/json'
    rows = response.json()
    assert len(rows) == 2 and rows[0]['checked_date'] == '2026-11-08'
    assert rows[0]['notes'] == 'Inventory only; eligibility unverified.'
    assert rows[1]['careers_url'] == 'http://example.com/'
    assert client.get('/api/discovery/employers', headers={'X-Session-Token':'bad'}).status_code == 403

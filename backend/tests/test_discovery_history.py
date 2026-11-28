import httpx
import pytest
import json
from sqlmodel import Session, select

from internship_agent.discovery import Source
from fastapi.testclient import TestClient

from internship_agent.main import create_app
from internship_agent.models import AuditLog
from internship_agent import jobs


TOKEN = "test-token"


@pytest.fixture
def client(engine, tmp_path):
    from internship_agent.main import create_app
    app = create_app(engine, TOKEN)
    app.state.settings_path = tmp_path / "settings.json"
    app.state.document_root = tmp_path / "documents"
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": TOKEN})




def _gh(ident=1):
    return dict(id=ident, title="Security Intern", location={"name": "Remote"},
                absolute_url=f"https://careers.example/jobs/{ident}",
                content="Paid internship. Python and Linux.")


def test_discovery_scan_history_records_per_source(client, monkeypatch, tmp_path):
    # client fixture uses tmp DB; point settings at tmp path for cleanliness.
    client.app.state.settings_path = tmp_path / "settings.json"

    def load_sources(_path):
        return [Source("Good", "greenhouse", "good"), Source("Bad", "greenhouse", "bad")]

    monkeypatch.setattr(jobs.discovery, "load_sources", load_sources)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if "good" in str(request.url):
            return httpx.Response(200, json={"jobs": [_gh()]})
        return httpx.Response(503)

    client.app.state.discovery_fetcher = None
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        from internship_agent.discovery import Fetcher
        fetcher = Fetcher(http, sleep=lambda _: None)
        client.app.state.discovery_fetcher = fetcher
        response = client.post("/api/discovery/scan", json={})
        assert response.status_code == 200, response.text
        assert response.json()["created"] == 1
        fetcher.close()

    with Session(client.app.state.engine) as session:
        rows = session.exec(select(AuditLog).where(AuditLog.action == "discovery_scan").order_by(AuditLog.id.desc())).all()
        assert rows
        latest = rows[0]
        detail = json.loads(latest.detail_redacted)
        assert "sources" in detail
        assert len(detail["sources"]) == 2
        by_name = {entry["name"]: entry for entry in detail["sources"]}
        assert set(by_name) == {"Good", "Bad"}
        assert by_name["Good"]["created"] == 1
        assert by_name["Good"]["errors"] == []
        assert by_name["Bad"]["errors"]
        assert detail["created_total"] == response.json()["created"] == 1
        assert len(client.get("/api/jobs?include_filtered=true").json()) == 1

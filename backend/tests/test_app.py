import io
import logging
import stat

import pytest
from fastapi.testclient import TestClient

from internship_agent.main import HOST, configure_logging, create_app, new_session_token, prepare_data_dir

TOKEN = "secret-token-for-tests"


@pytest.fixture
def client(engine):
    app = create_app(engine=engine, token=TOKEN)

    @app.get("/api/_probe")
    def probe_get():
        return {"ok": True}

    @app.post("/api/_probe")
    def probe_post():
        return {"ok": True}

    return TestClient(app, base_url="http://127.0.0.1:8000")


def test_binds_loopback_only():
    assert HOST == "127.0.0.1"


def test_health_needs_no_token(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("headers", [{}, {"X-Session-Token": "wrong"}])
def test_api_requires_token(client, method, headers):
    assert getattr(client, method)("/api/_probe", headers=headers).status_code == 403


@pytest.mark.parametrize("method", ["get", "post"])
def test_api_accepts_valid_token(client, method):
    r = getattr(client, method)("/api/_probe", headers={"X-Session-Token": TOKEN})
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_rejects_foreign_host_header(client):  # DNS-rebinding guard
    assert client.get("/health", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/health", headers={"host": "localhost:8000"}).status_code == 200


def _preflight(client, origin):
    return client.options(
        "/api/_probe",
        headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "x-session-token"},
    )


def test_cors_allows_only_dashboard_origin(client):
    ok = _preflight(client, "http://127.0.0.1:3100")
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == "http://127.0.0.1:3100"
    old = _preflight(client, "http://127.0.0.1:3000")
    assert old.headers.get("access-control-allow-origin") is None
    bad = _preflight(client, "http://evil.example")
    assert bad.headers.get("access-control-allow-origin") is None


def test_new_session_token_file(tmp_path):
    path = tmp_path / ".session_token"
    t1 = new_session_token(path)
    assert len(t1) >= 32
    assert path.read_text() == t1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert new_session_token(path) != t1


@pytest.mark.parametrize("path", ["/docs", "/openapi.json", "/anything"])
def test_token_required_everywhere_except_health(client, path):  # deny by default
    assert client.get(path).status_code == 403
    assert client.get(path, headers={"X-Session-Token": TOKEN}).status_code != 403


def test_logging_redacts_uvicorn_records():
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    buf = io.StringIO()
    try:
        configure_logging(buf)
        logging.getLogger("uvicorn.access").info('"GET /api/x?to=%s HTTP/1.1" 200', "aisha.rahman.test@example.com")
        logging.getLogger("internship_agent").warning("call +971 50 123 4567")
    finally:
        root.handlers[:], root.level = saved
    out = buf.getvalue()
    assert "[EMAIL]" in out and "[PHONE]" in out
    assert "@" not in out and "4567" not in out


def test_prepare_data_dir_is_private(tmp_path):
    d = tmp_path / "data"
    assert stat.S_IMODE(prepare_data_dir(d).stat().st_mode) == 0o700
    d.chmod(0o755)
    assert stat.S_IMODE(prepare_data_dir(d).stat().st_mode) == 0o700

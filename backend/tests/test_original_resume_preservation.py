import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from internship_agent.ai import FakeProvider
from internship_agent.db import init_db, make_engine
from internship_agent.main import create_app
from internship_agent.profile import (
    UnsupportedFile,
    import_cv,
    resolve_data_dir,
)
from test_profile import GOOD

TOKEN = "t" * 40
H = {"X-Session-Token": TOKEN}
FIX = Path(__file__).parent / "fixtures"
PDF = (FIX / "synthetic_cv.pdf").read_bytes()


def make_client(engine, *responses):
    fake = FakeProvider(list(responses))
    app = create_app(engine=engine, token=TOKEN, ai_providers={"claude_cli": fake})
    return TestClient(app, base_url="http://127.0.0.1:8000"), fake


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def test_exact_bytes_stored_byte_for_byte(engine, tmp_path):
    client, _ = make_client(engine, GOOD)
    r = client.post("/api/profile/cv", headers=H, files={"file": ("cv.pdf", PDF, "application/octet-stream")})
    assert r.status_code == 200
    digest = _digest(PDF)
    stored = tmp_path / "cv" / f"{digest}.pdf"
    assert stored.is_file()
    assert stored.read_bytes() == PDF


def test_file_and_directory_modes(engine, tmp_path):
    client, _ = make_client(engine, GOOD)
    client.post("/api/profile/cv", headers=H, files={"file": ("cv.pdf", PDF, "application/octet-stream")})
    cv_dir = tmp_path / "cv"
    digest = _digest(PDF)
    assert (cv_dir.stat().st_mode & 0o777) == 0o700
    assert ((cv_dir / f"{digest}.pdf").stat().st_mode & 0o777) == 0o600


def test_reupload_does_not_duplicate(engine, tmp_path):
    client, _ = make_client(engine, GOOD, GOOD)
    client.post("/api/profile/cv", headers=H, files={"file": ("cv.pdf", PDF, "application/octet-stream")})
    before = sorted((tmp_path / "cv").iterdir())
    client.post("/api/profile/cv", headers=H, files={"file": ("cv.pdf", PDF, "application/octet-stream")})
    after = sorted((tmp_path / "cv").iterdir())
    assert len(before) == 1
    assert len(after) == 1
    assert after == before


def test_api_response_has_no_cv_path_or_hash(engine, tmp_path):
    client, _ = make_client(engine, GOOD)
    r = client.post("/api/profile/cv", headers=H, files={"file": ("cv.pdf", PDF, "application/octet-stream")})
    assert r.status_code == 200
    body = r.text
    digest = _digest(PDF)
    assert "cv/" not in body
    assert digest not in body
    assert str(tmp_path) not in body


def test_rejected_upload_stores_nothing(engine, tmp_path):
    client, _ = make_client(engine)
    r = client.post("/api/profile/cv", headers=H, files={"file": ("cv.pdf", b"hello", "application/octet-stream")})
    assert r.status_code == 415
    cv_dir = tmp_path / "cv"
    if cv_dir.exists():
        assert list(cv_dir.iterdir()) == []


def test_rejected_import_stores_nothing(session, tmp_path):
    with pytest.raises(UnsupportedFile):
        import_cv(session, b"hello", "cv.pdf")
    cv_dir = tmp_path / "cv"
    if cv_dir.exists():
        assert list(cv_dir.iterdir()) == []


def test_import_cv_in_memory_session_stores_nothing(monkeypatch):
    engine = make_engine("sqlite:///:memory:")
    init_db(engine)
    fake, providers = _providers(GOOD)
    def _fail_store(*_args, **_kwargs):
        raise AssertionError("stored")
    monkeypatch.setattr("internship_agent.profile._store_original_cv", _fail_store)
    with Session(engine) as session:
        assert resolve_data_dir(session) is None
        facts = import_cv(session, PDF, "cv.pdf", providers=providers)
    engine.dispose()
    assert facts


def test_import_cv_none_data_dir_stores_nothing(session, tmp_path, monkeypatch):
    monkeypatch.setattr("internship_agent.profile.resolve_data_dir", lambda _session: None)
    fake, providers = _providers(GOOD)
    facts = import_cv(session, PDF, "cv.pdf", providers=providers, data_dir=None)
    cv_dir = tmp_path / "cv"
    if cv_dir.exists():
        assert list(cv_dir.iterdir()) == []
    assert facts


def _providers(response):
    fake = FakeProvider([response])
    return fake, {"claude_cli": fake}

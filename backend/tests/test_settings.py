import stat

import pytest
from fastapi.testclient import TestClient

from internship_agent import settings as settings_module
from internship_agent.main import create_app
from internship_agent.settings import load_settings


@pytest.fixture(autouse=True)
def stub_provider_config(monkeypatch):
    """Provider discovery is stubbed so these tests never read real config or models."""
    monkeypatch.setattr(settings_module.ai, "configured_providers", lambda: {"codex_cli": object()})


def make_client(engine, tmp_path):
    app = create_app(engine, "token")
    app.state.settings_path = tmp_path / "settings.json"
    return TestClient(app, base_url="http://127.0.0.1", headers={"X-Session-Token": "token"})


def test_settings_persist_preferences_only_on_explicit_save(engine, tmp_path):
    client = make_client(engine, tmp_path)
    path = tmp_path / "settings.json"
    body = client.get("/api/settings").json()
    assert body["matching"]["paid_only"] is True
    assert body["providers"] == ["codex_cli"]
    body.pop("providers")
    body.pop("unpaid_changes_only_by_user")
    body["matching"]["paid_only"] = False
    assert client.put("/api/settings", json=body).status_code == 200
    assert load_settings(path).matching.paid_only is False
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    body["application"]["daily_cap"] = 0
    assert client.put("/api/settings", json=body).status_code == 422


def test_unknown_application_key_is_rejected_and_stored_settings_unchanged(engine, tmp_path):
    client = make_client(engine, tmp_path)
    path = tmp_path / "settings.json"
    body = client.get("/api/settings").json()
    body.pop("providers")
    body.pop("unpaid_changes_only_by_user")
    body["application"]["mode"] = "review"
    assert client.put("/api/settings", json=body).status_code == 200
    stored = path.read_bytes()

    response = client.put("/api/settings", json={"application": {"auto_submit": True}})
    assert response.status_code == 422
    assert path.read_bytes() == stored
    settings = load_settings(path)
    assert settings.application.mode == "review"
    assert not hasattr(settings.application, "auto_submit")


def test_invalid_local_settings_reported_as_settings_error(engine, tmp_path):
    client = make_client(engine, tmp_path)
    (tmp_path / "settings.json").write_text("{not json at all")
    response = client.get("/api/settings")
    assert response.status_code == 503
    assert "settings are invalid" in response.json()["detail"]
    assert "provider" not in response.json()["detail"]
    assert str(tmp_path) not in response.text
    assert "not json at all" not in response.text


def test_provider_config_error_not_reported_as_settings_error(engine, tmp_path, monkeypatch):
    client = make_client(engine, tmp_path)
    assert client.put("/api/settings", json={"retention_days": 30}).status_code == 200

    def broken():
        raise ValueError("missing /home/secret/config/ai.toml")

    monkeypatch.setattr(settings_module.ai, "configured_providers", broken)
    response = client.get("/api/settings")
    assert response.status_code == 503
    assert "provider configuration" in response.json()["detail"]
    assert "settings are invalid" not in response.json()["detail"]
    assert "/home/secret" not in response.text
    assert "ai.toml" not in response.text

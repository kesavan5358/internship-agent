import pytest
from internship_agent import ai


def test_checked_in_config_uses_codex_then_claude():
    assert list(ai.configured_providers()) == ["codex_cli", "claude_cli"]


def test_config_can_select_provider_order_and_models(tmp_path, monkeypatch):
    monkeypatch.setattr(ai, "MODELS", ai.MODELS.copy())
    config = tmp_path / "ai.toml"
    config.write_text('providers=["codex_cli"]\n[models]\ncodex_cli="explicit-test-model"\n')
    assert list(ai.configured_providers(config)) == ["codex_cli"]
    assert ai.MODELS["codex_cli"] == "explicit-test-model"


@pytest.mark.parametrize("body", ['providers=["unknown"]', 'providers="codex_cli"', 'providers=[]\n[models]\ncodex_cli=""'])
def test_unknown_config_fails_closed(tmp_path, body):
    config = tmp_path / "ai.toml"; config.write_text(body)
    with pytest.raises(ValueError):
        ai.configured_providers(config)


def test_codex_disables_execution_and_connected_apps(monkeypatch):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    def run(argv, **kwargs):
        for feature in ("shell_tool", "apps", "multi_agent", "browser_use", "view_image"):
            i = argv.index(feature)
            assert argv[i-1] == "--disable"
        assert 'web_search="disabled"' in argv and "mcp_servers={}" in argv
        Path(argv[argv.index("-o") + 1]).write_text(json.dumps({"ok": True}))
        return SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr(ai.subprocess, "run", run)
    assert ai.codex_cli("system", "untrusted", {}, model="test", effort="high", timeout=5)[0] == {"ok": True}


def test_strict_codex_schema_preserves_nullable_fields_and_requires_defaults():
    from internship_agent.document_schemas import TailoredCV
    original = TailoredCV.model_json_schema()
    strict = ai.strict_output_schema(original)
    assert "summary" in strict["required"]
    assert strict["additionalProperties"] is False
    assert "summary" not in original["required"]
    assert {"type": "null"} in strict["properties"]["summary"]["anyOf"]
    claim = strict["$defs"]["Claim"]
    assert set(claim["required"]) == set(claim["properties"])
    assert "default" not in claim["properties"]["job_quotes"]

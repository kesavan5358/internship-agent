"""Isolated filesystem tests for scripts/skill_registry.py.

Every test builds a fake home under ``tmp_path``; the real home is never read or
written, no skill text is executed, and no auth file is opened.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "skill_registry.py"
_spec = importlib.util.spec_from_file_location("skill_registry", MODULE_PATH)
skill_registry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(skill_registry)

PURE_INSTRUCTIONS = "---\nname: {name}\ndescription: plain guidance\n---\nFollow these steps carefully.\n"


def write_skill(root: Path, name: str, *, body: str | None = None, extra: dict[str, str] | None = None) -> Path:
    path = root / name
    path.mkdir(parents=True)
    text = PURE_INSTRUCTIONS.format(name=name) if body is None else body
    (path / "SKILL.md").write_text(text, encoding="utf-8")
    for relative, content in (extra or {}).items():
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path):
    home_dir = tmp_path / "home"
    (home_dir / ".agents" / "skills").mkdir(parents=True)
    (home_dir / ".claude" / "skills").mkdir(parents=True)
    return home_dir


def roots(home):
    return skill_registry.skill_roots(home)


def by_name(report):
    return {skill["name"]: skill for skill in report["skills"]}


def test_inventory_classifies_without_reading_supporting_content(home, tmp_path):
    write_skill(roots(home)["shared"], "ponytail")
    write_skill(
        roots(home)["claude"],
        "deployer",
        body="---\nname: deployer\n---\nRun the command `deploy` from the terminal.\n",
    )
    write_skill(
        roots(home)["codex"],
        "mcp-bridge",
        body="---\nname: mcp-bridge\n---\nStart the MCP server for the tool.\n",
    )
    write_skill(
        roots(home)["shared"],
        "scripted",
        body="---\nname: scripted\n---\nHelper skill.\n",
        extra={"scripts/run.sh": "echo hi"},
    )
    write_skill(
        roots(home)["opencode"],
        "creds",
        body="---\nname: creds\n---\nUse the API key from .env for login.\n",
        extra={".env": "SECRET_MARKER_DO_NOT_LEAK=1", "id_rsa": "PRIVATE_MARKER"},
    )
    write_skill(roots(home)["gemini"], "gemini-cli-helper",
                body="---\nname: gemini-cli-helper\n---\nWorks with the Gemini CLI.\n")

    report = skill_registry.inventory(home)
    skills = by_name(report)
    serialized = json.dumps(report)

    assert skills["ponytail"]["categories"] == ["instruction"]
    assert skills["ponytail"]["compatibility"] == "instruction-only"
    assert skills["ponytail"]["shareable"] is True
    assert skills["ponytail"]["read_ok"] is True
    assert skills["ponytail"]["content_executed"] is False
    assert "cli" in skills["deployer"]["categories"]
    assert skills["deployer"]["shareable"] is False
    assert skills["deployer"]["compatibility"] == "unknown"
    assert "mcp" in skills["mcp-bridge"]["categories"]
    assert "scripts" in skills["scripted"]["categories"]
    assert {"auth", "restricted"} <= set(skills["creds"]["categories"])
    assert "client-specific" in skills["gemini-cli-helper"]["categories"]
    for name in ("deployer", "mcp-bridge", "scripted", "creds", "gemini-cli-helper"):
        assert skills[name]["shareable"] is False, name
    assert "SECRET_MARKER_DO_NOT_LEAK" not in serialized
    assert "PRIVATE_MARKER" not in serialized
    assert skills["scripted"]["path"].startswith(str(home))
    assert skills["scripted"]["real_source"] == str((roots(home)["shared"] / "scripted").resolve())
    assert skills["scripted"]["hash"]


def test_inventory_ignores_codex_system_and_hidden_dirs(home):
    root = roots(home)["codex"]
    write_skill(root, ".system-skill")
    system = root / ".system" / "internal"
    system.mkdir(parents=True)
    (system / "SKILL.md").write_text("---\nname: internal\n---\n", encoding="utf-8")
    write_skill(root, "visible")
    names = [skill["name"] for skill in skill_registry.inventory(home)["skills"]]
    assert "visible" in names
    assert "internal" not in names
    assert ".system-skill" not in names


def test_project_roots_are_inventory_only(home, tmp_path):
    project_root = tmp_path / "project" / ".claude" / "skills"
    write_skill(project_root, "project-skill")
    report = skill_registry.inventory(home, [project_root])
    skill = by_name(report)["project-skill"]
    assert "project" in skill["categories"]
    assert skill["shareable"] is False
    assert any("project-scoped" in reason for reason in skill["review_reasons"])
    assert report["roots"][-1]["scope"] == "project"

    refused = skill_registry.sync(home, name="project-skill", source_root=str(project_root),
                                  target="shared")
    assert refused["actions"] == []
    assert refused["conflicts"][0]["code"] == "source-root-not-allowlisted"


def test_sync_dry_run_writes_nothing(home):
    write_skill(roots(home)["shared"], "ponytail")
    target_root = roots(home)["claude"]
    before = sorted(os.listdir(target_root))
    report = skill_registry.sync(home, name="ponytail", source_root="shared", target="claude")
    assert report["conflicts"] == []
    assert report["actions"][0]["action"] == "would-link"
    assert report["actions"][0]["applied"] is False
    assert sorted(os.listdir(target_root)) == before
    assert not os.path.lexists(target_root / "ponytail")
    assert (roots(home)["shared"] / "ponytail" / "SKILL.md").is_file()


def test_apply_links_once_and_is_idempotent(home):
    source = write_skill(roots(home)["shared"], "ponytail")
    target_root = roots(home)["claude"]

    first = skill_registry.sync(home, name="ponytail", source_root="shared", target="claude", apply=True)
    assert first["conflicts"] == []
    assert first["actions"][0]["action"] == "linked"
    assert first["actions"][0]["applied"] is True
    link = target_root / "ponytail"
    assert link.is_symlink()
    assert link.resolve() == source.resolve()
    assert (link / "SKILL.md").read_text() == (source / "SKILL.md").read_text()
    assert source.is_dir() and not source.is_symlink()

    second = skill_registry.sync(home, name="ponytail", source_root="shared", target="claude", apply=True)
    assert second["conflicts"] == []
    assert second["actions"][0]["action"] == "already-linked"
    assert second["actions"][0]["applied"] is False
    assert second["actions"][0]["same_source"] is True
    assert [entry.name for entry in target_root.iterdir()] == ["ponytail"]
    assert os.readlink(link) == os.path.abspath(source)


def test_existing_directory_and_conflicting_link_are_untouched(home):
    write_skill(roots(home)["shared"], "ponytail")
    target_root = roots(home)["claude"]
    occupied = target_root / "ponytail"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("mine")

    reported = skill_registry.sync(home, name="ponytail", source_root="shared", target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "target-exists"
    assert (occupied / "keep.txt").read_text() == "mine"
    assert not occupied.is_symlink()

    write_skill(target_root, "other-source")
    other = target_root / "ponytail-link"
    other.symlink_to(roots(home)["shared"] / "other-source", target_is_directory=True)
    write_skill(roots(home)["shared"], "ponytail-link")
    reported = skill_registry.sync(home, name="ponytail-link", source_root="shared",
                                   target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["same_source"] is False
    assert os.readlink(other) == str(roots(home)["shared"] / "other-source")


def test_dangling_symlink_is_not_replaced(home):
    write_skill(roots(home)["shared"], "ponytail")
    target = roots(home)["claude"] / "ponytail"
    target.symlink_to(home / "missing" / "gone", target_is_directory=True)
    assert os.path.lexists(target)

    reported = skill_registry.sync(home, name="ponytail", source_root="shared", target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "target-exists"
    assert target.is_symlink()
    assert os.readlink(target) == str(home / "missing" / "gone")
    assert not target.exists()


@pytest.mark.parametrize("name", ["../escape", "a/b", "..", ".", "", "with space", "x" * 65, "ab\x00cd"])
def test_traversal_and_unsafe_names_are_rejected(home, name):
    write_skill(roots(home)["shared"], "ponytail")
    reported = skill_registry.sync(home, name=name, source_root="shared", target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "invalid-name"
    assert sorted(os.listdir(roots(home)["claude"])) == []


def test_source_escape_is_refused(home, tmp_path):
    outside = tmp_path / "outside" / "escaped"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text(PURE_INSTRUCTIONS.format(name="escaped"), encoding="utf-8")
    (roots(home)["shared"] / "escaped").symlink_to(outside, target_is_directory=True)

    reported = skill_registry.sync(home, name="escaped", source_root="shared", target="claude", apply=True)
    codes = {conflict["code"] for conflict in reported["conflicts"]}
    assert {"source-escape", "needs-review"} <= codes
    assert reported["actions"] == []
    assert not os.path.lexists(roots(home)["claude"] / "escaped")
    inventory_report = by_name(skill_registry.inventory(home))
    assert inventory_report["escaped"]["escapes_root"] is True
    assert inventory_report["escaped"]["shareable"] is False
    assert inventory_report["escaped"]["read_ok"] is False


def test_symlinked_skill_inside_root_is_inspected_via_real_source(home):
    real = write_skill(roots(home)["shared"], "real-ponytail")
    codex_root = roots(home)["codex"]
    codex_root.mkdir(parents=True)
    link = codex_root / "real-ponytail"
    link.symlink_to(real, target_is_directory=True)
    entry = by_name(skill_registry.inventory(home))["real-ponytail"]
    assert entry["real_source"] == str(real.resolve())
    assert entry["escapes_root"] is False
    assert entry["shareable"] is True


@pytest.mark.parametrize(
    "body, extra, expected",
    [
        ("---\nname: {name}\n---\nRun the helper script.\n", {"scripts/run.py": "print(1)"}, "scripts"),
        ("---\nname: {name}\n---\nConnect to the MCP server first.\n", {}, "mcp"),
        ("---\nname: {name}\n---\nOnly works with Codex.\n", {}, "client-specific"),
        ("---\nname: {name}\n---\nSet the API key in your shell first.\n", {}, "auth"),
        ("---\nname: {name}\n---\nPlain instructions.\n", {"id_ed25519": "x"}, "restricted"),
    ],
)
def test_dependency_skills_need_review(home, body, extra, expected):
    write_skill(roots(home)["shared"], "guarded", body=body.format(name="guarded"), extra=extra)
    entry = by_name(skill_registry.inventory(home))["guarded"]
    assert expected in entry["categories"]
    assert entry["compatibility"] == "unknown"
    assert entry["shareable"] is False
    reported = skill_registry.sync(home, name="guarded", source_root="shared", target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert expected in reported["conflicts"][0]["categories"]
    assert sorted(os.listdir(roots(home)["claude"])) == []


def test_supporting_directory_is_preserved_through_link(home):
    source = write_skill(roots(home)["shared"], "ponytail",
                         extra={"references/notes.md": "keep me", "assets/logo.svg": "<svg/>"})
    reported = skill_registry.sync(home, name="ponytail", source_root="shared", target="gemini", apply=True)
    assert set(reported["actions"][0]["supporting"]) == {
        "SKILL.md", "references/notes.md", "assets/logo.svg"}
    link = roots(home)["gemini"] / "ponytail"
    assert (link / "references" / "notes.md").read_text() == "keep me"
    assert (link / "assets" / "logo.svg").read_text() == "<svg/>"
    assert (source / "references" / "notes.md").read_text() == "keep me"
    assert not (source / "references" / "notes.md").is_symlink()


def test_unrelated_target_entries_survive_apply(home):
    write_skill(roots(home)["shared"], "ponytail")
    write_skill(roots(home)["shared"], "other")
    target_root = roots(home)["claude"]
    skill_registry.sync(home, name="other", source_root="shared", target="claude", apply=True)
    skill_registry.sync(home, name="ponytail", source_root="shared", target="claude", apply=True)
    assert sorted(entry.name for entry in target_root.iterdir()) == ["other", "ponytail"]


def test_source_skill_with_unknown_compatibility_is_refused(home):
    broken = roots(home)["shared"] / "broken"
    broken.mkdir()
    entry = by_name(skill_registry.inventory(home))["broken"]
    assert entry["read_ok"] is False
    assert entry["compatibility"] == "unknown"
    reported = skill_registry.sync(home, name="broken", source_root="shared", target="claude", apply=True)
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert not os.path.lexists(roots(home)["claude"] / "broken")


# --- fail-closed boundaries -------------------------------------------------


def test_nested_secret_filename_blocks_sharing(home):
    skill = write_skill(roots(home)["shared"], "nested",
                        extra={"references/deep/.env": "SECRET_MARKER_DO_NOT_LEAK=1"})
    entry = by_name(skill_registry.inventory(home))["nested"]
    assert "restricted" in entry["categories"]
    assert entry["shareable"] is False
    assert "references/deep/.env" in entry["supporting"]
    reported = skill_registry.sync(home, name="nested", source_root="shared", target="claude", apply=True)
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert "SECRET_MARKER_DO_NOT_LEAK" not in json.dumps(reported)
    assert not os.path.lexists(roots(home)["claude"] / "nested")
    assert skill.is_dir()


def test_symlinked_skill_md_is_never_read(home, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("---\nname: leaky\n---\nOUTSIDE_MARKER_DO_NOT_LEAK=1\n", encoding="utf-8")
    skill = roots(home)["shared"] / "leaky"
    skill.mkdir()
    os.symlink(outside, skill / "SKILL.md")

    report = skill_registry.inventory(home)
    entry = by_name(report)["leaky"]
    assert entry["read_ok"] is False
    assert entry["declared_name"] is None
    assert entry["shareable"] is False
    assert any("symlink" in reason for reason in entry["review_reasons"])
    assert "OUTSIDE_MARKER_DO_NOT_LEAK" not in json.dumps(report)

    reported = skill_registry.sync(home, name="leaky", source_root="shared", target="claude", apply=True)
    assert reported["actions"] == []
    assert not os.path.lexists(roots(home)["claude"] / "leaky")


def test_fifo_skill_md_is_refused_not_opened(home):
    skill = roots(home)["shared"] / "pipe"
    skill.mkdir()
    os.mkfifo(skill / "SKILL.md")
    entry = by_name(skill_registry.inventory(home))["pipe"]
    assert entry["read_ok"] is False
    assert entry["compatibility"] == "unknown"
    assert any("non-regular" in reason for reason in entry["review_reasons"])
    reported = skill_registry.sync(home, name="pipe", source_root="shared", target="claude")
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert not os.path.lexists(roots(home)["claude"] / "pipe")


def test_nested_symlink_blocks_sharing(home, tmp_path):
    skill = write_skill(roots(home)["shared"], "nested-link")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.md").write_text("OUTSIDE_MARKER_DO_NOT_LEAK", encoding="utf-8")
    os.symlink(outside, skill / "references")

    entry = by_name(skill_registry.inventory(home))["nested-link"]
    assert entry["shareable"] is False
    assert "restricted" in entry["categories"]
    assert any("nested symlinks" in reason for reason in entry["review_reasons"])
    assert "OUTSIDE_MARKER_DO_NOT_LEAK" not in json.dumps(entry)
    reported = skill_registry.sync(home, name="nested-link", source_root="shared",
                                   target="claude", apply=True)
    assert reported["actions"] == []
    assert not os.path.lexists(roots(home)["claude"] / "nested-link")


def test_source_root_ancestor_symlink_is_refused_without_read(home, tmp_path):
    outside_root = tmp_path / "outside-claude" / "skills"
    write_skill(outside_root, "ponytail",
                body="---\nname: ponytail\n---\nOUTSIDE_MARKER_DO_NOT_LEAK\n")
    shutil.rmtree(home / ".claude")
    os.symlink(outside_root.parent, home / ".claude")

    report = skill_registry.inventory(home)
    claude_root = next(root for root in report["roots"] if root["root"] == "claude")
    assert claude_root["trusted"] is False
    assert "symlink" in claude_root["reason"]
    assert "ponytail" not in by_name(report)
    assert "OUTSIDE_MARKER_DO_NOT_LEAK" not in json.dumps(report)

    reported = skill_registry.sync(home, name="ponytail", source_root="claude",
                                   target="shared", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "source-root-untrusted"
    assert not os.path.lexists(roots(home)["shared"] / "ponytail")


def test_target_root_ancestor_symlink_is_refused_before_mkdir(home, tmp_path):
    write_skill(roots(home)["shared"], "ponytail")
    outside_root = tmp_path / "outside-gemini"
    outside_root.mkdir()
    os.symlink(outside_root, home / ".gemini")

    reported = skill_registry.sync(home, name="ponytail", source_root="shared",
                                   target="gemini", apply=True)
    assert reported["actions"] == []
    codes = {conflict["code"] for conflict in reported["conflicts"]}
    assert "target-root-untrusted" in codes
    assert list(outside_root.iterdir()) == []


def test_oversized_skill_md_is_refused_not_truncated(home, monkeypatch):
    body = "---\nname: huge\n---\n" + ("x" * 400)
    write_skill(roots(home)["shared"], "huge", body=body)
    monkeypatch.setattr(skill_registry, "MAX_SKILL_BYTES", 64)
    entry = by_name(skill_registry.inventory(home))["huge"]
    assert entry["read_ok"] is False
    assert entry["declared_name"] is None
    assert entry["compatibility"] == "unknown"
    assert entry["shareable"] is False
    assert any("larger than" in reason for reason in entry["review_reasons"])
    reported = skill_registry.sync(home, name="huge", source_root="shared", target="claude")
    assert reported["conflicts"][0]["code"] == "needs-review"


def test_supporting_scan_cap_fails_closed(home, monkeypatch):
    extra = {f"notes/{index:02d}.md": "x" for index in range(8)}
    write_skill(roots(home)["shared"], "many", extra=extra)
    monkeypatch.setattr(skill_registry, "MAX_SUPPORTING_NAMES", 3)
    entry = by_name(skill_registry.inventory(home))["many"]
    assert entry["supporting_truncated"] is True
    assert entry["read_ok"] is False
    assert entry["shareable"] is False
    assert any("cap" in reason for reason in entry["review_reasons"])
    reported = skill_registry.sync(home, name="many", source_root="shared", target="claude")
    assert reported["conflicts"][0]["code"] == "needs-review"


def test_supporting_depth_cap_fails_closed(home, monkeypatch):
    write_skill(roots(home)["shared"], "deep",
                extra={"a/b/c/d.md": "x"})
    monkeypatch.setattr(skill_registry, "MAX_SCAN_DEPTH", 3)
    entry = by_name(skill_registry.inventory(home))["deep"]
    assert entry["supporting_truncated"] is True
    assert entry["shareable"] is False


@pytest.mark.parametrize(
    "body, expected",
    [
        ("Follow these steps.\n", "frontmatter missing"),
        ("---\nname: mismatched\n---\nBody.\n", "differs from directory name"),
        ("---\ndescription: none\n---\nBody.\n", "no top-level name"),
        ("---\nname: unclosed\nBody.\n", "not closed"),
        ("---\nname unclosed-key\n---\nBody.\n", "malformed"),
    ],
)
def test_frontmatter_must_be_well_formed_and_match(home, body, expected):
    write_skill(roots(home)["shared"], "target", body=body)
    entry = by_name(skill_registry.inventory(home))["target"]
    assert entry["read_ok"] is True
    assert entry["shareable"] is False
    assert any(expected in reason for reason in entry["review_reasons"])
    reported = skill_registry.sync(home, name="target", source_root="shared", target="claude")
    assert reported["conflicts"][0]["code"] == "needs-review"


def test_cli_without_subcommand_defaults_to_inventory(home, capsys):
    write_skill(roots(home)["shared"], "ponytail")
    code = skill_registry.main(["--home", str(home)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["schema"] == skill_registry.SCHEMA
    assert by_name(payload)["ponytail"]["shareable"] is True


def test_cli_inventory_and_sync_exit_codes(home, capsys):
    write_skill(roots(home)["shared"], "ponytail")
    code = skill_registry.main(["--home", str(home), "inventory"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["schema"] == skill_registry.SCHEMA
    assert by_name(payload)["ponytail"]["shareable"] is True

    code = skill_registry.main(["--home", str(home), "sync", "--name", "ponytail",
                                "--source-root", "shared", "--target", "claude"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["actions"][0]["action"] == "would-link"
    assert not (roots(home)["claude"] / "ponytail").is_symlink()

    code = skill_registry.main(["--home", str(home), "sync", "--name", "nope",
                                "--source-root", "shared", "--target", "claude"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["conflicts"][0]["code"] == "source-missing"


def test_status_is_read_only_summary(home):
    write_skill(roots(home)["shared"], "ponytail")
    report = skill_registry.status(home)
    assert report["shareable"] == ["ponytail"]
    assert report["compatibility"] == {"instruction-only": 1}
    assert report["verified_compatibility"] is False
    assert report["roots"]["shared"]["skills"] == 1
    assert report["security_note"]


# --- repair round 1: hard links, short reads, widened secret names ---------


def test_hardlinked_nested_file_blocks_sharing(home, tmp_path):
    outside = tmp_path / "outside-notes.md"
    outside.write_text("OUTSIDE_MARKER_DO_NOT_LEAK", encoding="utf-8")
    skill = write_skill(roots(home)["shared"], "hardlink")
    (skill / "references").mkdir()
    os.link(outside, skill / "references" / "notes.md")
    assert os.stat(skill / "references" / "notes.md").st_nlink == 2

    entry = by_name(skill_registry.inventory(home))["hardlink"]
    assert entry["shareable"] is False
    assert "restricted" in entry["categories"]
    assert "references/notes.md" in entry["supporting"]
    assert any("hard-linked" in reason for reason in entry["review_reasons"])
    assert "OUTSIDE_MARKER_DO_NOT_LEAK" not in json.dumps(entry)

    reported = skill_registry.sync(home, name="hardlink", source_root="shared",
                                   target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert not os.path.lexists(roots(home)["claude"] / "hardlink")
    assert outside.read_text(encoding="utf-8") == "OUTSIDE_MARKER_DO_NOT_LEAK"


def test_hardlinked_skill_md_is_refused(home, tmp_path):
    skill = write_skill(roots(home)["shared"], "hard-md")
    outside = tmp_path / "hard-md-copy.md"
    os.link(skill / "SKILL.md", outside)

    text, error = skill_registry._read_skill_md(skill)
    assert text == ""
    assert error == "SKILL.md is hard-linked and is never trusted"

    entry = by_name(skill_registry.inventory(home))["hard-md"]
    assert entry["shareable"] is False
    assert any("hard-linked" in reason for reason in entry["review_reasons"])


def test_short_read_is_refused(home, monkeypatch):
    write_skill(roots(home)["shared"], "shorty")
    real_fstat = os.fstat

    def inflated_fstat(fd):
        info = real_fstat(fd)
        return os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink,
                               info.st_uid, info.st_gid, info.st_size + 10,
                               info.st_atime, info.st_mtime, info.st_ctime))

    monkeypatch.setattr(skill_registry.os, "fstat", inflated_fstat)
    entry = by_name(skill_registry.inventory(home))["shorty"]
    assert entry["read_ok"] is False
    assert entry["declared_name"] is None
    assert entry["compatibility"] == "unknown"
    assert entry["shareable"] is False
    assert any("changed size while reading" in reason for reason in entry["review_reasons"])

    reported = skill_registry.sync(home, name="shorty", source_root="shared",
                                   target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert not os.path.lexists(roots(home)["claude"] / "shorty")


def test_nested_fifo_blocks_sharing(home):
    skill = write_skill(roots(home)["shared"], "nested-fifo")
    (skill / "references").mkdir()
    os.mkfifo(skill / "references" / "pipe")

    entry = by_name(skill_registry.inventory(home))["nested-fifo"]
    assert entry["shareable"] is False
    assert "restricted" in entry["categories"]
    assert any("non-regular" in reason for reason in entry["review_reasons"])

    reported = skill_registry.sync(home, name="nested-fifo", source_root="shared",
                                   target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert not os.path.lexists(roots(home)["claude"] / "nested-fifo")


def test_regular_file_at_target_is_reported_and_untouched(home):
    write_skill(roots(home)["shared"], "ponytail")
    target = roots(home)["claude"] / "ponytail"
    target.write_text("keep me", encoding="utf-8")

    reported = skill_registry.sync(home, name="ponytail", source_root="shared",
                                   target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "target-exists"
    assert reported["conflicts"][0]["existing_target"] is None
    assert target.is_file() and not target.is_symlink()
    assert target.read_text(encoding="utf-8") == "keep me"


def test_dry_run_does_not_create_missing_target_root(home):
    write_skill(roots(home)["shared"], "ponytail")
    assert not (home / ".gemini").exists()

    report = skill_registry.sync(home, name="ponytail", source_root="shared", target="gemini")
    assert report["conflicts"] == []
    assert report["actions"][0]["action"] == "would-link"
    assert report["actions"][0]["applied"] is False
    assert not (home / ".gemini").exists()
    assert not os.path.lexists(home / ".gemini" / "ponytail")


@pytest.mark.parametrize("secret", [
    "prod.env", ".pgpass", ".git-credentials",
    "service-account-prod.json", "my-credentials.json",
])
def test_widened_secret_filenames_block_sharing(home, secret):
    write_skill(roots(home)["shared"], "secrets",
                extra={f"references/{secret}": "SECRET_MARKER_DO_NOT_LEAK=1"})

    entry = by_name(skill_registry.inventory(home))["secrets"]
    assert "restricted" in entry["categories"]
    assert entry["shareable"] is False
    assert f"references/{secret}" in entry["supporting"]

    reported = skill_registry.sync(home, name="secrets", source_root="shared",
                                   target="claude", apply=True)
    assert reported["actions"] == []
    assert reported["conflicts"][0]["code"] == "needs-review"
    assert "SECRET_MARKER_DO_NOT_LEAK" not in json.dumps(reported)
    assert not os.path.lexists(roots(home)["claude"] / "secrets")


def test_inspect_rejects_traversal_name(home, capsys):
    write_skill(roots(home)["shared"], "ponytail")
    code = skill_registry.main(["--home", str(home), "inspect",
                                "--name", "../x", "--source-root", "shared"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["conflicts"][0]["code"] == "invalid-name"
    assert payload["conflicts"][0]["name"] == "../x"


def test_refused_inspect_exits_nonzero(home, capsys):
    skill = write_skill(roots(home)["shared"], "refused-inspect")
    os.symlink(home / ".agents", skill / "escape")

    code = skill_registry.main(["--home", str(home), "inspect",
                                "--name", "refused-inspect", "--source-root", "shared"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["skill"]["shareable"] is False
    assert payload["conflicts"][0]["code"] == "needs-review"

    write_skill(roots(home)["shared"], "ok-inspect")
    code = skill_registry.main(["--home", str(home), "inspect",
                                "--name", "ok-inspect", "--source-root", "shared"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["skill"]["shareable"] is True
    assert "conflicts" not in payload



# ---------------------------------------------------------------------------
# Workflow entry (scripts/skills-entry.py)
# ---------------------------------------------------------------------------

SKILLS_ENTRY_PATH = Path(__file__).resolve().parents[2] / "scripts" / "skills-entry.py"
_se_spec = importlib.util.spec_from_file_location("skills_entry", SKILLS_ENTRY_PATH)
skills_entry = importlib.util.module_from_spec(_se_spec)
_se_spec.loader.exec_module(skills_entry)


def _home_with_codex_skill(tmp_path, *, skill: bool = True) -> Path:
    home_dir = tmp_path / "home"
    (home_dir / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
    (home_dir / ".codex" / "skills").mkdir(parents=True, exist_ok=True)
    if skill:
        write_skill((home_dir / ".codex" / "skills"), "ponytail")
    return home_dir


def test_skills_entry_dry_run_writes_nothing(capsys, tmp_path):
    home = _home_with_codex_skill(tmp_path)
    shared_link = home / ".agents" / "skills" / "ponytail"
    code = skills_entry.main(["--home", str(home)])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 0
    assert payload["apply"] is False
    assert len(payload["results"]) == 1
    assert not os.path.lexists(shared_link)


def test_skills_entry_apply_creates_symlink(capsys, tmp_path):
    home = _home_with_codex_skill(tmp_path)
    shared_link = home / ".agents" / "skills" / "ponytail"
    source = home / ".codex" / "skills" / "ponytail"
    code = skills_entry.main(["--home", str(home), "--apply"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 0
    assert payload["apply"] is True
    assert shared_link.is_symlink()
    assert os.path.realpath(shared_link) == os.path.realpath(source)


def test_skills_entry_second_apply_idempotent(capsys, tmp_path):
    home = _home_with_codex_skill(tmp_path)
    shared_link = home / ".agents" / "skills" / "ponytail"
    skills_entry.main(["--home", str(home), "--apply"])
    capsys.readouterr()
    first_target = os.readlink(shared_link)
    code = skills_entry.main(["--home", str(home), "--apply"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 0
    assert os.readlink(shared_link) == first_target
    assert payload["results"][0]["actions"][0]["action"] == "already-linked"


def test_skills_entry_existing_regular_dir_target_untouched(capsys, tmp_path):
    home = _home_with_codex_skill(tmp_path)
    shared_link = home / ".agents" / "skills" / "ponytail"
    shared_link.mkdir(parents=True)
    (shared_link / "marker.txt").write_text("keep", encoding="utf-8")
    code = skills_entry.main(["--home", str(home), "--apply"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1
    assert shared_link.is_dir() and not shared_link.is_symlink()
    assert (shared_link / "marker.txt").read_text() == "keep"
    assert payload["results"][0]["conflicts"]


def test_skills_entry_source_missing_exits_one(capsys, tmp_path):
    home = _home_with_codex_skill(tmp_path, skill=False)
    code = skills_entry.main(["--home", str(home)])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert code == 1
    assert payload["results"][0]["conflicts"]


def test_skills_entry_allowlist_known_roots(tmp_path):
    roots = skill_registry.skill_roots(tmp_path / "home")
    known = set(roots)
    for entry in skills_entry.ALLOWLIST:
        assert entry["source_root"] in known
        assert entry["target"] in known

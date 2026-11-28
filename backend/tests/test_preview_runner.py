"""Runner regressions use temporary databases and fake Codex responses only."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from threading import Event

import pytest
from sqlmodel import Session

from internship_agent import ai, documents
from internship_agent.db import utcnow
from internship_agent.models import Document, ProfileFact


@pytest.fixture
def runner(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / "scripts/preview_documents.py"
    spec = importlib.util.spec_from_file_location("preview_runner_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "PREVIEW", tmp_path / "preview")
    config = tmp_path / "config"
    config.mkdir()
    (config / "ai.toml").write_text('providers=["codex_cli"]\n[models]\ncodex_cli="test-only"\n')
    monkeypatch.setattr(ai, "MODELS", ai.MODELS.copy())
    monkeypatch.setattr(ai, "COOLDOWNS", {})
    monkeypatch.setattr(ai, "_sleep", lambda seconds: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("Real model calls are forbidden in runner tests")

    monkeypatch.setattr(ai, "codex_cli", forbidden)
    monkeypatch.setattr(ai, "claude_cli", forbidden)
    monkeypatch.setattr(ai, "PROVIDERS", {"codex_cli": forbidden, "claude_cli": forbidden})

    def seed(engine):
        with Session(engine) as session:
            session.add(ProfileFact(id=1, kind="skill", text="Python", confirmed_at=utcnow()))
            session.commit()
        return 1

    monkeypatch.setattr(module, "copy_confirmed", seed)

    def pdf(source, target, **kwargs):
        Path(target).write_bytes(b"%PDF-1.4\nrunner-test")
        return target

    monkeypatch.setattr(documents.rendering, "convert_pdf", pdf)
    monkeypatch.setattr(module.sys, "argv", [str(path), "--limit", "1", "--call-timeout", "7"])
    return module


def responses(*, supported=True):
    claim = {"text": "Python", "source_fact_ids": [1]}
    return [
        {"sections": [{"kind": "skills", "items": [claim]}]},
        {"decisions": [{"claim_id": "skills:0", "supported": supported, "reason": "Evidence checked"}]},
        {"paragraphs": [claim]},
        {"decisions": [{"claim_id": "paragraph:0", "supported": supported, "reason": "Evidence checked"}]},
    ]


def read_report(runner):
    return json.loads((runner.PREVIEW / "report.json").read_text())


def test_success_checkpoints_cv_before_letter_and_honors_model_timeout(runner, monkeypatch, capsys):
    fake = ai.FakeProvider(responses())
    observed = []

    def provider(*args, **kwargs):
        report = read_report(runner)
        observed.append(report)
        assert kwargs["timeout"] == 7
        assert kwargs["model"] == "test-only"
        return fake(*args, **kwargs)

    monkeypatch.setattr(ai, "codex_cli", provider)
    assert runner.main() == 0
    report = read_report(runner)
    output = capsys.readouterr()
    assert json.loads(output.out) == report
    assert report["status"] == "finished" and not report["user_reviewed"]
    assert len(fake.calls) == 4
    assert observed[2]["roles"][0]["documents"][0]["status"] == "ready"
    assert observed[2]["roles"][0]["documents"][1]["status"] == "generating"
    assert all(doc["judge_recorded"] and doc["factcheck_passed"]
               for doc in report["roles"][0]["documents"])
    assert "document" in output.err and "role_finished" in output.err
    assert (runner.PREVIEW / "report.json").stat().st_mode & 0o777 == 0o600
    assert not list(runner.PREVIEW.glob(".report-*"))


def test_timeout_retries_remain_bounded_and_queue_without_leaking_inputs(runner, monkeypatch, capsys):
    fake = ai.FakeProvider([ai.ProviderError("timed out: PRIVATE-PROMPT-TEXT") for _ in range(6)])
    monkeypatch.setattr(ai, "codex_cli", fake)
    assert runner.main() == 1
    report = read_report(runner)
    docs = report["roles"][0]["documents"]
    assert [doc["status"] for doc in docs] == ["queued", "queued"]
    assert all(doc["id"] and doc["task_id"] and doc["database_status"] == "draft" for doc in docs)
    assert len(fake.calls) == 6 and all(call["timeout"] == 7 for call in fake.calls)
    assert all(call["error"]["category"] == "timeout" for doc in docs for call in doc["calls"])
    output = capsys.readouterr()
    assert "PRIVATE-PROMPT-TEXT" not in output.out + output.err + json.dumps(report)
    assert report["status"] == "incomplete"


def test_negative_judge_stays_review_blocked(runner, monkeypatch):
    monkeypatch.setattr(ai, "codex_cli", ai.FakeProvider(responses(supported=False)))
    assert runner.main() == 1
    docs = read_report(runner)["roles"][0]["documents"]
    assert all(doc["status"] == "needs_review" and doc["judge_recorded"] for doc in docs)
    assert all(not doc["factcheck_passed"] and not doc["pdf_path"] for doc in docs)
    assert all(doc["issues"] == [{"claim_id": claim, "reason": "Evidence checked"}]
               for doc, claim in zip(docs, ["skills:0", "paragraph:0"]))


def test_unexpected_letter_failure_preserves_completed_cv(runner, monkeypatch):
    monkeypatch.setattr(ai, "codex_cli", ai.FakeProvider(
        responses()[:2] + [RuntimeError("PRIVATE-INPUT")]))
    assert runner.main() == 1
    report = read_report(runner)
    cv, letter = report["roles"][0]["documents"]
    assert cv["status"] == "ready" and cv["pdf_path"]
    assert letter["status"] == "error" and letter["id"]
    assert letter["database_status"] == "draft"
    assert letter["error"]["type"] == "RuntimeError"
    assert "PRIVATE-INPUT" not in json.dumps(report)


def test_failure_before_new_document_never_reports_previous_ready_version(runner, engine, make_job, monkeypatch):
    job = make_job()
    with Session(engine) as session:
        session.add_all([Document(job_id=job.id, kind=kind, version=1, status="ready",
                                 pdf_path="old.pdf", docx_path="old.docx") for kind in runner.KINDS])
        session.commit()

    def fail(*args, **kwargs):
        raise documents.DocumentError("Evaluate the job before generating documents")

    monkeypatch.setattr(documents, "generate_document", fail)
    result = runner.generate_role(engine, job.id)
    assert all(doc["status"] == "error" and doc["id"] is None
               and doc["pdf_path"] is None for doc in result["documents"])


def ready_role(job_id):
    return {"job_id": job_id, "status": "finished", "documents": [
        {"kind": kind, "status": "ready", "docx_path": "test.docx", "pdf_path": "test.pdf",
         "factcheck_passed": True, "judge_recorded": True}
        for kind in ("cv", "cover_letter")]}


def test_later_role_is_checkpointed_while_first_role_waits(runner, monkeypatch):
    released = Event()
    observed = []
    original = runner.ProgressReport.checkpoint

    def checkpoint(self, event="progress", **kwargs):
        original(self, event, **kwargs)
        if event == "role_finished" and kwargs["job_id"] == 2:
            observed.append(read_report(runner))
            released.set()

    def role(engine, job_id, **kwargs):
        if job_id == 1:
            assert released.wait(5), "Runner waited for the first role before checkpointing the second"
        return ready_role(job_id)

    monkeypatch.setattr(runner.ProgressReport, "checkpoint", checkpoint)
    monkeypatch.setattr(runner, "generate_role", role)
    monkeypatch.setattr(runner.sys, "argv", ["preview", "--limit", "2", "--max-workers", "2"])
    assert runner.main() == 0
    assert observed[0]["roles"][0]["status"] == "pending"
    assert observed[0]["roles"][1]["status"] == "finished"


def test_heartbeat_writes_during_a_silent_call(runner, monkeypatch, capsys):
    released = Event()
    original = runner.ProgressReport.checkpoint

    def checkpoint(self, event="progress", **kwargs):
        original(self, event, **kwargs)
        if event == "heartbeat":
            assert read_report(runner)["status"] == "running"
            released.set()

    def role(engine, job_id, **kwargs):
        assert released.wait(5)
        return ready_role(job_id)

    monkeypatch.setattr(runner.ProgressReport, "checkpoint", checkpoint)
    monkeypatch.setattr(runner, "generate_role", role)
    monkeypatch.setattr(runner.sys, "argv", ["preview", "--limit", "1", "--progress-interval", "1"])
    assert runner.main() == 0
    assert "heartbeat" in capsys.readouterr().err


def test_failed_atomic_replace_retains_previous_valid_snapshot(runner, monkeypatch):
    runner.PREVIEW.mkdir()
    progress = runner.ProgressReport({"roles": [], "errors": [], "status": "starting"})
    progress.checkpoint()
    before = (runner.PREVIEW / "report.json").read_bytes()

    def fail(*args):
        raise OSError("test interruption")

    monkeypatch.setattr(runner.os, "replace", fail)
    with pytest.raises(OSError):
        progress.checkpoint(status="running")
    assert (runner.PREVIEW / "report.json").read_bytes() == before
    assert not list(runner.PREVIEW.glob(".report-*"))


@pytest.mark.parametrize("problem", ["empty", "one_doc", "duplicate", "pending", "no_judge", "no_pdf", "review", "error"])
def test_completion_requires_both_verified_exports(runner, problem):
    role = deepcopy(ready_role(1))
    report = {"roles": [role], "errors": []}
    assert runner.complete(report, 1)
    if problem == "empty":
        role["documents"] = []
    elif problem == "one_doc":
        role["documents"].pop()
    elif problem == "duplicate":
        role["documents"][1]["kind"] = "cv"
    elif problem == "pending":
        role["status"] = "pending"
    elif problem == "no_judge":
        role["documents"][0]["judge_recorded"] = False
    elif problem == "no_pdf":
        role["documents"][0]["pdf_path"] = None
    elif problem == "review":
        role["documents"][0]["status"] = "needs_review"
    else:
        report["errors"].append({"error": "test"})
    assert not runner.complete(report, 1)


@pytest.mark.parametrize("name", ["preview.db", "documents", "report.json"])
def test_symlink_destinations_fail_before_database_or_model_use(runner, name):
    runner.PREVIEW.mkdir()
    target = runner.ROOT / "untouched"
    target.write_text("original")
    (runner.PREVIEW / name).symlink_to(target)
    assert runner.main() == 1
    assert target.read_text() == "original"


def test_non_codex_configuration_fails_without_provider_calls(runner):
    (runner.ROOT / "config/ai.toml").write_text('providers=["claude_cli"]\n')
    assert runner.main() == 1
    assert read_report(runner)["status"] == "incomplete"
    assert not (runner.PREVIEW / "preview.db").exists()


@pytest.mark.parametrize("option,value", [("--call-timeout", "0"), ("--call-timeout", "181"),
                                          ("--progress-interval", "0"), ("--progress-interval", "61")])
def test_cli_rejects_unbounded_waits(runner, monkeypatch, option, value):
    monkeypatch.setattr(runner.sys, "argv", ["preview", option, value])
    with pytest.raises(SystemExit) as error:
        runner.main()
    assert error.value.code == 2
    assert not runner.PREVIEW.exists()


def test_report_omits_raw_missing_information(runner):
    doc = Document(id=1, job_id=1, kind="cv", status="needs_review", factcheck_json=json.dumps({
        "issues": [{"claim_id": "document", "reason": "Missing information requires review",
                    "missing": ["PRIVATE-CANDIDATE-DATA"]}]}))
    result = runner.document_result(doc, "cv")
    assert result["issues"] == [{"claim_id": "document", "reason": "Missing information requires review"}]
    assert "PRIVATE-CANDIDATE-DATA" not in json.dumps(result)

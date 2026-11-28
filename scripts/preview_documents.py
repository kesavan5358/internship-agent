#!/usr/bin/env python3
"""Generate synthetic previews: cd backend && uv run python ../scripts/preview_documents.py.

Only confirmed facts are read from the real database. All writes, matching,
queued tasks and document exports belong to the isolated phase5 preview.
Progress is atomically saved to data/previews/phase5/report.json after each
document/provider event, with periodic stderr heartbeats. Stdout is final JSON.
"""
import argparse
from copy import deepcopy
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Lock
import time
import tomllib

from sqlmodel import Session, create_engine, select

from internship_agent import ai, documents, matching
from internship_agent.db import init_db, make_engine
from internship_agent.dedup import add_job
from internship_agent.models import Document, Job, ProfileFact
from internship_agent.security import redact

ROOT = Path(__file__).resolve().parents[1]
PREVIEW = ROOT / "data/previews/phase5"
KINDS = ("cv", "cover_letter")
ROLES = (
    ("SOC Analyst Intern", "SOC", "Dubai, UAE",
     "Required: networking, Linux, cybersecurity fundamentals.\n"
     "Preferred: Python, Wireshark, SIEM alert triage.\n"
     "Mentoring and supervised training in incident response and SIEM workflows."),
    ("Penetration Testing Intern", "Security Lab", "Abu Dhabi, UAE",
     "Required: networking, Linux, cybersecurity fundamentals.\n"
     "Preferred: Nmap, Burp Suite, penetration testing, Python.\n"
     "Mentoring and structured learning in authorized lab testing and report writing."),
    ("GRC / IT Risk Intern", "Risk Lab", "Sharjah, UAE",
     "Required: cybersecurity fundamentals, documentation and analytical thinking.\n"
     "Preferred: IT risk assessment, ISO 27001, control mapping.\n"
     "Mentoring and supervised training in risk registers and evidence collection."),
)


def bounded(value):
    number = int(value)
    if not 1 <= number <= 3:
        raise argparse.ArgumentTypeError("must be between 1 and 3")
    return number


def call_timeout(value):
    number = int(value)
    if not 1 <= number <= 180:
        raise argparse.ArgumentTypeError("must be between 1 and 180 seconds")
    return number


def progress_interval(value):
    number = int(value)
    if not 1 <= number <= 60:
        raise argparse.ArgumentTypeError("must be between 1 and 60 seconds")
    return number


def error_summary(error):
    """Never copy provider stderr, validation inputs or prompts into the report."""
    message = str(error).lower()
    category = (
        "timeout" if "timed out" in message or "timeout" in message else
        "invalid_schema" if "schema" in message else
        "quota" if getattr(error, "limit", False) else
        "provider_error" if isinstance(error, ai.ProviderError) else
        "runner_error"
    )
    return {"type": type(error).__name__, "category": category}


class ProgressReport:
    """One atomic private JSON snapshot, plus prompt-free stderr progress."""

    def __init__(self, data):
        self.data = data
        self.path = PREVIEW / "report.json"
        self.lock = Lock()
        self.started = time.monotonic()

    def checkpoint(self, event="progress", *, job_id=None, document=None, **updates):
        with self.lock:
            self.data.update(updates)
            if document is not None:
                role = next(role for role in self.data["roles"] if role["job_id"] == job_id)
                role["status"] = "running"
                target = next(doc for doc in role["documents"] if doc["kind"] == document["kind"])
                target.update(deepcopy(document))
            self.data["elapsed_seconds"] = round(time.monotonic() - self.started, 1)
            self.data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            # A crash leaves either the previous complete snapshot or this one.
            descriptor, temporary = tempfile.mkstemp(prefix=".report-", dir=PREVIEW)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(self.data, stream, indent=2, ensure_ascii=False)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
                directory = os.open(PREVIEW, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            detail = f" job_id={job_id}" if job_id is not None else ""
            if document is not None:
                detail += f" kind={document['kind']} status={document.get('status', 'running')}"
            print(f"preview {event}{detail} elapsed={self.data['elapsed_seconds']}s report={self.path}",
                  file=sys.stderr, flush=True)


def complete(report, limit):
    return (not report["errors"] and len(report["roles"]) == limit and all(
        role.get("status") == "finished"
        and len(role["documents"]) == len(KINDS)
        and {doc["kind"] for doc in role["documents"]} == set(KINDS)
        and all(doc["status"] == "ready" and doc["docx_path"] and doc["pdf_path"]
                and doc.get("factcheck_passed") and doc.get("judge_recorded")
                for doc in role["documents"])
        for role in report["roles"]
    ))


def copy_confirmed(engine):
    source = ROOT / "data/app.db"
    # Do not use make_engine here: its WAL pragma would write to the source.
    def connect():
        connection = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        connection.execute("PRAGMA query_only=ON")
        return connection

    reader = create_engine("sqlite://", creator=connect)
    try:
        with Session(reader) as session:
            rows = [fact.model_dump() for fact in session.exec(
                select(ProfileFact).where(ProfileFact.confirmed_at.is_not(None))
                .order_by(ProfileFact.id)
            ).all()]
    finally:
        reader.dispose()
    if not any(row["kind"] != "contact" for row in rows):
        raise ValueError("No confirmed candidate evidence available; confirm facts separately")
    with Session(engine) as session:
        existing = session.exec(select(ProfileFact).order_by(ProfileFact.id)).all()
        if existing:
            if [fact.model_dump() for fact in existing] != rows:
                raise ValueError("Preview facts differ from source; use a fresh phase5 preview directory")
        else:
            session.add_all([ProfileFact(**row) for row in rows])
            session.commit()
    return len(rows)


def document_result(doc, kind, error=None, task_id=None):
    meta = json.loads(doc.factcheck_json or "{}") if doc else {}
    result = {
        "kind": kind, "id": doc.id if doc else None,
        "version": doc.version if doc else None,
        "status": doc.status if doc else "error",
        "docx_path": None, "pdf_path": None,
        # Missing-information lists and judgment inputs can contain candidate data.
        "issues": [{"claim_id": issue.get("claim_id", "document"),
                    "reason": redact(issue.get("reason", "Review required"))}
                   for issue in meta.get("issues", [])],
        "factcheck_passed": bool(meta.get("passed")),
        "judge_recorded": "judge" in meta,
    }
    if doc and doc.status == "ready":
        for fmt in ("docx", "pdf"):
            relative = getattr(doc, fmt + "_path")
            if relative:
                result[fmt + "_path"] = str(PREVIEW / "documents" / relative)
    if error:
        result["error"] = error_summary(error)
        if not isinstance(error, ai.AIQueued):
            result["database_status"] = doc.status if doc else None
            result["status"] = "error"
            result["docx_path"] = result["pdf_path"] = None
            result["issues"].append({"claim_id": "document", "reason": (
                redact(str(error)) if isinstance(error, documents.DocumentError) else
                "Document attempt failed; inspect the isolated preview database"
            )})
    if task_id is not None:
        result["status"] = "queued"
        result["task_id"] = task_id
        result["database_status"] = doc.status if doc else None
    return result


def generate_role(engine, job_id, *, timeout=180, progress=None):
    def publish(document):
        if progress is not None:
            progress.checkpoint("document", job_id=job_id, document=document)

    with Session(engine) as session:
        job = session.get(Job, job_id)
        result = {"job_id": job.id, "title": job.title, "company": job.company,
                  "synthetic": True, "documents": []}
        for kind in KINDS:
            calls = []

            def provider(system, prompt, schema, *, model, effort, timeout):
                # Use the adapter's subprocess timeout, never a Future timeout:
                # timing out a Future would leave its model subprocess running.
                bounded_timeout = min(timeout, provider_timeout)
                call = {"task": schema.get("title"), "status": "running",
                        "timeout_seconds": bounded_timeout}
                calls.append(call)
                publish({"kind": kind, "status": "generating", "calls": calls})
                started = time.monotonic()
                try:
                    output = ai.codex_cli(system, prompt, schema, model=model,
                                          effort=effort, timeout=bounded_timeout)
                except Exception as exc:
                    call.update(status="error", error=error_summary(exc))
                    raise
                else:
                    call["status"] = "returned"
                    return output
                finally:
                    call["duration_ms"] = int((time.monotonic() - started) * 1000)
                    publish({"kind": kind, "calls": calls})

            provider_timeout = timeout
            publish({"kind": kind, "status": "generating", "calls": calls})
            error = None
            task_id = None
            previous = session.exec(select(Document).where(
                Document.job_id == job_id, Document.kind == kind,
            ).order_by(Document.version.desc())).first()
            previous_version = previous.version if previous else 0
            try:
                doc = documents.generate_document(
                    session, job, kind, PREVIEW / "documents", providers={"codex_cli": provider},
                )
            except Exception as exc:
                error = exc
                task_id = exc.task_id if isinstance(exc, ai.AIQueued) else None
                session.rollback()
                doc = session.exec(select(Document).where(
                    Document.job_id == job_id, Document.kind == kind,
                    Document.version > previous_version,
                ).order_by(Document.version.desc())).first()
            item = document_result(doc, kind, error, task_id)
            item["calls"] = calls
            result["documents"].append(item)
            publish(item)
        result["status"] = "finished"
        return result


def main():
    parser = argparse.ArgumentParser(description=(
        "Generate clearly synthetic paid UAE CV/letter previews using Codex only; "
        "each document requires generation and a mandatory judge. No applications are submitted."
    ))
    parser.add_argument("--limit", type=bounded, default=3, help="Sample roles, 1..3 (default: 3)")
    parser.add_argument("--max-workers", type=bounded, default=1,
                        help="Concurrent roles with separate sessions, 1..3 (default: 1)")
    parser.add_argument("--call-timeout", type=call_timeout, default=180,
                        help="Codex subprocess timeout cap per attempt, 1..180 seconds (default: 180)")
    parser.add_argument("--progress-interval", type=progress_interval, default=15,
                        help="Heartbeat interval, 1..60 seconds (default: 15)")
    args = parser.parse_args()
    report = {"synthetic": True, "provider": "codex_cli", "user_reviewed": False,
              "database": str(PREVIEW / "preview.db"), "roles": [], "errors": [],
              "status": "starting", "call_timeout_seconds": args.call_timeout,
              "pid": os.getpid(),
              "max_attempts_per_stage": ai.MAX_ATTEMPTS,
              "report_path": str(PREVIEW / "report.json")}
    engine = None
    progress = None
    try:
        PREVIEW.mkdir(parents=True, mode=0o700, exist_ok=True)
        # Reject symlink redirection into the real database or another artifact tree.
        if PREVIEW.resolve() != PREVIEW or any(
            (PREVIEW / name).is_symlink() for name in ("preview.db", "documents", "report.json")
        ):
            raise ValueError("Preview paths must not contain symlinks")
        progress = ProgressReport(report)
        progress.checkpoint("starting")
        # Load the selected Codex model even though the provider mapping is explicit.
        # Refuse config drift into other providers rather than silently falling back.
        with (ROOT / "config/ai.toml").open("rb") as handle:
            config = tomllib.load(handle)
        if config.get("providers") != ["codex_cli"]:
            raise ValueError("Preview requires Codex-only provider configuration")
        model = config.get("models", {}).get("codex_cli", ai.MODELS["codex_cli"])
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Preview requires a nonempty Codex model")
        ai.MODELS["codex_cli"] = model
        progress.checkpoint("initializing", model=model)
        engine = make_engine(f"sqlite:///{PREVIEW / 'preview.db'}")
        init_db(engine)
        report["confirmed_facts"] = copy_confirmed(engine)
        job_ids = []
        with Session(engine) as session:
            for index, (title, company, location, skills) in enumerate(ROLES[:args.limit], 1):
                job, _ = add_job(
                    session, title=title,
                    company=f"DEMONSTRATION {company} (not a real vacancy)",
                    location=location, source="sample", source_id=f"phase5-{index}",
                    apply_url=f"https://example.com/synthetic/phase5/{index}",
                    description=(
                        "CLEARLY SYNTHETIC SAMPLE — not a real vacancy. "
                        "For document previews only; no actual applications.\n"
                        "Paid internship in the UAE. All nationalities welcome. "
                        "Entry level; no prior professional experience required.\n" + skills
                    ),
                )
                matching.evaluate_job(session, job, explain=False,
                                      providers={})
                job_ids.append(job.id)
                report["roles"].append({"job_id": job.id, "title": job.title,
                    "company": job.company, "synthetic": True, "status": "pending",
                    "documents": [{"kind": kind, "id": None, "status": "pending",
                                   "docx_path": None, "pdf_path": None, "issues": []}
                                  for kind in KINDS]})
                progress.checkpoint("role_prepared", job_id=job.id)
        progress.checkpoint("running", status="running")
        with ThreadPoolExecutor(max_workers=args.max_workers) as pool:
            pending = {pool.submit(generate_role, engine, job_id,
                                   timeout=args.call_timeout, progress=progress): job_id
                       for job_id in job_ids}
            while pending:
                done, _ = wait(pending, timeout=args.progress_interval, return_when=FIRST_COMPLETED)
                for future in done:
                    job_id = pending.pop(future)
                    role = next(role for role in report["roles"] if role["job_id"] == job_id)
                    try:
                        result = future.result()
                    except Exception as error:
                        with progress.lock:
                            report["errors"].append({"job_id": job_id, "error": error_summary(error)})
                            role["status"] = "error"
                    else:
                        with progress.lock:
                            role.update(deepcopy(result))
                    progress.checkpoint("role_finished", job_id=job_id)
                if not done:
                    progress.checkpoint("heartbeat")
    except Exception as error:
        report["errors"].append({"error": error_summary(error)})
    finally:
        if engine is not None:
            engine.dispose()
    success = complete(report, args.limit)
    report["status"] = "finished" if success else "incomplete"
    if progress is not None:
        try:
            progress.checkpoint(report["status"])
        except OSError as error:
            report["errors"].append({"error": error_summary(error), "stage": "report_write"})
            report["status"] = "incomplete"
            success = False
    print(json.dumps(report, indent=2, ensure_ascii=False), flush=True)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())

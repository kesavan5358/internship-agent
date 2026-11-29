"""Automation cycle for unattended discovery, tailoring, preparation, and submit execution."""
import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime
import fcntl
import functools
import json
from pathlib import Path
from typing import Any, Callable

from sqlmodel import Session, select

from . import ai, application_preview, apply_runner, discovery, documents, matching, preparation, security
from .db import init_db, make_engine, utcnow
from .runtime import prepare_data_dir
from .models import AITask, Application, Document, Job, Match
from .settings import load_settings
from .tracker import Status, create_application


@dataclass
class CycleReport:
    started_at: str
    finished_at: str
    scanned: int = 0
    new_jobs: int = 0
    evaluated: int = 0
    eligible: int = 0
    docs_generated: int = 0
    docs_queued: int = 0
    docs_failed: int = 0
    prepared: int = 0
    prepare_blocked: int = 0
    submitted: int = 0
    needs_you: int = 0
    errors: list[str] = field(default_factory=list)


def _has_pending_document_task(session: Session, job_id: int, kind: str) -> bool:
    target_tasks = [documents.TASK_NAMES.get(kind), "factcheck_judge"]
    target_tasks = [t for t in target_tasks if t]
    pending_tasks = session.exec(
        select(AITask).where(
            AITask.status == "pending",
            AITask.task.in_(target_tasks),
        )
    ).all()
    for task in pending_tasks:
        try:
            input_data = json.loads(task.input_json or "{}")
            ctx = input_data.get("context", {})
            if ctx.get("job_id") == job_id and ctx.get("kind") in (kind, None):
                return True
            doc_id = ctx.get("document_id")
            if doc_id is not None:
                doc = session.get(Document, doc_id)
                if doc and doc.job_id == job_id and doc.kind == kind:
                    return True
        except (json.JSONDecodeError, TypeError, KeyError):
            continue
    return False


def sigterm_handler(signum, frame):
    apply_runner._stop.set()
    # Mid-submit we finish the current application, then stop.
    if not apply_runner.submit_in_progress.is_set():
        raise SystemExit(128 + signum)


def run_cycle(
    engine,
    *,
    root: Path,
    settings_path: Path,
    sources_path: Path,
    providers=None,
    fetcher_factory=discovery.Fetcher,
    prepare=preparation.prepare_application,
    runner=apply_runner.run_pending,
    max_new_docs: int = 5,
    now=utcnow,
) -> CycleReport:
    root = Path(root)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        root.chmod(0o700)
    except OSError:
        pass

    start_dt = now()
    start_str = start_dt.isoformat() if hasattr(start_dt, "isoformat") else str(start_dt)

    lock_path = root / ".autopilot.lock"
    lock_file = open(lock_path, "w")
    try:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            finish_dt = now()
            finish_str = finish_dt.isoformat() if hasattr(finish_dt, "isoformat") else str(finish_dt)
            return CycleReport(
                started_at=start_str,
                finished_at=finish_str,
                errors=["busy"],
            )

        settings = load_settings(settings_path)
        paused = getattr(getattr(settings, "application", None), "paused", False)

        errors: list[str] = []
        scanned = 0
        new_jobs = 0
        evaluated = 0
        eligible = 0
        docs_generated = 0
        docs_queued = 0
        docs_failed = 0
        prepared = 0
        prepare_blocked = 0
        submitted = 0
        needs_you = 0

        # Step 1: Discover
        try:
            sources = discovery.load_sources(sources_path)
            enabled_sources = [s for s in sources if s.enabled]
        except Exception as exc:
            errors.append(f"sources: {exc}")
            enabled_sources = []

        try:
            with discovery.discovery_lock(settings_path):
                fetcher_obj = fetcher_factory()
                fetcher_cm = fetcher_obj if hasattr(fetcher_obj, "__enter__") and hasattr(fetcher_obj, "__exit__") else None
                fetcher = fetcher_cm.__enter__() if fetcher_cm is not None else fetcher_obj
                try:
                    with Session(engine) as session:
                        for source in enabled_sources:
                            try:
                                scan_report = discovery.scan(session, [source], fetcher)
                                scanned += scan_report["created"] + scan_report["duplicates"]
                                new_jobs += scan_report["created"]
                                evaluation = discovery.evaluate_ids(session, scan_report["job_ids"] + scan_report["unscored_ids"], settings.matching)
                                evaluated += evaluation["evaluated"]
                                eligible += evaluation["eligible"]
                                errors.extend(f"{source.name}: {err.get('error', 'Discovery failed')}" for err in scan_report["errors"] + evaluation["errors"])
                            except Exception as src_exc:
                                session.rollback()
                                errors.append(f"{source.name}: {type(src_exc).__name__}")
                        security.audit(session, "system", "autopilot_discover", "autopilot",
                                       f"scanned={scanned}; new_jobs={new_jobs}; evaluated={evaluated}; eligible={eligible}")
                        session.commit()
                finally:
                    if fetcher_cm is not None:
                        fetcher_cm.__exit__(None, None, None)
                    elif hasattr(fetcher, "close"):
                        fetcher.close()
        except discovery.DiscoveryBusy:
            return CycleReport(started_at=start_str, finished_at=now().isoformat(), errors=["discovery busy"])

        # Step 2: Documents
        with Session(engine) as session:
            auto_min = getattr(getattr(settings, "application", None), "auto_min_score", 60.0)
            stmt = (
                select(Application, Match)
                .join(Match, Match.job_id == Application.job_id)
                .where(
                    Application.status.in_([Status.EVALUATED, Status.CV_PREPARED]),
                    Match.eligibility == "eligible",
                    Match.score >= auto_min,
                )
                .order_by(Match.score.desc())
            )
            candidates = session.exec(stmt).all()

            docs_attempted = 0
            for app, match_obj in candidates:
                if docs_attempted >= max_new_docs:
                    break
                job = session.get(Job, app.job_id)
                if job is None:
                    continue

                for kind in ("cv", "cover_letter"):
                    if docs_attempted >= max_new_docs:
                        break
                    existing_doc = session.exec(
                        select(Document)
                        .where(Document.job_id == job.id, Document.kind == kind)
                        .order_by(Document.version.desc())
                    ).first()
                    if existing_doc and existing_doc.status in ("ready", "draft", "checking"):
                        continue

                    if _has_pending_document_task(session, job.id, kind):
                        continue

                    docs_attempted += 1
                    try:
                        doc = documents.generate_document(session, job, kind, root, providers=providers)
                        if doc and doc.status == "ready":
                            docs_generated += 1
                        elif doc and doc.status in ("needs_review", "failed"):
                            docs_failed += 1
                            errors.append(f"document_{kind}:{job.id}: {doc.status}")
                    except ai.AIQueued:
                        docs_queued += 1
                    except (documents.DocumentError, ai.ProviderError) as exc:
                        docs_failed += 1
                        errors.append(f"document_{kind}:{job.id}: {exc}")
                    except Exception as exc:
                        docs_failed += 1
                        errors.append(f"document_{kind}:{job.id}: {exc}")

            security.audit(
                session,
                "system",
                "autopilot_documents",
                "autopilot",
                f"docs_generated={docs_generated}; docs_queued={docs_queued}; docs_failed={docs_failed}",
            )
            session.commit()

        # Step 3: Prepare
        with Session(engine) as session:
            ready_apps = session.exec(
                select(Application)
                .where(Application.status == Status.READY_FOR_REVIEW)
                .order_by(Application.id)
            ).all()

            enabled_adapters = getattr(getattr(settings, "application", None), "enabled_adapters", None)

            for app in ready_apps:
                prev = application_preview.latest_preview(session, app.id)
                if prev is None:
                    try:
                        try:
                            p = prepare(session, app, root=root, providers=providers, enabled_adapters=enabled_adapters)
                        except TypeError:
                            p = prepare(session, app, root=root, providers=providers)
                        prepared += 1
                        if p and p.blocker:
                            prepare_blocked += 1
                    except application_preview.PreviewError as exc:
                        errors.append(f"prepare:{app.id}: {exc}")
                    except Exception as exc:
                        errors.append(f"prepare:{app.id}: {exc}")

            security.audit(
                session,
                "system",
                "autopilot_prepare",
                "autopilot",
                f"prepared={prepared}; prepare_blocked={prepare_blocked}",
            )
            session.commit()

        # Step 4: Submit
        if not paused:
            try:
                run_results = runner(engine, root=root, settings_path=settings_path)
                for res in (run_results or []):
                    outcome = getattr(res, "outcome", None)
                    if outcome == "submitted":
                        submitted += 1
                    elif outcome == "needs_you":
                        needs_you += 1
            except apply_runner.RunnerBusy:
                errors.append("runner busy")
            except Exception as exc:
                errors.append(f"runner: {exc}")

        with Session(engine) as session:
            security.audit(
                session,
                "system",
                "autopilot_submit",
                "autopilot",
                f"submitted={submitted}; needs_you={needs_you}; paused={paused}",
            )
            session.commit()

        finish_dt = now()
        finish_str = finish_dt.isoformat() if hasattr(finish_dt, "isoformat") else str(finish_dt)

        report = CycleReport(
            started_at=start_str,
            finished_at=finish_str,
            scanned=scanned,
            new_jobs=new_jobs,
            evaluated=evaluated,
            eligible=eligible,
            docs_generated=docs_generated,
            docs_queued=docs_queued,
            docs_failed=docs_failed,
            prepared=prepared,
            prepare_blocked=prepare_blocked,
            submitted=submitted,
            needs_you=needs_you,
            errors=errors,
        )

        autopilot_dir = root / "autopilot"
        autopilot_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            autopilot_dir.chmod(0o700)
        except OSError:
            pass

        ts = int(start_dt.timestamp()) if hasattr(start_dt, "timestamp") else int(datetime.now().timestamp())
        report_file = autopilot_dir / f"{ts}.json"
        report_file.write_text(json.dumps(asdict(report), indent=2, ensure_ascii=False) + "\n")
        try:
            report_file.chmod(0o600)
        except OSError:
            pass

        return report
    finally:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
        except Exception:
            pass
        lock_file.close()


def main(args=None):
    parser = argparse.ArgumentParser(description="Internship agent autopilot cycle")
    parser.add_argument("--once", action="store_true", default=True, help="Run one cycle (default)")
    parser.parse_args(args)

    repo_root = Path(__file__).resolve().parents[3]
    data = prepare_data_dir(repo_root / "data")
    engine = make_engine(f"sqlite:///{data / 'app.db'}")
    init_db(engine)

    root = data / "documents"
    settings_path = data / "settings.json"
    sources_path = repo_root / "config" / "sources.toml"

    report = run_cycle(
        engine,
        root=root,
        settings_path=settings_path,
        sources_path=sources_path,
        providers=None,
        runner=functools.partial(
            apply_runner.run_pending,
            stop=apply_runner._stop,
            sleep=apply_runner._stop.wait,
        ),
    )
    print(json.dumps(asdict(report), separators=(",", ":"), ensure_ascii=False))


if __name__ == "__main__":
    main()

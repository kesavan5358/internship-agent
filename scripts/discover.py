#!/usr/bin/env python3
"""Run from backend/: uv run python ../scripts/discover.py [--source NAME]."""
import argparse
import json
from pathlib import Path

from sqlmodel import Session, select

from internship_agent import discovery, matching
from internship_agent.db import init_db, make_engine
from internship_agent.runtime import prepare_data_dir
from internship_agent.models import Application, Job
from internship_agent.tracker import create_application

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="Discover public ATS listings and compute profile fit")
    parser.add_argument("--source", action="append", default=[], help="Configured source name; repeatable")
    parser.add_argument("--verify-only", action="store_true", help="Check source reads without touching candidate data")
    parser.add_argument("--report", type=Path, help="Optional JSON report path")
    parser.add_argument("--record-fixtures", type=Path, help="In verify mode, save two raw postings per supported board for regression tests")
    args = parser.parse_args()
    sources = discovery.load_sources(ROOT / "config/sources.toml")
    if args.source:
        unknown = set(args.source) - {s.name for s in sources}
        if unknown:
            parser.error("Unknown source name: " + ", ".join(sorted(unknown)))
        sources = [s for s in sources if s.name in args.source]
    if args.verify_only:
        report = {"sources": [], "errors": []}
        with discovery.Fetcher() as fetcher:
            for source in sources:
                if not source.enabled:
                    continue
                try:
                    if args.record_fixtures:
                        original = fetcher.get_json
                        def record(url, _original=original, _source=source):
                            payload = _original(url)
                            if isinstance(payload, list):
                                sample = payload[:2]
                            elif isinstance(payload, dict) and isinstance(payload.get("jobs"), list):
                                sample = {"jobs": payload["jobs"][:2]}
                            else:
                                return payload
                            args.record_fixtures.mkdir(parents=True, exist_ok=True)
                            (args.record_fixtures / f"{_source.provider}-{_source.token}.json").write_text(json.dumps(sample, ensure_ascii=False, indent=2) + "\n")
                            return payload
                        fetcher.get_json = record
                    try:
                        jobs = list(discovery.iter_source(source, fetcher))
                    finally:
                        if args.record_fixtures:
                            fetcher.get_json = original
                    report["sources"].append({"name": source.name, "provider": source.provider, "fetched": len(jobs)})
                except discovery.DiscoveryError as error:
                    report["errors"].append({"source": source.name, "error": str(error)})
            report["errors"].extend(fetcher.errors)
    else:
        data = prepare_data_dir(ROOT / "data")
        engine = make_engine(f"sqlite:///{data / 'app.db'}")
        init_db(engine)
        with Session(engine) as session, discovery.Fetcher() as fetcher:
            report = discovery.scan(session, sources, fetcher)
            report["qualified"] = 0
            report["review"] = 0
            for job_id in report.get("job_ids", []):
                job = session.get(Job, job_id)
                if not session.exec(select(Application).where(Application.job_id == job_id)).first():
                    create_application(session, job)
                match = matching.evaluate_job(session, job)
                if not job.filtered_reason:
                    report["qualified"] += 1
                    if "review" in match.eligibility.lower():
                        report["review"] += 1
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in report.items() if k != "job_ids"}, ensure_ascii=False, indent=2))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n")
    return 0 if not report.get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(main())

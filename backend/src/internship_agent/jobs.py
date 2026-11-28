"""Authenticated discovery and matching API. Intake never fetches user-supplied URLs."""
import json
import hashlib
import time
import uuid
import tomllib
from copy import deepcopy
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError
from sqlalchemy import case, func
from sqlmodel import select

from . import ai, discovery, matching, security
from .dedup import add_job
from .models import AITask, Application, Job, Match, ProfileFact
from .profile import SessionDep, confirmed_facts
from .tracker import create_application
from .settings import load_settings

router = APIRouter(prefix="/api")
SOURCE_CONFIG = Path(__file__).resolve().parents[3] / "config" / "sources.toml"


class Intake(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=1, max_length=300)
    location: str = Field(min_length=1, max_length=300)
    apply_url: HttpUrl
    description: str = Field(min_length=1, max_length=100_000)
    source: str = Field(default="manual", max_length=80)
    remote: bool = False


class Evaluation(BaseModel):
    settings: matching.Settings | None = None
    explain: bool = False


def job_json(session, job):
    match = session.get(Match, job.id)
    app = session.exec(select(Application).where(Application.job_id == job.id)).first()
    result = job.model_dump(mode="json")
    result["status"] = app.status if app else "Discovered"
    result["match"] = match.model_dump(mode="json") if match else None
    if match:
        for field in ("breakdown", "matched", "missing", "projects"):
            result["match"][field] = json.loads(getattr(match, field + "_json"))
    return result


@router.post("/jobs")
def intake(body: Intake, request: Request, session: SessionDep):
    fields = body.model_dump()
    fields["apply_url"] = str(body.apply_url)
    for key in ("company", "title", "location"):
        fields[key] = fields[key].strip()
        if not fields[key]:
            raise HTTPException(422, f"{key} must not be blank")
    settings = load_settings(request.app.state.settings_path).matching
    job, created = add_job(session, **fields)
    if created:
        create_application(session, job)
        matching.evaluate_job(session, job, settings=settings)
        security.audit(session, "user", "intake_job", f"job:{job.id}")
        session.commit()
    return JSONResponse(jsonable_encoder({"created": created, "job": job_json(session, job)}), status_code=201 if created else 200)


@router.get("/jobs")
def list_jobs(session: SessionDep, company: str = "", location: str = "", role: str = "", status: str = "", min_score: Annotated[float, Query(ge=0, le=100)] = 0, include_filtered: bool = False, mode: Literal["all", "matches"] = "all", offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    statement = select(Job)
    if mode == "matches" or min_score:
        statement = statement.join(Match)
    if mode == "matches":
        statement = statement.where(Match.eligibility.in_(["eligible", "review"]))
        domain = func.json_extract(Match.breakdown_json, "$.domain")
        legacy_cyber = func.json_extract(Match.breakdown_json, "$.factors.role") == 1
        statement = statement.order_by(case((Match.eligibility == "eligible", 0), else_=1),
            case(((domain == "cyber") | (domain.is_(None) & legacy_cyber), 0), else_=1),
            Match.score.desc(), Job.id.desc())
    else:
        statement = statement.order_by(Job.id.desc())
    for field, value in ((Job.company, company), (Job.location, location), (Job.title, role)):
        if value:
            statement = statement.where(field.icontains(value, autoescape=True))
    if not include_filtered:
        statement = statement.where(Job.filtered_reason.is_(None))
    if min_score:
        statement = statement.where(Match.score >= min_score)
    if status:
        statement = statement.join(Application).where(Application.status == status)
    return [job_json(session, job) for job in session.exec(statement.offset(offset).limit(limit))]


class RescoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str | None = Field(default=None, max_length=36)
    after_id: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=200)


def _match_context(session, settings):
    facts = [ProfileFact.model_validate(fact) for fact in confirmed_facts(session)]
    payload = dict(settings=settings.model_dump(), facts=[fact.model_dump(mode="json") for fact in facts])
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return facts, fingerprint


@router.post("/jobs/rescore")
def rescore(body: RescoreRequest, request: Request, session: SessionDep):
    """Offline, fixed-ID-range batches. In-memory cursor expires/restarts with the app."""
    if not request.app.state.rescore_lock.acquire(blocking=False):
        raise HTTPException(409, "A re-score batch is already running")
    try:
        settings = load_settings(request.app.state.settings_path).matching
        facts, fingerprint = _match_context(session, settings)
        runs = request.app.state.rescore_runs
        if body.run_id is None:
            if body.after_id:
                raise HTTPException(422, "Start a new run at after_id=0")
            # Bound memory and prevent old runs overwriting a newer run's results.
            runs.clear()
            run_id = str(uuid.uuid4())
            run = dict(settings=settings, facts=facts, fingerprint=fingerprint, cursor=0,
                       max_id=session.exec(select(func.max(Job.id))).one() or 0,
                       evaluated=0, started=time.monotonic(), last_after=None, last_response=None)
            runs[run_id] = run
        else:
            run_id = body.run_id
            run = runs.get(run_id)
            if run is None or time.monotonic() - run["started"] > 3600:
                raise HTTPException(410, "Re-score run expired or backend restarted; start again")
            if fingerprint != run["fingerprint"]:
                raise HTTPException(409, "Settings or confirmed profile changed; restart re-score")
            if body.after_id == run["last_after"] and run["last_response"] and not run["last_response"]["errors"]:
                return run["last_response"]
            if body.after_id != run["cursor"]:
                raise HTTPException(409, "Cursor changed; resume from the returned next_after_id")
        ids = session.exec(select(Job.id).where(Job.id > run["cursor"], Job.id <= run["max_id"])
                           .order_by(Job.id).limit(body.limit)).all()
        errors = []
        for job_id in ids:
            try:
                job = session.get(Job, job_id)
                if job is not None:
                    matching.evaluate_job(session, job, settings=run["settings"], facts=run["facts"])
                    run["evaluated"] += 1
                run["cursor"] = job_id
            except Exception as exc:
                session.rollback()
                errors.append(dict(job_id=job_id, error=f"Evaluation failed ({type(exc).__name__}); retry this batch"))
                break
        remaining = session.exec(select(func.count()).select_from(Job).where(Job.id > run["cursor"], Job.id <= run["max_id"])).one()
        result = dict(run_id=run_id, next_after_id=run["cursor"], max_id=run["max_id"],
                      evaluated=run["evaluated"], remaining=remaining, errors=errors,
                      status="partial" if errors else "running" if remaining else "completed")
        run["last_after"], run["last_response"] = body.after_id, result
        return result
    finally:
        request.app.state.rescore_lock.release()


@router.get("/jobs/{job_id}")
def get_job(job_id: int, session: SessionDep):
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job_json(session, job)


@router.post("/jobs/{job_id}/evaluate")
def evaluate(job_id: int, body: Evaluation, request: Request, session: SessionDep):
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    previous = session.exec(select(AITask.id).order_by(AITask.id.desc())).first() or 0
    try:
        matching.evaluate_job(session, job, settings=body.settings or load_settings(request.app.state.settings_path).matching, explain=body.explain, providers=request.app.state.ai_providers)
    except ai.AIQueued as queued:
        return JSONResponse({"queued": True, "task_id": queued.task_id, "job": job_json(session, job)}, status_code=202)
    except ValidationError:
        raise HTTPException(422, "AI explanation failed validation; deterministic score is retained") from None
    if body.explain:
        queued = session.exec(select(AITask).where(AITask.id > previous, AITask.task == "explain_match", AITask.status == "pending").order_by(AITask.id.desc())).first()
        if queued:
            return JSONResponse({"queued": True, "task_id": queued.id, "job": job_json(session, job)}, status_code=202)
    return job_json(session, job)


@router.get("/discovery/sources")
def sources():
    from dataclasses import asdict
    return [asdict(source) for source in discovery.load_sources(SOURCE_CONFIG)]


@router.get("/discovery/employers")
def manual_employers():
    """Dated, unverified inventory only; URLs are never fetched by this endpoint."""
    with SOURCE_CONFIG.open("rb") as handle:
        rows = tomllib.load(handle).get("employers", [])
    result = []
    for row in rows:
        if row.get("method") != "manual":
            continue
        try:
            url = HttpUrl(row.get("careers_url", ""))
            if url.username or url.password:
                continue
        except (ValidationError, ValueError):
            continue
        result.append(dict(name=str(row.get("name", "")), careers_url=str(url),
                           checked_date=str(row.get("checked_date", "Unknown")),
                           notes=str(row.get("notes", "Inventory only; availability and eligibility unverified."))))
    return result


class ScanRequest(BaseModel):
    # Names select from local config; arbitrary network URLs cannot be supplied.
    sources: list[str] = Field(default_factory=list, max_length=50)


@router.get("/discovery/status")
def scan_status(request: Request, session: SessionDep):
    result = deepcopy(request.app.state.discovery_progress)
    result["discovery_running"] = discovery.discovery_running(request.app.state.settings_path)
    result["unscored"] = session.exec(select(func.count()).select_from(Job).outerjoin(Match).where(Match.job_id.is_(None))).one()
    return result


@router.post("/discovery/scan")
def scan(body: ScanRequest, request: Request, session: SessionDep):
    configured = discovery.load_sources(SOURCE_CONFIG)
    names = {s.name for s in configured}
    if set(body.sources) - names:
        raise HTTPException(422, "Unknown source name")
    chosen = [s for s in configured if not body.sources or s.name in body.sources]
    settings = load_settings(request.app.state.settings_path).matching
    if not request.app.state.discovery_lock.acquire(blocking=False):
        raise HTTPException(409, "A discovery scan is already running")
    result = dict(status="running", created=0, duplicates=0, evaluated=0, eligible=0,
                  review=0, excluded=0, errors=[], job_ids=[], sources=[], current_source=None,
                  total_sources=len(chosen))

    def publish():
        request.app.state.discovery_progress = deepcopy(result)

    try:
        with discovery.discovery_lock(request.app.state.settings_path):
            publish()
            fetcher = getattr(request.app.state, "discovery_fetcher", None)
            owns_fetcher = fetcher is None
            if owns_fetcher:
                fetcher = discovery.Fetcher()
            try:
                for source in chosen:
                    result["current_source"] = source.name
                    publish()
                    per = discovery.scan(session, [source], fetcher)
                    evaluated = discovery.evaluate_ids(session, per["job_ids"] + per["unscored_ids"], settings)
                    errors = per["errors"] + evaluated["errors"]
                    entry = dict(name=source.name, status="disabled" if not source.enabled else
                                 "partial" if errors and per["created"] + per["duplicates"] else "failed" if errors else "completed",
                                 fetched=per["created"] + per["duplicates"], created=per["created"],
                                 duplicates=per["duplicates"], evaluated=evaluated["evaluated"],
                                 eligible=evaluated["eligible"], review=evaluated["review"], excluded=evaluated["excluded"],
                                 errors=[str(e.get("error", e))[:200] for e in errors][:100])
                    result["sources"].append(entry)
                    for key in ("created", "duplicates"):
                        result[key] += per[key]
                    for key in ("evaluated", "eligible", "review", "excluded"):
                        result[key] += evaluated[key]
                    result["job_ids"] = (result["job_ids"] + per["job_ids"])[:200]
                    result["errors"] = (result["errors"] + errors)[:100]
                    publish()
                result["status"] = ("disabled" if not any(s.enabled for s in chosen) else
                                    "partial" if result["errors"] and result["created"] + result["duplicates"] else
                                    "failed" if result["errors"] else "completed")
                result["current_source"] = None
                security.audit(session, "user", "discovery_scan", "sources", json.dumps({
                    "sources": result["sources"], "created_total": result["created"],
                    "error_count": len(result["errors"]), "status": result["status"],
                }))
                session.commit()
                publish()
                return {**scan_status(request, session), "discovery_running": False}
            finally:
                if owns_fetcher:
                    fetcher.close()
    except discovery.DiscoveryBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except Exception:
        session.rollback()
        result["status"] = "failed"
        result["errors"] = (result["errors"] + [{"error": "Scan interrupted; re-score recovers unscored jobs"}])[:100]
        publish()
        raise
    finally:
        request.app.state.discovery_lock.release()

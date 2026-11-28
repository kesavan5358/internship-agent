from datetime import datetime, timedelta
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Annotated

from docx import Document
from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
import pdfplumber
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, select

from . import ai, security
from .db import utcnow
from .models import AICall, AITask, Document as DbDocument, Job, ProfileFact, VerifiedAnswer


MAX_BYTES = 10 * 1024 * 1024


class UnsupportedFile(ValueError):
    pass


class FileTooLarge(ValueError):
    pass


def extract_text(data: bytes, filename: str) -> str:
    if len(data) > MAX_BYTES:
        raise FileTooLarge("CV exceeds 10 MiB")
    if data.startswith(b"%PDF-"):
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return "\n".join(page.extract_text(x_tolerance=1.5) or "" for page in pdf.pages)  # default 3 merges words in LaTeX PDFs
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = archive.infolist()
                if (
                    "word/document.xml" not in archive.namelist()
                    or any(member.filename.endswith("vbaProject.bin") for member in members)
                    or sum(member.file_size for member in members) > 50_000_000
                ):
                    raise UnsupportedFile("Unsupported or unsafe DOCX")
        except zipfile.BadZipFile as error:
            raise UnsupportedFile("Invalid DOCX archive") from error
        document = Document(io.BytesIO(data))
        parts = [paragraph.text for paragraph in document.paragraphs]
        parts.extend(
            cell.text for table in document.tables for row in table.rows for cell in row.cells
        )
        return "\n".join(parts)
    raise UnsupportedFile("Upload a PDF or DOCX")


def parse_contact(text) -> dict:
    email = security.EMAIL.search(text)
    phone = next((match.group("phone") for match in security.NUMBERS.finditer(text)
                  if match.group("phone")), "")
    linkedin = re.search(r"(?:https?://)?(?:www\.)?(linkedin\.com/in/[\w-]+)", text, re.I)
    github = re.search(r"(?:https?://)?(?:www\.)?(github\.com/[\w-]+)", text, re.I)
    return {
        "email": email.group() if email else "",
        "phone": phone,
        "linkedin": linkedin.group(1) if linkedin else "",
        "github": github.group(1) if github else "",
    }


class Education(BaseModel):
    model_config = ConfigDict(extra="forbid")
    institution: str
    degree: str
    field: str
    location: str
    start: str
    end: str
    details: list[str]


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    date: str
    bullets: list[str]


class Certification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    issuer: str
    date: str
    status: str


class Experience(BaseModel):
    model_config = ConfigDict(extra="forbid")
    org: str
    title: str
    location: str
    start: str
    end: str
    bullets: list[str]


class CandidateProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    location: str
    education: list[Education]
    skills: list[str]
    projects: list[Project]
    certifications: list[Certification]
    experience: list[Experience]
    achievements: list[str]


def resolve_data_dir(session) -> Path | None:
    try:
        bind = session.get_bind()
        url = getattr(bind, "url", None)
        db = getattr(url, "database", None) if url is not None else None
        if db and db != ":memory:":
            return Path(db).resolve().parent
    except Exception:
        return None
    return None


def _store_original_cv(data: bytes, ext: str, data_dir) -> Path:
    digest = hashlib.sha256(data).hexdigest()
    cv_dir = Path(data_dir) / "cv"
    cv_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        cv_dir.chmod(0o700)
    except OSError:
        pass
    target = cv_dir / f"{digest}.{ext}"
    if target.exists():
        return target
    fd, tmp_name = tempfile.mkstemp(dir=cv_dir, prefix=f".{digest}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return target

def import_cv(session, data, filename, *, providers=None, data_dir=None) -> list[ProfileFact]:
    text = extract_text(data, filename)
    ext = "pdf" if data.startswith(b"%PDF-") else "docx"
    if data_dir is None:
        data_dir = resolve_data_dir(session)
    if data_dir is not None:
        _store_original_cv(data, ext, data_dir)
    contact = parse_contact(text)
    security.KNOWN_PII.update(value for value in contact.values() if value)
    redacted = security.redact(text)
    context = {"contact": contact, "source_text": text}
    model = ai.run_task(
        session, "extract_profile", trusted="Extract the candidate profile from this CV.",
        untrusted=[("cv", redacted)], context=context, providers=providers,
    )
    return store_profile(session, model, context)


def _tokens(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def store_profile(session, profile, context) -> list[ProfileFact]:
    existing = session.exec(select(ProfileFact).order_by(ProfileFact.id)).all()
    confirmed = {}
    for fact in existing:
        if fact.confirmed_at is None:
            session.delete(fact)
        else:
            confirmed[(fact.kind, " ".join(_tokens(fact.text)))] = fact
    session.flush()
    source_tokens = set(_tokens(context.get("source_text", "")))
    facts = []

    def add(kind, text, data=None):
        key = (kind, " ".join(_tokens(text)))
        if key in confirmed:
            return confirmed[key]
        data = dict(data or {})
        if kind != "contact":
            tokens = _tokens(text)
            data["grounded"] = bool(tokens) and sum(t in source_tokens for t in tokens) / len(tokens) >= 0.8
        fact = ProfileFact(kind=kind, text=text, data_json=json.dumps(data))
        session.add(fact)
        session.flush()
        facts.append(fact)
        return fact

    contact = dict(context.get("contact", {}))
    contact.update(name=profile.name, location=profile.location)
    for field, value in contact.items():
        if value:
            add("contact", f"{field}: {value}", {"field": field, "value": value})
    for education in profile.education:
        degree = education.degree
        if education.field:
            degree += f" ({education.field})"
        dates = "–".join(value for value in (education.start, education.end) if value)
        text = ", ".join(value for value in (degree, education.institution, dates) if value)
        add("education", text, education.model_dump())
    for skill in profile.skills:
        add("skill", skill)
    for project in profile.projects:
        parent = add("project", project.name, project.model_dump())
        for bullet in project.bullets:
            add("project_bullet", bullet, {"project_id": parent.id})
    for cert in profile.certifications:
        text = cert.name + (f" ({cert.status})" if cert.status else "")
        add("cert", text, cert.model_dump())
    for experience in profile.experience:
        text = ", ".join(value for value in (experience.title, experience.org) if value)
        parent = add("experience", text, experience.model_dump())
        for bullet in experience.bullets:
            add("experience_bullet", bullet, {"experience_id": parent.id})
    for achievement in profile.achievements:
        add("achievement", achievement)
    security.audit(session, "system", "import_cv", "profile", f"{len(facts)} facts")
    session.commit()
    return facts


def load_known_pii(session) -> None:
    for fact in session.exec(select(ProfileFact).where(ProfileFact.kind == "contact")):
        try:
            data = json.loads(fact.data_json)
        except Exception:
            data = {}
        if ":" in (fact.text or ""):
            raw_field, raw_value = fact.text.split(":", 1)
            field, value = raw_field.strip().lower(), raw_value.strip()
        else:
            field = (data.get("field") or "").strip().lower()
            value = str(data.get("value") or "").strip()
        if value and field not in ("name", "location"):
            security.KNOWN_PII.add(value)


def confirmed_facts(session) -> list[ProfileFact]:
    return list(session.exec(select(ProfileFact).where(
        ProfileFact.confirmed_at.is_not(None),
    ).order_by(ProfileFact.id).execution_options(populate_existing=True)).all())


ai.TASKS["extract_profile"] = ai.TaskConfig(
    schema=CandidateProfile, prompt="extract_profile", effort="high", timeout=180,
)
ai.HANDLERS["extract_profile"] = store_profile


router = APIRouter(prefix="/api")


def get_session(request: Request):
    with Session(request.app.state.engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def fact_json(fact):
    return {
        "id": fact.id, "kind": fact.kind, "text": fact.text,
        "data": json.loads(fact.data_json), "confirmed": fact.confirmed_at is not None,
    }


def answer_json(answer):
    return {
        "key": answer.key, "question_pattern": answer.question_pattern,
        "answer": answer.answer, "sensitive": answer.sensitive,
    }


@router.post("/profile/cv")
def upload_cv(request: Request, file: UploadFile, session: SessionDep):
    data = file.file.read(MAX_BYTES + 1)
    try:
        facts = import_cv(
            session, data, file.filename, providers=request.app.state.ai_providers,
        )
    except FileTooLarge as error:
        raise HTTPException(413, str(error)) from error
    except UnsupportedFile as error:
        raise HTTPException(415, str(error)) from error
    except ai.AIQueued as queued:
        security.audit(session, "user", "upload_cv", "profile", f"queued task {queued.task_id}")
        session.commit()
        return JSONResponse({"queued": queued.task_id}, status_code=202)
    security.audit(session, "user", "upload_cv", "profile", f"{len(facts)} facts")
    session.commit()
    return {"facts": [fact_json(fact) for fact in facts]}


@router.get("/profile/facts")
def list_facts(session: SessionDep):
    return [fact_json(fact) for fact in session.exec(select(ProfileFact).order_by(ProfileFact.id))]


class FactEdit(BaseModel):
    text: str


@router.patch("/profile/facts/{id}")
def edit_fact(id: int, body: FactEdit, session: SessionDep):
    fact = session.get(ProfileFact, id)
    if fact is None:
        raise HTTPException(404, "Fact not found")
    fact.text = body.text
    if fact.kind == "contact" and ":" in body.text:
        field, value = body.text.split(":", 1)
        field = field.strip().lower()
        value = value.strip()
        if field:
            try:
                data = json.loads(fact.data_json) if fact.data_json else {}
            except Exception:
                data = {}
            if not isinstance(data, dict):
                data = {}
            data["field"] = field
            data["value"] = value
            fact.data_json = json.dumps(data)
    session.add(fact)
    security.audit(session, "user", "edit_fact", f"profile_fact:{id}")
    session.commit()
    return fact_json(fact)


@router.delete("/profile/facts/{id}", status_code=204)
def delete_fact(id: int, session: SessionDep):
    fact = session.get(ProfileFact, id)
    if fact is None:
        raise HTTPException(404, "Fact not found")
    session.delete(fact)
    security.audit(session, "user", "delete_fact", f"profile_fact:{id}")
    session.commit()
    return Response(status_code=204)


class FactConfirmation(BaseModel):
    ids: list[int]


@router.post("/profile/facts/confirm")
def confirm_facts(body: FactConfirmation, session: SessionDep):
    facts = session.exec(select(ProfileFact).where(ProfileFact.id.in_(body.ids))).all()
    at = utcnow()
    for fact in facts:
        fact.confirmed_at = at
        session.add(fact)
    security.audit(session, "user", "confirm_facts", "profile", f"{len(facts)} facts")
    session.commit()
    return {"confirmed": len(facts)}


@router.get("/answers")
def list_answers(session: SessionDep):
    return [answer_json(answer) for answer in session.exec(
        select(VerifiedAnswer).order_by(VerifiedAnswer.key),
    )]


class AnswerEdit(BaseModel):
    question_pattern: str
    answer: str
    sensitive: bool


@router.put("/answers/{key}")
def put_answer(key: str, body: AnswerEdit, session: SessionDep):
    answer = session.get(VerifiedAnswer, key)
    if answer is None:
        answer = VerifiedAnswer(key=key, **body.model_dump())
    else:
        answer.question_pattern = body.question_pattern
        answer.answer = body.answer
        answer.sensitive = body.sensitive
    answer.updated_at = utcnow()
    session.add(answer)
    security.audit(session, "user", "put_answer", f"verified_answer:{key}")
    session.commit()
    return answer_json(answer)


@router.delete("/answers/{key}", status_code=204)
def delete_answer(key: str, session: SessionDep):
    answer = session.get(VerifiedAnswer, key)
    if answer is None:
        raise HTTPException(404, "Answer not found")
    session.delete(answer)
    security.audit(session, "user", "delete_answer", f"verified_answer:{key}")
    session.commit()
    return Response(status_code=204)


@router.get("/ai/tasks")
def list_tasks(session: SessionDep, status: str = "pending"):
    tasks = session.exec(select(AITask).where(AITask.status == status).order_by(AITask.id))
    result = []
    for task in tasks:
        stored = json.loads(task.input_json)
        doc_info = None
        job_info = None
        doc_id = (stored.get("context") or {}).get("document_id")
        if doc_id:
            doc = session.get(DbDocument, doc_id)
            if doc:
                latest_doc = session.exec(
                    select(DbDocument)
                    .where(DbDocument.job_id == doc.job_id, DbDocument.kind == doc.kind)
                    .order_by(DbDocument.version.desc())
                ).first()
                is_latest = (latest_doc is not None and latest_doc.id == doc.id)
                doc_info = {
                    "id": doc.id,
                    "kind": doc.kind,
                    "version": doc.version,
                    "status": doc.status,
                    "latest": is_latest,
                }
                job = session.get(Job, doc.job_id)
                if job:
                    job_info = {"id": job.id, "company": job.company, "title": job.title}

        task_time = task.created_at or utcnow()
        if isinstance(task_time, str):
            try:
                task_time = datetime.fromisoformat(task_time)
            except Exception:
                task_time = utcnow()
        if task_time.tzinfo is not None:
            task_time = task_time.replace(tzinfo=None)
        cutoff = task_time + timedelta(minutes=5)

        failed_call = session.exec(
            select(AICall)
            .where(
                AICall.task == task.task,
                AICall.ok == False,
                AICall.at <= cutoff,
            )
            .order_by(AICall.at.desc(), AICall.id.desc())
        ).first()
        last_error = ai.redact_error(failed_call.error) if (failed_call and failed_call.error) else None

        result.append({
            "id": task.id,
            "task": task.task,
            "system": stored["system"],
            "prompt": stored["prompt"],
            "schema": ai.TASKS[task.task].schema.model_json_schema() if task.task in ai.TASKS else {},
            "created_at": task_time.isoformat(),
            "document": doc_info,
            "job": job_info,
            "last_error": last_error,
        })
    return result


class TaskSubmission(BaseModel):
    output: dict


@router.post("/ai/tasks/{id}/submit")
def submit_task(id: int, body: TaskSubmission, session: SessionDep):
    task = session.get(AITask, id)
    if task is None:
        raise HTTPException(404, "Task not found")
    if task.status != "pending":
        raise HTTPException(409, "Task is not pending")
    try:
        ai.submit_task(session, id, body.output)
    except ai.AIQueued as queued:
        # A completed generation can queue its independent mandatory fact check.
        return JSONResponse({"status": "done", "queued": True, "task_id": queued.task_id}, status_code=202)
    except ValidationError as error:
        session.rollback()
        raise HTTPException(422, str(error)) from error
    except ValueError as error:
        session.rollback()
        raise HTTPException(409, str(error)) from error
    security.audit(session, "user", "submit_task", f"ai_task:{id}")
    session.commit()
    return {"status": "done"}


@router.post("/ai/tasks/{id}/retry")
def retry_task_endpoint(id: int, session: SessionDep, request: Request):
    task = session.get(AITask, id)
    if task is None:
        raise HTTPException(404, "Task not found")
    if task.status != "pending":
        raise HTTPException(409, "Task is not pending")
    try:
        ai.retry_task(session, id, providers=getattr(request.app.state, "ai_providers", None))
    except ai.RetryFailed as failed:
        raise HTTPException(503, failed.reason)
    except ai.AIQueued as queued:
        security.audit(session, "user", "retry_task", f"ai_task:{id}")
        session.commit()
        return JSONResponse({"status": "done", "queued": True, "task_id": queued.task_id}, status_code=202)
    except ValidationError as error:
        session.rollback()
        raise HTTPException(422, str(error)) from error
    except ValueError as error:
        session.rollback()
        raise HTTPException(409, str(error)) from error
    security.audit(session, "user", "retry_task", f"ai_task:{id}")
    session.commit()
    return {"status": "done"}


@router.post("/ai/tasks/{id}/discard")
def discard_task(id: int, session: SessionDep):
    task = session.get(AITask, id)
    if task is None:
        raise HTTPException(404, "Task not found")
    if task.status != "pending":
        raise HTTPException(409, "Task is not pending")
    stored = json.loads(task.input_json)
    doc_id = (stored.get("context") or {}).get("document_id")
    if doc_id:
        doc = session.get(DbDocument, doc_id)
        if doc:
            latest_doc = session.exec(
                select(DbDocument)
                .where(DbDocument.job_id == doc.job_id, DbDocument.kind == doc.kind)
                .order_by(DbDocument.version.desc())
            ).first()
            is_latest = (latest_doc is not None and latest_doc.id == doc.id)
            if is_latest and doc.status in {"draft", "checking"}:
                raise HTTPException(409, "Task belongs to the active document")
    task.status = "discarded"
    security.audit(session, "user", "discard_task", f"ai_task:{id}")
    session.commit()
    return {"status": "discarded"}

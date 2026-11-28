"""Authenticated document generation, inspection and validated downloads."""
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import select

from . import ai, documents
from .models import Document, Job
from .profile import SessionDep

router = APIRouter(prefix="/api")
DEFAULT_DOCUMENT_ROOT = Path(__file__).resolve().parents[3] / "data" / "documents"
MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["cv", "cover_letter"]


def document_root(request: Request) -> Path:
    return Path(getattr(request.app.state, "document_root", DEFAULT_DOCUMENT_ROOT))


def require_job(session, job_id: int) -> Job:
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


def require_document(session, document_id: int) -> Document:
    document = session.get(Document, document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    return document


@router.post("/jobs/{job_id}/documents")
def generate(job_id: int, body: GenerationRequest, request: Request, session: SessionDep):
    job = require_job(session, job_id)
    root = document_root(request)
    try:
        document = documents.generate_document(
            session, job, body.kind, root,
            providers=getattr(request.app.state, "ai_providers", None),
        )
        result = documents.read_document(session, document, root)
    except ai.AIQueued as queued:
        document = session.exec(
            select(Document).where(Document.job_id == job_id, Document.kind == body.kind)
            .order_by(Document.id.desc())
        ).first()
        return JSONResponse({
            "queued": True, "task_id": queued.task_id,
            "document_id": document.id if document else None,
        }, status_code=202)
    except ValidationError:
        raise HTTPException(422, "Generated document failed validation") from None
    except documents.DocumentError as error:
        raise HTTPException(409, str(error)) from None
    return JSONResponse(jsonable_encoder(result), status_code=201)


@router.get("/jobs/{job_id}/documents")
def list_documents(job_id: int, request: Request, session: SessionDep):
    require_job(session, job_id)
    rows = session.exec(
        select(Document).where(Document.job_id == job_id).order_by(Document.id.desc())
    ).all()
    try:
        return [documents.read_document(session, row, document_root(request)) for row in rows]
    except documents.DocumentError as error:
        raise HTTPException(409, str(error)) from None


@router.get("/documents/{document_id}")
def get_document(document_id: int, request: Request, session: SessionDep):
    document = require_document(session, document_id)
    try:
        return documents.read_document(session, document, document_root(request))
    except documents.DocumentError as error:
        raise HTTPException(409, str(error)) from None


@router.get("/documents/{document_id}/download/{format}")
def download(document_id: int, format: Literal["docx", "pdf"], request: Request, session: SessionDep):
    document = require_document(session, document_id)
    try:
        path = documents.download_path(session, document, document_root(request), format)
    except documents.DocumentError as error:
        raise HTTPException(409, str(error)) from None
    # Use only trusted identifiers, never company names or stored filesystem names.
    kind = "cover_letter" if document.kind == "cover_letter" else "cv"
    filename = f"{kind}-{document.id}-v{document.version}.{format}"
    return FileResponse(path, media_type=MEDIA_TYPES[format], filename=filename)


@router.post("/documents/{document_id}/resume")
def resume(document_id: int, request: Request, session: SessionDep):
    document = require_document(session, document_id)
    root = document_root(request)
    try:
        document = documents.resume_document(session, document, root)
        return documents.read_document(session, document, root)
    except ai.AIQueued as queued:
        return JSONResponse({"queued": True, "task_id": queued.task_id,
                             "document_id": document.id}, status_code=202)
    except ValidationError:
        session.rollback()
        raise HTTPException(422, "Stored document output failed validation") from None
    except documents.DocumentError as error:
        raise HTTPException(409, str(error)) from None

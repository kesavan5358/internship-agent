"""Review and approve API for human-in-the-loop application workflow."""
import copy
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from . import application_preview, preparation, security, settings, tracker
from .browser_forms import FormField
from .models import Application, ApplicationPreview, Approval, Job, Match
from .profile import SessionDep
from .tracker import IllegalTransition, Status

router = APIRouter(prefix="/api")


def document_root(request: Request) -> Path:
    return Path(request.app.state.document_root)


def format_preview(prev: ApplicationPreview | None) -> dict[str, Any] | None:
    if prev is None:
        return None
    payload = json.loads(prev.payload_json) if prev.payload_json else {}
    return {
        "id": prev.id,
        "adapter": prev.adapter,
        "apply_url": prev.apply_url,
        "fields": payload.get("fields", []),
        "files": payload.get("files", []),
        "payload_sha256": prev.payload_sha256,
        "blocker": prev.blocker,
        "has_screenshot": bool(prev.screenshot_path),
    }


@router.get("/review")
def list_review(session: SessionDep):
    rows = session.exec(
        select(Application, Job)
        .join(Job)
        .where(Application.status == Status.READY_FOR_REVIEW)
        .order_by(Application.id.desc())
    ).all()

    items = []
    for app, job in rows:
        match = session.get(Match, job.id)
        prev = application_preview.latest_preview(session, app.id)
        items.append({
            "application_id": app.id,
            "status": app.status,
            "job": {
                "id": job.id,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "apply_url": job.apply_url,
            },
            "score": match.score if match else None,
            "cv_doc_id": app.cv_doc_id,
            "cover_doc_id": app.cover_doc_id,
            "preview": format_preview(prev),
        })

    security.audit(session, "user", "list_review", "review", f"{len(items)} applications")
    session.commit()
    return items


class FieldEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = Field(max_length=4000)
    remember: bool = False


@router.put("/review/{application_id}/fields/{key}")
def edit_field(
    application_id: int,
    key: str,
    body: FieldEdit,
    session: SessionDep,
):
    app = session.get(Application, application_id)
    if app is None:
        raise HTTPException(404, "Application not found")

    try:
        new_preview = application_preview.edit_field(
            session, app, key, body.value, remember=body.remember
        )
    except application_preview.PreviewError as err:
        raise HTTPException(409, str(err))

    security.audit(session, "user", "edit_field", f"application:{application_id}", f"key={key}; remember={body.remember}")
    session.commit()
    return format_preview(new_preview)


@router.post("/review/{application_id}/fields/{key}/draft")
def draft_field(
    application_id: int,
    key: str,
    request: Request,
    session: SessionDep,
):
    app = session.get(Application, application_id)
    if app is None:
        raise HTTPException(404, "Application not found")

    latest_appr = session.exec(
        select(Approval)
        .where(Approval.application_id == application_id)
        .order_by(Approval.id.desc())
    ).first()
    if latest_appr is not None and latest_appr.consumed_at is not None:
        raise HTTPException(409, "already submitted or submitting")

    newest = application_preview.latest_preview(session, application_id)
    if newest is None:
        raise HTTPException(404, f"Field '{key}' not found in preview")

    payload = copy.deepcopy(json.loads(newest.payload_json))
    target_field = next(
        (f for f in payload.get("fields", []) if isinstance(f, dict) and f.get("key") == key),
        None,
    )
    if target_field is None:
        raise HTTPException(404, f"Field '{key}' not found in preview")

    form_field = FormField(
        key=key,
        label=target_field.get("label", key),
        kind=target_field.get("kind", "text"),
        required=bool(target_field.get("required", False)),
        options=list(target_field.get("options") or []),
    )
    if target_field.get("sensitive") or preparation.is_sensitive(form_field):
        raise HTTPException(422, "Sensitive question: answer it yourself")

    existing = target_field.get("value")
    if existing is not None and (not isinstance(existing, str) or existing.strip() != ""):
        raise HTTPException(409, "Field already has a value")

    job = session.get(Job, app.job_id)
    providers = getattr(request.app.state, "ai_providers", None)
    draft = preparation.draft_answer(session, job, form_field, providers)
    if not draft or not draft.strip():
        raise HTTPException(422, "Your confirmed facts do not answer this question")

    target_field["value"] = draft
    target_field["source"] = "ai_draft"
    current_blocker = None if newest.blocker == "missing_answer" else newest.blocker
    application_preview.save_preview(
        session,
        app,
        payload,
        screenshot_path=newest.screenshot_path,
        blocker=current_blocker,
        adapter=newest.adapter,
        apply_url=newest.apply_url,
    )
    security.audit(session, "user", "draft_field", f"application:{application_id}", f"key={key}")
    session.commit()
    return target_field


class ApproveItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: int
    payload_sha256: str


class ApproveBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ApproveItem] = Field(min_length=1, max_length=200)


@router.post("/review/{application_id}/prepare")
def prepare(application_id: int, request: Request, session: SessionDep):
    app = session.get(Application, application_id)
    if app is None:
        raise HTTPException(404, "Application not found")

    settings_path = getattr(request.app.state, "settings_path", None)
    if settings_path is None:
        settings_path = Path(__file__).resolve().parents[3] / "data" / "settings.json"
    enabled_adapters = settings.load_settings(settings_path).application.enabled_adapters

    try:
        prev = preparation.prepare_application(
            session,
            app,
            root=document_root(request),
            providers=getattr(request.app.state, "ai_providers", None),
            enabled_adapters=enabled_adapters,
        )
    except application_preview.PreviewError as err:
        raise HTTPException(409, str(err))

    security.audit(session, "user", "prepare_application", f"application:{application_id}")
    session.commit()
    return format_preview(prev)


@router.post("/review/approve")
def approve(body: ApproveBatch, session: SessionDep):
    results = []
    for item in body.items:
        try:
            app = session.get(Application, item.application_id)
            if app is None:
                raise application_preview.PreviewError("Application not found")
            application_preview.approve(session, app, item.payload_sha256)
            results.append({
                "application_id": item.application_id,
                "ok": True,
                "error": None,
            })
        except (application_preview.PreviewError, tracker.IllegalTransition) as exc:
            session.rollback()
            results.append({
                "application_id": item.application_id,
                "ok": False,
                "error": str(exc),
            })

    security.audit(session, "user", "approve_batch", "review", f"{len(body.items)} items")
    session.commit()
    return {"results": results}


def _serve_image_file(
    rel_path: str,
    root: Path,
    audit_action: str,
    audit_target: str,
    session: SessionDep,
    label: str,
) -> FileResponse:
    base = root.resolve()
    path = base / rel_path
    if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != base and base in p.parents):
        raise HTTPException(400, f"{label} path contains a symlink")
    resolved = path.resolve()
    if resolved == base or not resolved.is_relative_to(base):
        raise HTTPException(400, f"{label} path escapes the artifact directory")
    if not resolved.is_file():
        raise HTTPException(404, f"{label} not found")

    security.audit(session, "user", audit_action, audit_target)
    session.commit()

    media_type = "image/png"
    if resolved.suffix.lower() in {".jpg", ".jpeg"}:
        media_type = "image/jpeg"
    elif resolved.suffix.lower() == ".webp":
        media_type = "image/webp"

    return FileResponse(resolved, media_type=media_type)


@router.get("/review/needs-you")
def list_needs_you(session: SessionDep):
    rows = session.exec(
        select(Application, Job)
        .join(Job)
        .where(Application.status.in_([Status.READY_FOR_REVIEW, Status.APPROVED]))
        .order_by(Application.id.desc())
    ).all()

    items = []
    for app, job in rows:
        reason: str | None = None
        prev = application_preview.latest_preview(session, app.id)
        if app.status == Status.READY_FOR_REVIEW:
            if prev is None:
                reason = "not_prepared"
            elif prev.blocker:
                reason = prev.blocker
        elif app.status == Status.APPROVED:
            latest_approval = session.exec(
                select(Approval)
                .where(Approval.application_id == app.id)
                .order_by(Approval.id.desc())
            ).first()
            if latest_approval is not None and latest_approval.consumed_at is not None:
                reason = "submit_unconfirmed"

        if reason is not None:
            items.append({
                "application_id": app.id,
                "status": app.status,
                "job": {
                    "id": job.id,
                    "title": job.title,
                    "company": job.company,
                    "location": job.location,
                    "apply_url": job.apply_url,
                },
                "reason": reason,
                "preview": format_preview(prev),
            })

    security.audit(session, "user", "list_needs_you", "review", f"{len(items)} applications")
    session.commit()
    return items


APPLIED_STATUSES = [
    Status.SUBMITTED,
    Status.INTERVIEW,
    Status.REJECTED,
    Status.OFFER,
]


@router.get("/review/applied")
def list_applied(session: SessionDep):
    rows = session.exec(
        select(Application, Job)
        .join(Job)
        .where(Application.status.in_(APPLIED_STATUSES))
        .order_by(Application.applied_at.desc(), Application.id.desc())
    ).all()

    items = []
    for app, job in rows:
        has_receipt = session.exec(
            select(ApplicationPreview)
            .where(
                ApplicationPreview.application_id == app.id,
                ApplicationPreview.receipt_path.is_not(None),
                ApplicationPreview.receipt_path != "",
            )
        ).first() is not None

        items.append({
            "application_id": app.id,
            "status": app.status,
            "applied_at": app.applied_at,
            "job": {
                "id": job.id,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "apply_url": job.apply_url,
            },
            "has_receipt": has_receipt,
        })

    security.audit(session, "user", "list_applied", "review", f"{len(items)} applications")
    session.commit()
    return items


@router.get("/review/{application_id}/screenshot")
def get_screenshot(application_id: int, request: Request, session: SessionDep):
    app = session.get(Application, application_id)
    if app is None:
        raise HTTPException(404, "Application not found")

    newest = application_preview.latest_preview(session, application_id)
    if newest is None or not newest.screenshot_path:
        raise HTTPException(404, "Screenshot not found")

    return _serve_image_file(
        newest.screenshot_path,
        document_root(request),
        "view_screenshot",
        f"application:{application_id}",
        session,
        "Screenshot",
    )


@router.get("/review/{application_id}/receipt")
def get_receipt(application_id: int, request: Request, session: SessionDep):
    app = session.get(Application, application_id)
    if app is None:
        raise HTTPException(404, "Application not found")

    newest = application_preview.latest_preview(session, application_id)
    receipt_path = newest.receipt_path if (newest and newest.receipt_path) else None
    if not receipt_path:
        prev_with_receipt = session.exec(
            select(ApplicationPreview)
            .where(
                ApplicationPreview.application_id == application_id,
                ApplicationPreview.receipt_path.is_not(None),
                ApplicationPreview.receipt_path != "",
            )
            .order_by(ApplicationPreview.id.desc())
        ).first()
        if prev_with_receipt:
            receipt_path = prev_with_receipt.receipt_path

    if not receipt_path:
        raise HTTPException(404, "Receipt not found")

    return _serve_image_file(
        receipt_path,
        document_root(request),
        "view_receipt",
        f"application:{application_id}",
        session,
        "Receipt",
    )

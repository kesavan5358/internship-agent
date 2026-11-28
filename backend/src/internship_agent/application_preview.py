"""Application preview generation, retrieval, field edits, and approval workflow."""
import copy
import hashlib
import json
from typing import Any

from sqlmodel import Session, select, update

from . import tracker
from .db import utcnow
from .models import Application, ApplicationPreview, Approval, Job, VerifiedAnswer
from .tracker import Status


class PreviewError(Exception):
    pass


def canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def save_preview(
    session: Session,
    app: Application | int,
    payload: dict[str, Any],
    *,
    screenshot_path: str | None = None,
    blocker: str | None = None,
    adapter: str | None = None,
    apply_url: str | None = None,
    commit: bool = True,
) -> ApplicationPreview:
    if isinstance(app, Application):
        application_id = app.id
        app_obj = app
    else:
        application_id = app
        app_obj = session.get(Application, application_id)

    # if any field has required True and empty value and blocker is None: blocker = "missing_answer"
    fields = payload.get("fields", [])
    if blocker is None:
        for f in fields:
            if isinstance(f, dict) and f.get("required") is True:
                val = f.get("value")
                if val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, (list, dict)) and len(val) == 0):
                    blocker = "missing_answer"
                    break

    payload_json = canonical(payload)
    payload_sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()

    if not adapter:
        adapter = payload.get("adapter")
    if not apply_url:
        apply_url = payload.get("apply_url")

    if (not adapter or not apply_url) and app_obj and hasattr(app_obj, "job_id"):
        job = session.get(Job, app_obj.job_id) if app_obj.job_id else None
        if job:
            adapter = adapter or job.source
            apply_url = apply_url or job.apply_url

    adapter = adapter or ""
    apply_url = apply_url or ""

    preview = ApplicationPreview(
        application_id=application_id,
        adapter=adapter,
        apply_url=apply_url,
        payload_json=payload_json,
        payload_sha256=payload_sha256,
        screenshot_path=screenshot_path,
        blocker=blocker,
        created_at=utcnow(),
    )
    session.add(preview)
    if commit:
        session.commit()
        session.refresh(preview)
    else:
        session.flush()
    return preview


def latest_preview(session: Session, application_id: int) -> ApplicationPreview | None:
    return session.exec(
        select(ApplicationPreview)
        .where(ApplicationPreview.application_id == application_id)
        .order_by(ApplicationPreview.id.desc())
    ).first()


def edit_field(
    session: Session,
    app: Application | int,
    key: str,
    value: str,
    *,
    remember: bool,
) -> ApplicationPreview:
    application_id = app.id if isinstance(app, Application) else app
    app_obj = app if isinstance(app, Application) else session.get(Application, application_id)
    if app_obj is None:
        raise PreviewError("Application not found")

    latest_appr = session.exec(
        select(Approval)
        .where(Approval.application_id == application_id)
        .order_by(Approval.id.desc())
    ).first()
    if latest_appr is not None and latest_appr.consumed_at is not None:
        raise PreviewError("already submitted or submitting")

    newest = latest_preview(session, application_id)
    if newest is None:
        raise PreviewError(f"No preview exists for application {application_id}")

    payload = copy.deepcopy(json.loads(newest.payload_json))
    target_field = None
    for field in payload.get("fields", []):
        if isinstance(field, dict) and field.get("key") == key:
            target_field = field
            break

    if target_field is None:
        raise PreviewError(f"Field '{key}' not found in preview")

    target_field["value"] = value
    target_field["source"] = "user_edit"
    field_label = target_field.get("label", key)

    if remember:
        ans = session.get(VerifiedAnswer, key)
        if ans is None:
            ans = VerifiedAnswer(
                key=key,
                question_pattern=field_label,
                answer=value,
                sensitive=False,
                updated_at=utcnow(),
            )
        else:
            ans.question_pattern = field_label
            ans.answer = value
            ans.updated_at = utcnow()
        session.add(ans)

    # blocker recomputed (only missing_answer is cleared; other blockers stay)
    current_blocker = None if newest.blocker == "missing_answer" else newest.blocker

    new_preview = save_preview(
        session,
        app_obj,
        payload,
        screenshot_path=newest.screenshot_path,
        blocker=current_blocker,
        adapter=newest.adapter,
        apply_url=newest.apply_url,
        commit=False,
    )

    now = utcnow()
    unconsumed_approvals = session.exec(
        select(Approval)
        .where(
            Approval.application_id == application_id,
            Approval.consumed_at.is_(None),
            Approval.voided_at.is_(None),
        )
    ).all()
    for appr in unconsumed_approvals:
        appr.voided_at = now
        session.add(appr)

    if app_obj.status == Status.APPROVED:
        tracker.transition(session, app_obj, Status.READY_FOR_REVIEW, "system", "Returned to review: user edit")
    else:
        session.commit()

    session.refresh(new_preview)
    return new_preview


def approve(session: Session, app: Application | int, payload_sha256: str) -> Approval:
    app_obj = app if isinstance(app, Application) else session.get(Application, app)
    if app_obj is None:
        raise PreviewError("Application not found")
    if app_obj.status != Status.READY_FOR_REVIEW:
        raise PreviewError(f"Application is not ready for review (status: {app_obj.status})")

    newest = latest_preview(session, app_obj.id)
    if newest is None:
        raise PreviewError("No preview exists for application")
    if newest.payload_sha256 != payload_sha256:
        raise PreviewError("Preview changed; review again")
    if newest.blocker is not None:
        raise PreviewError(f"Cannot approve preview with blocker: {newest.blocker}")

    approval = Approval(
        application_id=app_obj.id,
        payload_sha256=payload_sha256,
        screenshot_path=newest.screenshot_path,
        approved_at=utcnow(),
    )
    session.add(approval)
    tracker.transition(session, app_obj, Status.APPROVED, "user", "Approved in review list")
    session.refresh(approval)
    return approval


def validate_for_submit(session: Session, application_id: int, payload_sha256: str) -> Approval:
    latest = latest_preview(session, application_id)
    if latest is None:
        raise PreviewError("No preview exists for application")
    if latest.payload_sha256 != payload_sha256:
        raise PreviewError("Preview changed after approval; review again")
    if latest.blocker is not None:
        raise PreviewError(f"Cannot submit preview with blocker: {latest.blocker}")

    approval = session.exec(
        select(Approval)
        .where(
            Approval.application_id == application_id,
            Approval.payload_sha256 == payload_sha256,
            Approval.consumed_at.is_not(None),
            Approval.voided_at.is_(None),
        )
        .order_by(Approval.id.desc())
    ).first()
    if approval is None:
        raise PreviewError("No valid consumed approval for this payload")
    return approval


def consume_approval(session: Session, approval_id: int, *, payload_sha256: str | None = None, commit: bool = True) -> bool:
    now = utcnow()
    where = [
        Approval.id == approval_id,
        Approval.consumed_at.is_(None),
        Approval.voided_at.is_(None),
    ]
    if payload_sha256 is not None:
        where.append(Approval.payload_sha256 == payload_sha256)
    stmt = update(Approval).where(*where).values(consumed_at=now)
    result = session.execute(stmt)
    if commit:
        session.commit()
    return result.rowcount == 1

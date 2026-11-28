"""Approval-gated submit runner for the tick-to-apply workflow."""
import fcntl
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from playwright.sync_api import sync_playwright
from sqlmodel import Session, func, select

from . import board_apply, security
from .application_preview import consume_approval, latest_preview, save_preview
from .browser_forms import Adapter, detect_blocker, read_form
from .db import utcnow
from .models import Application, ApplicationEvent, ApplicationPreview, Approval, Document
from .settings import ApplySettings, load_settings
from .tracker import Status, transition


@dataclass
class RunResult:
    application_id: int
    outcome: str  # submitted, needs_you, returned_to_review, skipped
    reason: str


@dataclass
class SubmitOutcome:
    status: str  # submitted, blocked, form_changed, unconfirmed, not_claimed, fill_failed
    blocker: str | None
    receipt_path: Path | None


class RunnerBusy(Exception):
    pass


# Graceful stop: the API lifespan/SIGTERM handler sets _stop; in_flight marks a claimed
# submit so a signal lets the current application finish instead of abandoning it.
_stop = threading.Event()
in_flight = threading.Event()
_thread: threading.Thread | None = None

BAD_URL = re.compile(r"\b(login|log-in|signin|sign-in|sign_in|sso|oauth|error)\b", re.IGNORECASE)
CONFIRM_URL = re.compile(
    r"/(confirmation|confirmed|thank-?you|thanks|success|submitted|application-received)(?:[/?#.]|$)"
    r"|[?&](submitted|success|applied)=(true|1)\b",
    re.IGNORECASE,
)
CONFIRM_PHRASES = (
    "thank you for applying",
    "thanks for applying",
    "application submitted",
    "application received",
    "application has been received",
    "application has been submitted",
    "we have received your application",
    "we’ve received your application",
    "we've received your application",
    "your application has been submitted",
    "your application has been received",
)


def is_confirmed(form_url, final_url, body_text, *, blocker, has_errors, submit_visible) -> bool:
    """True only when the post-click page is a real confirmation, not the same form."""
    if blocker or has_errors or submit_visible:
        return False
    final_url = final_url or ""
    if BAD_URL.search(final_url):
        return False
    if final_url != form_url and CONFIRM_URL.search(final_url):
        return True
    text = (body_text or "").lower()
    return any(phrase in text for phrase in CONFIRM_PHRASES)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_receipt_dir_safe(receipt_dir: Path, root: Path) -> bool:
    if receipt_dir.is_symlink():
        return False
    try:
        receipt_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        receipt_dir.chmod(0o700)
    except OSError:
        return False
    try:
        resolved_receipt = receipt_dir.resolve()
        resolved_root = root.resolve()
        rel = resolved_receipt.relative_to(resolved_root)
        if rel == Path(".") or str(rel).startswith(".."):
            return False
    except ValueError:
        return False
    return True


def _back_to_review(
    session: Session,
    app: Application,
    preview: ApplicationPreview,
    reason: str,
    receipt_path: str | None = None,
) -> None:
    payload = json.loads(preview.payload_json)
    new_preview = save_preview(
        session,
        app,
        payload,
        screenshot_path=preview.screenshot_path,
        blocker=reason,
        adapter=preview.adapter,
        apply_url=preview.apply_url,
    )
    target_receipt = receipt_path if receipt_path is not None else preview.receipt_path
    if target_receipt is not None:
        new_preview.receipt_path = target_receipt
        session.add(new_preview)
        session.commit()
    transition(session, app, Status.READY_FOR_REVIEW, "system", f"Returned to review: {reason}")


def _board_submit(
    board: str,
    profile: Path,
    *,
    form_url: str,
    fields: list[dict],
    files: dict[str, Path],
    receipt_to: Path,
    before_submit: Callable[[], bool],
) -> SubmitOutcome:
    p_instance = None
    context = None
    try:
        p_instance = sync_playwright().start()
        try:
            context = p_instance.chromium.launch_persistent_context(
                str(profile),
                headless=board_apply.BOARD_HEADLESS,
            )
        except Exception:
            return SubmitOutcome("blocked", "profile_busy", None)

        def _open_context():
            return context

        return board_apply.submit_board(
            board,
            form_url,
            fields=fields,
            files=files,
            receipt_to=receipt_to,
            before_submit=before_submit,
            open_context=_open_context,
        )
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        if p_instance is not None:
            try:
                p_instance.stop()
            except Exception:
                pass


def submit_one(
    session: Session,
    app: Application,
    *,
    root: Path,
    settings: ApplySettings,
    browser_submit: Callable = None,
    board_submit: Callable | None = None,
) -> RunResult:
    if browser_submit is None:
        browser_submit = submit_form
    if board_submit is None:
        board_submit = _board_submit
    root = Path(root)
    app_id = app.id

    # Step 1: approval + preview freshness
    approval = session.exec(
        select(Approval)
        .where(
            Approval.application_id == app_id,
            Approval.consumed_at.is_(None),
            Approval.voided_at.is_(None),
        )
        .order_by(Approval.id.desc())
    ).first()

    preview = latest_preview(session, app_id)

    hash_ok = (
        app.status == Status.APPROVED
        and preview is not None
        and approval is not None
        and preview.payload_sha256 == approval.payload_sha256
        and preview.blocker is None
    )
    if not hash_ok:
        security.audit(session, "system", "submit_stale", f"application:{app_id}", "stale")
        if app.status == Status.APPROVED and preview is not None:
            _back_to_review(session, app, preview, "stale")
            session.refresh(app)
        else:
            session.commit()
        return RunResult(app_id, "returned_to_review", "stale")

    payload = json.loads(preview.payload_json)
    payload_hash = preview.payload_sha256

    # Step 2: adapter enabled?
    adapter_name = payload.get("adapter") or preview.adapter
    if adapter_name not in (settings.enabled_adapters or []):
        security.audit(session, "system", "submit_skipped", f"application:{app_id}", "adapter_disabled")
        session.commit()
        return RunResult(app_id, "needs_you", "adapter_disabled")

    if adapter_name in board_apply.BOARDS:
        prof_dir = board_apply.profile_dir(root.parent, adapter_name)
        prof_blocker = board_apply.check_profile(prof_dir, root.parent)
        if prof_blocker:
            security.audit(session, "system", "submit_returned", f"application:{app_id}", prof_blocker)
            _back_to_review(session, app, preview, prof_blocker)
            session.refresh(app)
            session.commit()
            return RunResult(app_id, "returned_to_review", prof_blocker)

    # Step 3: document integrity
    docs_ok = True
    reason = None
    files_map: dict[str, Path] = {}
    for entry in payload.get("files", []) or []:
        field_key = entry.get("field")
        doc_id = entry.get("document_id")
        expected_sha = entry.get("sha256")
        doc = session.get(Document, doc_id) if doc_id is not None else None
        if doc is None or doc.sha256 != expected_sha:
            docs_ok = False
            reason = "document_changed"
            break
        pdf_rel = doc.pdf_path
        if not pdf_rel:
            docs_ok = False
            reason = "document_changed"
            break
        pdf_path = (root / pdf_rel).resolve()
        if not pdf_path.exists() or _sha256_file(pdf_path) != expected_sha:
            docs_ok = False
            reason = "document_changed"
            break
        if field_key is not None:
            files_map[field_key] = pdf_path

    if not docs_ok:
        security.audit(session, "system", "submit_document_changed", f"application:{app_id}", reason or "document_changed")
        _back_to_review(session, app, preview, "document_changed")
        session.refresh(app)
        return RunResult(app_id, "returned_to_review", "document_changed")

    # Step 4: browser submit & receipt validation
    receipt_dir = root / "receipts"
    if not _is_receipt_dir_safe(receipt_dir, root):
        security.audit(session, "system", "submit_returned", f"application:{app_id}", "receipt_dir_unsafe")
        _back_to_review(session, app, preview, "receipt_dir_unsafe")
        session.refresh(app)
        session.commit()
        return RunResult(app_id, "returned_to_review", "receipt_dir_unsafe")

    ts = int(utcnow().timestamp())
    receipt_to = receipt_dir / f"app{app_id}-{ts}.png"

    claimed = {"v": False}

    def claim() -> bool:
        cur_prev = latest_preview(session, app_id)
        if cur_prev is None or cur_prev.payload_sha256 != payload_hash:
            return False
        ok = consume_approval(session, approval.id, payload_sha256=payload_hash)
        if ok:
            claimed["v"] = True
        return ok

    try:
        if adapter_name in board_apply.BOARDS:
            prof_dir = board_apply.profile_dir(root.parent, adapter_name)
            try:
                outcome = board_submit(
                    adapter_name,
                    prof_dir,
                    form_url=payload.get("apply_url") or preview.apply_url,
                    fields=payload.get("fields", []),
                    files=files_map,
                    receipt_to=receipt_to,
                    before_submit=claim,
                )
            except TypeError:
                outcome = board_submit(
                    adapter_name,
                    payload.get("apply_url") or preview.apply_url,
                    fields=payload.get("fields", []),
                    files=files_map,
                    receipt_to=receipt_to,
                    before_submit=claim,
                )
        else:
            outcome = browser_submit(
                form_url=payload.get("apply_url") or preview.apply_url,
                fields=payload.get("fields", []),
                files=files_map,
                receipt_to=receipt_to,
                before_submit=claim,
            )
    except Exception as exc:
        if claimed["v"]:
            security.audit(session, "system", "submit_unconfirmed", f"application:{app_id}", str(exc))
            session.commit()
            session.refresh(app)
            return RunResult(app_id, "needs_you", "submit_unconfirmed")
        security.audit(session, "system", "submit_error", f"application:{app_id}", str(exc))
        session.commit()
        session.refresh(app)
        return RunResult(app_id, "needs_you", "submit_error")

    # Step 5: process outcome
    if outcome.status == "submitted":
        try:
            rel_receipt = str(receipt_to.relative_to(root))
        except ValueError:
            rel_receipt = str(receipt_to)
        preview.receipt_path = rel_receipt
        session.add(preview)
        # transition() commits the receipt and the status atomically; if recording fails the
        # click already happened, so roll the receipt back and ask the user to verify.
        try:
            transition(session, app, Status.SUBMITTED, "system", "Submitted by runner", payload_sha256=payload_hash)
        except Exception as exc:
            session.rollback()
            security.audit(
                session, "system", "submit_unconfirmed", f"application:{app_id}",
                f"record_failed receipt={rel_receipt}: {exc}",
            )
            session.commit()
            return RunResult(app_id, "needs_you", "submit_record_failed")
        security.audit(session, "system", "submit_submitted", f"application:{app_id}", "submitted")
        session.commit()
        session.refresh(app)
        return RunResult(app_id, "submitted", "submitted")

    if outcome.status in ("blocked", "form_changed", "fill_failed"):
        blocker = outcome.status if outcome.status in ("fill_failed", "form_changed") else (outcome.blocker or "blocked")
        rel_receipt = None
        if outcome.receipt_path is not None:
            try:
                rel_receipt = str(Path(outcome.receipt_path).relative_to(root))
            except ValueError:
                rel_receipt = str(outcome.receipt_path)
        _back_to_review(session, app, preview, blocker, receipt_path=rel_receipt)
        session.refresh(app)
        security.audit(session, "system", "submit_returned", f"application:{app_id}", blocker)
        session.commit()
        return RunResult(app_id, "returned_to_review", blocker)

    if outcome.status == "unconfirmed":
        rel_receipt = None
        if outcome.receipt_path is not None:
            rpath = Path(outcome.receipt_path)
            try:
                rel_receipt = str(rpath.relative_to(root))
            except ValueError:
                rel_receipt = str(rpath)
        preview.receipt_path = rel_receipt
        session.add(preview)
        security.audit(session, "system", "submit_unconfirmed", f"application:{app_id}", "unconfirmed")
        session.commit()
        session.refresh(app)
        return RunResult(app_id, "needs_you", "unconfirmed")

    if outcome.status == "not_claimed":
        security.audit(session, "system", "submit_skipped", f"application:{app_id}", "not_claimed")
        session.commit()
        session.refresh(app)
        return RunResult(app_id, "skipped", "not_claimed")

    security.audit(session, "system", "submit_unknown", f"application:{app_id}", str(outcome.status))
    session.commit()
    return RunResult(app_id, "needs_you", str(outcome.status))


def submit_form(form_url, fields, files, receipt_to, before_submit) -> SubmitOutcome:
    receipt_to = Path(receipt_to)
    receipt_dir = receipt_to.parent
    if receipt_dir.is_symlink():
        return SubmitOutcome("blocked", "receipt_dir_unsafe", None)
    try:
        receipt_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        receipt_dir.chmod(0o700)
    except OSError:
        return SubmitOutcome("blocked", "receipt_dir_unsafe", None)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            page = context.new_page()
            page.goto(form_url, timeout=30000, wait_until="domcontentloaded")

            blocker = detect_blocker(page)
            if blocker:
                page.screenshot(path=str(receipt_to), full_page=True)
                return SubmitOutcome("blocked", blocker, receipt_to)

            adapter = Adapter(name="generic", hosts=())
            snap = read_form(page, adapter, form_url)
            if snap.blocker:
                page.screenshot(path=str(receipt_to), full_page=True)
                return SubmitOutcome("blocked", snap.blocker, receipt_to)

            live_shape = sorted((f.key, f.label, f.required) for f in snap.fields)
            payload_shape = sorted((f.get("key"), f.get("label"), f.get("required")) for f in fields)
            if live_shape != payload_shape:
                page.screenshot(path=str(receipt_to), full_page=True)
                return SubmitOutcome("form_changed", "form_changed", receipt_to)

            live_by_key = {f.key: f for f in snap.fields}
            payload_by_key = {f.get("key"): f for f in fields}
            fill_errors: list[str] = []

            for field in snap.fields:
                if field.required and field.key not in payload_by_key:
                    if field.key not in fill_errors:
                        fill_errors.append(field.key)

            for pf in fields:
                key = pf.get("key")
                if key not in live_by_key:
                    continue
                field = live_by_key[key]
                value = pf.get("value", "")
                kind = field.kind

                locator = page.locator(f'[name="{key}"]')

                if kind in ("text", "email", "tel", "url", "textarea"):
                    v = "" if value is None else str(value)
                    if field.required and not v.strip():
                        if key not in fill_errors:
                            fill_errors.append(key)
                        continue
                    if v:
                        try:
                            if locator.count() == 0:
                                locator = page.locator(f'[name="{key}"], #{key}')
                            if locator.count() == 0:
                                if key not in fill_errors:
                                    fill_errors.append(key)
                                continue
                            locator.first.fill(v, timeout=3000)
                        except Exception:
                            if key not in fill_errors:
                                fill_errors.append(key)

                elif kind == "select":
                    v = "" if value is None else str(value).strip()
                    if field.required and not v:
                        if key not in fill_errors:
                            fill_errors.append(key)
                        continue
                    if v:
                        try:
                            if locator.count() == 0:
                                locator = page.locator(f'[name="{key}"], #{key}')
                            if locator.count() == 0:
                                if key not in fill_errors:
                                    fill_errors.append(key)
                                continue
                            options_data = locator.first.evaluate(
                                """el => Array.from(el.options).map(o => ({
                                    value: o.value,
                                    text: (o.text || '').trim(),
                                    label: (o.label || '').trim()
                                }))"""
                            )
                            matched_opt = None
                            for opt in options_data:
                                if opt["value"] == v or opt["text"] == v or opt["label"] == v:
                                    matched_opt = opt
                                    break
                            if matched_opt is None:
                                if key not in fill_errors:
                                    fill_errors.append(key)
                                continue
                            try:
                                locator.first.select_option(value=matched_opt["value"], timeout=3000)
                            except Exception:
                                opt_label = matched_opt["label"] or matched_opt["text"]
                                locator.first.select_option(label=opt_label, timeout=3000)
                        except Exception:
                            if key not in fill_errors:
                                fill_errors.append(key)

                elif kind == "checkbox":
                    v = "" if value is None else str(value)
                    truthy = str(v).strip() != "" and str(v).strip().lower() not in {"no", "false", "0", "off"}
                    if field.required and not truthy:
                        if key not in fill_errors:
                            fill_errors.append(key)
                        continue
                    if truthy:
                        try:
                            if locator.count() == 0:
                                locator = page.locator(f'[name="{key}"], #{key}')
                            if locator.count() == 0:
                                if key not in fill_errors:
                                    fill_errors.append(key)
                                continue
                            locator.first.check(timeout=3000)
                        except Exception:
                            if key not in fill_errors:
                                fill_errors.append(key)

                elif kind == "radio":
                    v = "" if value is None else str(value).strip()
                    if field.required and not v:
                        if key not in fill_errors:
                            fill_errors.append(key)
                        continue
                    if v:
                        try:
                            radios = page.locator(f'input[type="radio"][name="{key}"]')
                            count = radios.count()
                            matched = False
                            for i in range(count):
                                r = radios.nth(i)
                                rval = r.get_attribute("value") or ""
                                rid = r.get_attribute("id")
                                label_text = ""
                                if rid:
                                    try:
                                        label_text = page.locator(f'label[for="{rid}"]').inner_text().strip()
                                    except Exception:
                                        label_text = ""
                                if not label_text:
                                    try:
                                        label_text = r.locator("xpath=ancestor::label[1]").inner_text().strip()
                                    except Exception:
                                        label_text = ""
                                if rval == v or label_text == v:
                                    r.check(timeout=3000)
                                    matched = True
                                    break
                            if not matched:
                                if key not in fill_errors:
                                    fill_errors.append(key)
                        except Exception:
                            if key not in fill_errors:
                                fill_errors.append(key)

                elif kind == "file":
                    fpath = files.get(key)
                    if field.required and (fpath is None or not Path(fpath).exists()):
                        if key not in fill_errors:
                            fill_errors.append(key)
                        continue
                    if fpath is not None:
                        try:
                            if locator.count() == 0:
                                locator = page.locator(f'[name="{key}"], #{key}')
                            if locator.count() == 0:
                                if key not in fill_errors:
                                    fill_errors.append(key)
                                continue
                            locator.first.set_input_files(str(fpath), timeout=3000)
                        except Exception:
                            if key not in fill_errors:
                                fill_errors.append(key)

            if fill_errors:
                page.screenshot(path=str(receipt_to), full_page=True)
                return SubmitOutcome("fill_failed", ",".join(fill_errors), receipt_to)

            if not before_submit():
                page.screenshot(path=str(receipt_to), full_page=True)
                return SubmitOutcome("not_claimed", None, receipt_to)

            submit_btn = page.locator("form button[type='submit'], form input[type='submit']").first
            clicked = False
            if submit_btn.count() > 0:
                try:
                    submit_btn.click()
                    clicked = True
                except Exception:
                    pass
            if not clicked:
                try:
                    page.evaluate("document.querySelector('form')?.requestSubmit()")
                except Exception:
                    try:
                        page.locator("button[type='submit'], input[type='submit']").first.click()
                    except Exception:
                        pass

            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass

            try:
                body_text = page.inner_text("body").lower()
            except Exception:
                body_text = ""
            post_blocker = detect_blocker(page)
            if post_blocker == "unsupported":
                # A confirmation page legitimately has no form inputs; only a real
                # captcha/login wall should veto confirmation here.
                post_blocker = None
            try:
                has_errors = page.locator(
                    "[aria-invalid=true]:visible, .error:visible, .field-error:visible, .invalid-feedback:visible"
                ).count() > 0
            except Exception:
                has_errors = True
            try:
                submit_visible = page.locator("form button[type=submit], form input[type=submit]").first.is_visible()
            except Exception:
                submit_visible = True
            confirmed = is_confirmed(
                form_url, page.url, body_text,
                blocker=post_blocker, has_errors=has_errors, submit_visible=submit_visible,
            )

            page.screenshot(path=str(receipt_to), full_page=True)

            if confirmed:
                return SubmitOutcome("submitted", None, receipt_to)
            return SubmitOutcome("unconfirmed", None, receipt_to)
        finally:
            browser.close()


def run_pending(
    engine,
    *,
    root: Path,
    settings_path: Path,
    browser_submit=submit_form,
    board_submit: Callable | None = None,
    sleep=time.sleep,
    now=utcnow,
    stop: threading.Event | None = None,
) -> list[RunResult]:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = root / ".apply-runner.lock"
    lock_file = open(lock_path, "w")
    holds_in_flight = False
    try:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            raise RunnerBusy("Runner is busy")
        in_flight.set()
        holds_in_flight = True

        results: list[RunResult] = []
        handled_candidates: set[int] = set()

        while True:
            if stop is not None and stop.is_set():
                break
            settings = load_settings(settings_path).application
            if getattr(settings, "paused", False):
                break

            current_now = now()
            midnight = current_now.replace(hour=0, minute=0, second=0, microsecond=0)

            with Session(engine) as s:
                submitted_count = s.exec(
                    select(func.count()).select_from(ApplicationEvent).where(
                        ApplicationEvent.actor == "system",
                        ApplicationEvent.to_status == Status.SUBMITTED,
                        ApplicationEvent.at >= midnight,
                    )
                ).one()
            if submitted_count >= settings.daily_cap:
                break

            with Session(engine) as s:
                apps = s.exec(
                    select(Application).where(Application.status == Status.APPROVED).order_by(Application.id)
                ).all()
                candidate_id = None
                for a in apps:
                    if a.id in handled_candidates:
                        continue
                    appr = s.exec(
                        select(Approval).where(
                            Approval.application_id == a.id,
                            Approval.consumed_at.is_(None),
                            Approval.voided_at.is_(None),
                        ).order_by(Approval.id.desc())
                    ).first()
                    if appr is None:
                        continue

                    prev = latest_preview(s, a.id)
                    app_adapter = prev.adapter if prev else None
                    if app_adapter in board_apply.BOARDS:
                        sub_events = s.exec(
                            select(ApplicationEvent).where(
                                ApplicationEvent.actor == "system",
                                ApplicationEvent.to_status == Status.SUBMITTED,
                                ApplicationEvent.at >= midnight,
                            )
                        ).all()
                        board_count = 0
                        for evt in sub_events:
                            eprev = latest_preview(s, evt.application_id)
                            if eprev and eprev.adapter == app_adapter:
                                board_count += 1
                        if board_count >= board_apply.BOARD_DAILY_CAP:
                            security.audit(s, "system", "submit_deferred", f"application:{a.id}", "board_cap")
                            s.commit()
                            handled_candidates.add(a.id)
                            continue

                    candidate_id = a.id
                    break

            if candidate_id is None:
                break

            with Session(engine) as s:
                last_event = s.exec(
                    select(ApplicationEvent).where(
                        ApplicationEvent.actor == "system",
                        ApplicationEvent.to_status == Status.SUBMITTED,
                    ).order_by(ApplicationEvent.at.desc())
                ).first()
            if last_event is not None:
                wait = (last_event.at + timedelta(seconds=settings.min_gap_seconds) - current_now).total_seconds()
                if wait > 0:
                    sleep(wait)
            if stop is not None and stop.is_set():
                break

            with Session(engine) as s:
                app_obj = s.get(Application, candidate_id)
                result = submit_one(
                    s,
                    app_obj,
                    root=root,
                    settings=settings,
                    browser_submit=browser_submit,
                    board_submit=board_submit,
                )
            results.append(result)
            handled_candidates.add(candidate_id)

        return results
    finally:
        if holds_in_flight:
            in_flight.clear()
        try:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
        except Exception:
            pass
        lock_file.close()


# API router
_running = False
_last_results: list[dict] = []
_run_lock = threading.Lock()

router = APIRouter(prefix="/api")


def shutdown(timeout: float = 120) -> None:
    """Ask the runner to stop after the current app and wait for it (bounded)."""
    _stop.set()
    if _thread is not None:
        _thread.join(timeout)


@router.post("/apply/run")
def apply_run(request: Request):
    global _running, _last_results, _thread
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="runner already running")
    _running = True
    _stop.clear()

    def worker():
        global _running, _last_results
        try:
            engine = request.app.state.engine
            root = getattr(request.app.state, "document_root", None)
            if root is None:
                root = Path(__file__).resolve().parents[3] / "data" / "documents"
            settings_path = getattr(request.app.state, "settings_path", None)
            if settings_path is None:
                settings_path = Path(__file__).resolve().parents[3] / "data" / "settings.json"
            res = run_pending(
                engine, root=root, settings_path=settings_path,
                stop=_stop, sleep=_stop.wait,
            )
            _last_results = [asdict(r) for r in res]
        except Exception as exc:
            _last_results = [{"error": str(exc)}]
        finally:
            _running = False
            _run_lock.release()

    # Non-daemon so process shutdown can join an in-progress submit instead of killing it.
    _thread = threading.Thread(target=worker, name="apply-runner", daemon=False)
    _thread.start()
    return {"started": True}


@router.get("/apply/status")
def apply_status():
    global _running, _last_results
    return {"running": bool(_running), "last_results": list(_last_results)}

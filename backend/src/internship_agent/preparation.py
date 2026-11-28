"""Form preparation pipeline: map facts, verified answers, AI drafts, and generate preview."""
import json
from pathlib import Path
import re
from typing import Any, Callable

from playwright.sync_api import sync_playwright
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from . import ai, board_apply
from .application_preview import PreviewError, save_preview
from .browser_forms import FormField, FormSnapshot, adapter_for, snapshot_url
from .db import utcnow
from .link_follower import is_board_url, resolve_apply_url
from .models import Application, ApplicationPreview, Document, Job, ProfileFact, VerifiedAnswer
from .profile import confirmed_facts
from .tracker import Status

STANDARD = {
    "first_name",
    "last_name",
    "name",
    "full_name",
    "email",
    "phone",
    "linkedin",
    "github",
    "website",
    "location",
}


class DraftAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str = Field(default="", max_length=1500)


ai.TASKS["draft_answer"] = ai.TaskConfig(DraftAnswer, "draft_answer")

_SENSITIVE_RE = re.compile(
    r"\b(?:"
    r"visa|sponsor|work\s+authori[sz]|right\s+to\s+work|eligib|citizen|nationality|"
    r"salary|compensation|pay\b|notice|start\s+date|availab|gender|sex\b|race|ethnic|"
    r"veteran|disab|criminal|convict|consent|declar|agree|certify|terms|privacy|"
    r"date\s+of\s+birth|age\b|religio|marital|pronoun"
    r")",
    re.IGNORECASE,
)


def is_sensitive(field: FormField) -> bool:
    """Return True if the field asks a sensitive question that must never be AI-drafted."""
    text = re.sub(r"[_-]+", " ", f"{field.label} {field.key}")
    return bool(_SENSITIVE_RE.search(text))


def get_confirmed_contact(session: Session) -> dict[str, str]:
    contact: dict[str, str] = {}
    facts = session.exec(
        select(ProfileFact).where(
            ProfileFact.kind == "contact",
            ProfileFact.confirmed_at.is_not(None),
        )
    ).all()
    for fact in facts:
        try:
            data = json.loads(fact.data_json)
        except Exception:
            data = {}
        if ":" in fact.text:
            raw_field, raw_value = fact.text.split(":", 1)
            field = raw_field.strip()
            value = raw_value.strip()
        else:
            field = data.get("field") or ""
            value = data.get("value") or ""
        if field and value:
            contact[field.lower()] = str(value).strip()

    name = contact.get("name") or contact.get("full_name") or ""
    if name:
        contact.setdefault("name", name)
        contact.setdefault("full_name", name)
        parts = name.split(None, 1)
        if len(parts) >= 1:
            contact.setdefault("first_name", parts[0])
        if len(parts) >= 2:
            contact.setdefault("last_name", parts[1])
        else:
            contact.setdefault("last_name", "")
    elif contact.get("first_name") and contact.get("last_name"):
        full = f"{contact['first_name']} {contact['last_name']}".strip()
        contact.setdefault("name", full)
        contact.setdefault("full_name", full)

    return contact


def _tokenize(s: str) -> list[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return re.findall(r"[a-z0-9]+", s.lower())


def map_field(
    field: FormField,
    *,
    contact: dict[str, str],
    answers: list[VerifiedAnswer],
    cv_doc: Document | None,
    cover_doc: Document | None,
) -> tuple[str, str]:
    # 1. file field: label or key contains "resume" or "cv" -> ("document:<cv_doc.id>", "document"); contains "cover" -> cover doc; else ("", "document")
    norm_field = f"{field.key} {field.label}".lower()
    if field.kind == "file":
        if "resume" in norm_field or "cv" in norm_field:
            doc_id = cv_doc.id if cv_doc else ""
            return (f"document:{doc_id}", "document")
        if "cover" in norm_field:
            doc_id = cover_doc.id if cover_doc else ""
            return (f"document:{doc_id}", "document")
        return ("", "document")

    # 2. standard: match key/label words (first name, last name, full name, email, phone, linkedin, github, website/portfolio, location/city) -> (value, "fact")
    tokens = set(_tokenize(field.key) + _tokenize(field.label))
    is_standard = False
    std_val = ""

    if "first" in tokens and "name" in tokens:
        is_standard = True
        std_val = contact.get("first_name", "")
    elif ("last" in tokens or "surname" in tokens or "family" in tokens) and "name" in tokens:
        is_standard = True
        std_val = contact.get("last_name", "")
    elif "linkedin" in tokens:
        is_standard = True
        std_val = contact.get("linkedin", "")
    elif "github" in tokens:
        is_standard = True
        std_val = contact.get("github", "")
    elif "email" in tokens or "e-mail" in norm_field:
        is_standard = True
        std_val = contact.get("email", "")
    elif tokens.intersection({"phone", "mobile", "tel", "cell"}):
        is_standard = True
        std_val = contact.get("phone", "")
    elif tokens.intersection({"website", "portfolio"}):
        is_standard = True
        std_val = contact.get("website", "") or contact.get("portfolio", "")
    elif tokens.intersection({"location", "city", "address"}):
        is_standard = True
        std_val = contact.get("location", "") or contact.get("city", "")
    elif "name" in tokens:
        is_standard = True
        std_val = contact.get("full_name", "") or contact.get("name", "")

    if is_standard and std_val:
        return (std_val, "fact")

    # 3. answers: VerifiedAnswer whose key == field.key, else whose question_pattern matches the label case-insensitively (try re.search; on re.error use substring) -> (answer, "answer")
    for ans in answers:
        if ans.key == field.key:
            return (ans.answer, "answer")

    for ans in answers:
        pattern = ans.question_pattern
        matched = False
        try:
            matched = bool(re.search(pattern, field.label, re.IGNORECASE))
        except re.error:
            matched = pattern.lower() in field.label.lower()
        if matched:
            return (ans.answer, "answer")

    if is_standard:
        return (std_val, "fact")

    return ("", "")


def draft_answer(session: Session, job: Job | None, field: FormField, providers=None) -> str:
    trusted = (
        "Answer the application form question using only confirmed facts about the candidate. "
        "If the confirmed facts do not support an answer, return an empty string. "
        "Never invent or assume facts."
    )
    facts = confirmed_facts(session)
    confirmed_fact_texts = [f.text for f in facts]
    untrusted = [
        ("question", field.label),
        ("options", json.dumps(field.options)),
        ("job", f"{job.title}\n{job.description}" if job else ""),
        ("confirmed_facts", json.dumps(confirmed_fact_texts)),
    ]
    try:
        res = ai.run_task(
            session,
            "draft_answer",
            trusted=trusted,
            untrusted=untrusted,
            context={"application_job_id": job.id if job else None},
            providers=providers,
        )
        if isinstance(res, DraftAnswer):
            answer = res.answer
        elif isinstance(res, dict):
            answer = res.get("answer", "")
        else:
            answer = getattr(res, "answer", "")
        if field.kind == "select" and answer not in field.options:
            return ""
        return answer
    except (ai.AIQueued, ai.ProviderError):
        return ""


def _build_context_opener(profile_dir: Path):
    p_instance = None
    try:
        p_instance = sync_playwright().start()
        context = p_instance.chromium.launch_persistent_context(
            str(profile_dir),
            headless=board_apply.BOARD_HEADLESS,
        )

        def _open_context():
            return context

        return p_instance, context, _open_context
    except Exception:
        if p_instance is not None:
            try:
                p_instance.stop()
            except Exception:
                pass
        raise


def prepare_application(
    session: Session,
    app: Application | int,
    *,
    root: Path,
    providers: Any = None,
    snapshot=snapshot_url,
    resolve_url=resolve_apply_url,
    enabled_adapters: list[str] | None = None,
    board_read=board_apply.read_board,
    open_context: Callable | None = None,
) -> ApplicationPreview:
    if isinstance(app, int):
        app_obj = session.get(Application, app)
        if app_obj is None:
            raise PreviewError(f"Application {app} not found")
    else:
        app_obj = app

    if app_obj.status != Status.READY_FOR_REVIEW or not app_obj.cv_doc_id or not app_obj.cover_doc_id:
        raise PreviewError(f"Application {app_obj.id} must be in Ready for Review with CV and cover letter")

    job = session.get(Job, app_obj.job_id)
    if job is None:
        raise PreviewError(f"Job {app_obj.job_id} not found")

    cv_doc = session.get(Document, app_obj.cv_doc_id)
    cover_doc = session.get(Document, app_obj.cover_doc_id)

    target_apply_url = job.apply_url
    resolved_url = None
    adapter = adapter_for(job.source, target_apply_url)
    if adapter is None and is_board_url(target_apply_url):
        resolved = resolve_url(target_apply_url)
        if resolved:
            candidate_adapter = adapter_for("", resolved) or adapter_for(job.source, resolved)
            if candidate_adapter:
                adapter = candidate_adapter
                target_apply_url = resolved
                resolved_url = resolved

    if adapter is None:
        board = board_apply.board_for(target_apply_url)
        if board is not None and enabled_adapters is not None and board in enabled_adapters:
            root_path = Path(root)
            data_dir = root_path.parent
            prof_dir = board_apply.profile_dir(data_dir, board)
            prof_blocker = board_apply.check_profile(prof_dir, data_dir)
            if prof_blocker:
                return save_preview(
                    session,
                    app_obj,
                    {
                        "adapter": board,
                        "apply_url": job.apply_url,
                        "fields": [],
                        "files": [],
                    },
                    screenshot_path=None,
                    blocker=prof_blocker,
                    apply_url=job.apply_url,
                )

            previews_dir = root_path / "previews"
            previews_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                previews_dir.chmod(0o700)
            except OSError:
                pass

            ts = int(utcnow().timestamp())
            filename = f"app{app_obj.id}-{ts}.png"
            screenshot_file = previews_dir / filename
            relative_screenshot_path = str(Path("previews") / filename)

            contact = get_confirmed_contact(session)
            answers = list(session.exec(select(VerifiedAnswer)).all())

            def resolve(f: FormField) -> str | None:
                val, src = map_field(f, contact=contact, answers=answers, cv_doc=cv_doc, cover_doc=cover_doc)
                if f.kind in ("text", "textarea", "select") and not val and not is_sensitive(f):
                    draft = draft_answer(session, job, f, providers)
                    if draft:
                        val = draft
                return val if val else None

            p_instance = None
            context = None
            actual_open_context = open_context
            try:
                if actual_open_context is None:
                    try:
                        p_instance, context, actual_open_context = _build_context_opener(prof_dir)
                    except Exception:
                        return save_preview(
                            session,
                            app_obj,
                            {
                                "adapter": board,
                                "apply_url": job.apply_url,
                                "fields": [],
                                "files": [],
                            },
                            screenshot_path=None,
                            blocker="profile_busy",
                            apply_url=job.apply_url,
                        )

                snap = board_read(
                    board,
                    job.apply_url,
                    resolve=resolve,
                    screenshot_to=screenshot_file,
                    open_context=actual_open_context,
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

            final_apply_url = snap.form_url or job.apply_url
            if snap.blocker:
                return save_preview(
                    session,
                    app_obj,
                    {
                        "adapter": snap.adapter,
                        "apply_url": final_apply_url,
                        "fields": [],
                        "files": [],
                    },
                    screenshot_path=relative_screenshot_path,
                    blocker=snap.blocker,
                    apply_url=final_apply_url,
                )

            payload_fields = []
            for f in snap.fields:
                val, src = map_field(f, contact=contact, answers=answers, cv_doc=cv_doc, cover_doc=cover_doc)
                sensitive = is_sensitive(f)
                if f.kind in ("text", "textarea", "select") and not val and not sensitive:
                    draft = draft_answer(session, job, f, providers)
                    if draft:
                        val = draft
                        src = "ai_draft"
                payload_fields.append({
                    "key": f.key,
                    "label": f.label,
                    "required": f.required,
                    "value": val,
                    "source": src,
                    "kind": f.kind,
                    "options": f.options,
                    "sensitive": sensitive,
                })

            files = []
            for pf in payload_fields:
                val = pf.get("value")
                if isinstance(val, str) and val.startswith("document:"):
                    doc_id_str = val.split(":", 1)[1]
                    if doc_id_str.isdigit():
                        doc_id = int(doc_id_str)
                        doc = session.get(Document, doc_id)
                        if doc:
                            files.append({
                                "field": pf["key"],
                                "kind": doc.kind,
                                "document_id": doc.id,
                                "sha256": doc.sha256,
                            })

            return save_preview(
                session,
                app_obj,
                {
                    "adapter": snap.adapter,
                    "apply_url": final_apply_url,
                    "fields": payload_fields,
                    "files": files,
                },
                screenshot_path=relative_screenshot_path,
                blocker=snap.blocker,
                apply_url=final_apply_url,
            )

        return save_preview(
            session,
            app_obj,
            {"adapter": "manual", "apply_url": job.apply_url, "fields": [], "files": []},
            screenshot_path=None,
            blocker="unsupported",
        )

    root_path = Path(root)
    previews_dir = root_path / "previews"
    previews_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        previews_dir.chmod(0o700)
    except OSError:
        pass

    ts = int(utcnow().timestamp())
    filename = f"app{app_obj.id}-{ts}.png"
    screenshot_file = previews_dir / filename
    relative_screenshot_path = str(Path("previews") / filename)

    snap = snapshot(target_apply_url, adapter, screenshot_file)
    final_apply_url = resolved_url or snap.form_url

    if snap.blocker:
        return save_preview(
            session,
            app_obj,
            {
                "adapter": snap.adapter,
                "apply_url": final_apply_url,
                "fields": [],
                "files": [],
            },
            screenshot_path=relative_screenshot_path,
            blocker=snap.blocker,
            apply_url=final_apply_url,
        )

    contact = get_confirmed_contact(session)
    answers = list(session.exec(select(VerifiedAnswer)).all())
    payload_fields = []

    for f in snap.fields:
        val, src = map_field(f, contact=contact, answers=answers, cv_doc=cv_doc, cover_doc=cover_doc)
        sensitive = is_sensitive(f)
        if f.kind in ("text", "textarea", "select") and not val and not sensitive:
            draft = draft_answer(session, job, f, providers)
            if draft:
                val = draft
                src = "ai_draft"
        payload_fields.append({
            "key": f.key,
            "label": f.label,
            "required": f.required,
            "value": val,
            "source": src,
            "kind": f.kind,
            "options": f.options,
            "sensitive": sensitive,
        })

    files = []
    for pf in payload_fields:
        val = pf.get("value")
        if isinstance(val, str) and val.startswith("document:"):
            doc_id_str = val.split(":", 1)[1]
            if doc_id_str.isdigit():
                doc_id = int(doc_id_str)
                doc = session.get(Document, doc_id)
                if doc:
                    files.append({
                        "field": pf["key"],
                        "kind": doc.kind,
                        "document_id": doc.id,
                        "sha256": doc.sha256,
                    })

    return save_preview(
        session,
        app_obj,
        {
            "adapter": snap.adapter,
            "apply_url": final_apply_url,
            "fields": payload_fields,
            "files": files,
        },
        screenshot_path=relative_screenshot_path,
        blocker=snap.blocker,
        apply_url=final_apply_url,
    )

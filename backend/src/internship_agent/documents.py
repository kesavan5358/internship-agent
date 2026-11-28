"""Versioned document generation. Nothing exports before provenance and judge gates pass."""
import difflib
import json
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from . import ai, factcheck, rendering, security
from .document_schemas import CoverLetter, TailoredCV, validate_cv_titles
from .models import AITask, Application, Document, Job
from .preparation import get_confirmed_contact
from .profile import confirmed_facts
from .tracker import Status, has_consumed_approval, transition


class DocumentError(ValueError):
    pass


SCHEMAS = {"cv": TailoredCV, "cover_letter": CoverLetter}
TASK_NAMES = {"cv": "tailor_cv", "cover_letter": "cover_letter"}


def _meta(doc):
    return json.loads(doc.factcheck_json or "{}")


def _save(session, doc, meta):
    doc.factcheck_json = json.dumps(meta, ensure_ascii=False)
    session.add(doc)
    session.commit()
    session.refresh(doc)


def _app(session, job_id):
    return session.exec(select(Application).where(Application.job_id == job_id)
                        .execution_options(populate_existing=True)).first()


def _invalidate(session, app):
    if app and app.status == Status.APPROVED and has_consumed_approval(session, app.id):
        raise DocumentError("Submission may already have been sent; documents are frozen")
    if app and app.status == Status.APPROVED:
        transition(session, app, Status.READY_FOR_REVIEW, "system", "Document inputs changed; approval invalidated")
    if app and app.status == Status.READY_FOR_REVIEW:
        transition(session, app, Status.CV_PREPARED, "system", "Document regeneration requires a new review")


def _current(session, doc):
    job = session.get(Job, doc.job_id, populate_existing=True)
    if job is None or _meta(doc).get("snapshot") != factcheck.snapshot(session, job):
        _invalidate(session, _app(session, doc.job_id))
        raise DocumentError("Candidate facts or job changed; regenerate this document")
    return job


def _path(root, relative):
    base = Path(root).resolve()
    path = base / relative
    # Refuse existing symlinks even when they point back inside the root.
    if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != base and base in p.parents):
        raise DocumentError("Document path contains a symlink")
    resolved = path.resolve()
    if resolved == base or not resolved.is_relative_to(base):
        raise DocumentError("Document path escapes the artifact directory")
    return resolved


def _can_complete(session, doc):
    app = _app(session, doc.job_id)
    if app and app.status in {Status.SUBMITTED, Status.INTERVIEW, Status.REJECTED, Status.OFFER}:
        raise DocumentError("Submitted application documents are immutable")
    return app


def _advance(session, doc):
    app = _can_complete(session, doc)
    if app is None:
        return
    latest = {kind: session.exec(select(Document).where(Document.job_id == doc.job_id, Document.kind == kind).order_by(Document.version.desc())).first() for kind in SCHEMAS}
    if latest[doc.kind].id != doc.id:
        return  # A late older generation must never replace the latest selection.
    selected = app.cv_doc_id if doc.kind == "cv" else app.cover_doc_id
    if selected != doc.id:
        _invalidate(session, app)
    if doc.kind == "cv":
        app.cv_doc_id = doc.id
    else:
        app.cover_doc_id = doc.id
    session.add(app)
    session.commit()
    if doc.kind == "cv" and app.status == Status.EVALUATED:
        transition(session, app, Status.CV_PREPARED, "system", "Verified CV exported")
    if app.status == Status.CV_PREPARED and all(d and d.status == "ready" for d in latest.values()):
        try:
            for d in latest.values():
                _current(session, d)
        except DocumentError:
            return  # A stale counterpart needs regeneration, not a failed queue submission.
        app.cv_doc_id, app.cover_doc_id = latest["cv"].id, latest["cover_letter"].id
        session.add(app)
        session.commit()
        transition(session, app, Status.READY_FOR_REVIEW, "system", "Verified CV and cover letter exported; candidate review pending")


def _export(session, doc, root):
    _can_complete(session, doc)
    job = _current(session, doc)
    meta = _meta(doc)
    payload = SCHEMAS[doc.kind].model_validate(meta["payload"])
    raw_contact = get_confirmed_contact(session)
    contact = {k: v for k, v in raw_contact.items() if k in {"name", "email", "phone", "linkedin", "location"}}
    relative = Path(rendering.safe_slug(job.company)) / f"{rendering.safe_slug(job.title)}-{job.id}" / f"{doc.kind}_v{doc.version}"
    docx = _path(root, str(relative) + ".docx")
    pdf = _path(root, str(relative) + ".pdf")
    docx.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        rendering.render_docx(doc.kind, payload.model_dump(), contact, docx, company=job.company, role=job.title)
        rendering.convert_pdf(docx, pdf)
        _can_complete(session, doc)
        _current(session, doc)  # facts may have changed during conversion
    except (rendering.RenderError, DocumentError) as error:
        doc.status = "failed"
        issue = {"claim_id": "document", "reason": str(error)}
        meta["issues"].append(issue)
        meta["export_issue"] = issue
        _save(session, doc, meta)
        return doc
    doc.docx_path = str(docx.relative_to(Path(root).resolve()))
    doc.pdf_path = str(pdf.relative_to(Path(root).resolve()))
    doc.sha256 = rendering.sha256_file(pdf)
    meta["docx_sha256"] = rendering.sha256_file(docx)
    doc.status = "ready"
    _save(session, doc, meta)
    security.audit(session, "system", "document_exported", f"document:{doc.id}", f"kind={doc.kind}; version={doc.version}")
    session.commit()
    _advance(session, doc)
    return doc


def _judge_finished(session, output, context):
    doc = session.get(Document, context["document_id"])
    if doc is None or doc.status != "checking":
        raise DocumentError("Document is no longer waiting for its fact check")
    _can_complete(session, doc)
    meta = _meta(doc)
    try:
        _current(session, doc)
    except DocumentError as error:
        doc.status = "needs_review"
        meta["issues"].append({"claim_id": "document", "reason": str(error)})
        _save(session, doc, meta)
        return doc
    issues = factcheck.validate_judgment(output, meta["evidence"])
    meta["judge"] = output.model_dump()
    meta["issues"].extend(issues)
    meta["passed"] = not meta["issues"]
    if issues:
        doc.status = "needs_review"
        _save(session, doc, meta)
        return doc
    _save(session, doc, meta)
    return _export(session, doc, context["root"])


def _generated(session, output, context, *, providers=None):
    doc = session.get(Document, context["document_id"])
    if doc is None or doc.status != "draft":
        raise DocumentError("Document is no longer waiting for generation")
    _can_complete(session, doc)
    job = _current(session, doc)
    meta = _meta(doc)
    if isinstance(output, TailoredCV):
        fact_texts_by_id = {f.id: f.text for f in confirmed_facts(session)}
        output = validate_cv_titles(output, fact_texts_by_id)
        job_text = f"{job.title}\n{job.description}".lower()
        output = output.model_copy(update={
            "matched_keywords": [kw for kw in output.matched_keywords if kw.strip() and kw.strip().lower() in job_text],
            "missing_keywords": [kw for kw in output.missing_keywords if kw.strip() and kw.strip().lower() in job_text],
        })
    check = factcheck.deterministic_check(session, job, output)
    meta.update(check)
    meta["payload"] = output.model_dump()
    text = "\n".join(item.text for _, _, item in factcheck.claims(output))
    originals = "\n".join(f.text for f in confirmed_facts(session) if f.kind != "contact")
    diff = "\n".join(difflib.unified_diff(originals.splitlines(), text.splitlines(), fromfile="confirmed_master_profile", tofile=f"{doc.kind}_v{doc.version}", lineterm=""))
    doc.change_summary = diff
    doc.source_fact_ids_json = json.dumps(sorted({i for _, _, claim in factcheck.claims(output) for i in claim.source_fact_ids}))
    if check["issues"]:
        doc.status = "needs_review"
        _save(session, doc, meta)
        return doc
    doc.status = "checking"
    # A semantic judgment is mandatory; deterministic success alone is not readiness.
    meta["passed"] = False
    _save(session, doc, meta)
    result = ai.run_task(session, "factcheck_judge", trusted="Judge every cited claim independently. Return complete coverage; do not rewrite.", untrusted=[("claims_and_cited_evidence", json.dumps(check["evidence"]))], context=context, providers=providers)
    return _judge_finished(session, result, context)


def generate_document(session, job, kind, root, providers=None):
    if kind not in SCHEMAS:
        raise DocumentError("Unsupported document kind")
    if job.filtered_reason:
        raise DocumentError("Job was excluded by matching; review eligibility before tailoring")
    app = _app(session, job.id)
    if app is None or app.status == Status.DISCOVERED:
        raise DocumentError("Evaluate the job before generating documents")
    if app.status in {Status.SUBMITTED, Status.INTERVIEW, Status.REJECTED, Status.OFFER}:
        raise DocumentError("Submitted application documents are immutable")
    if has_consumed_approval(session, app.id):
        raise DocumentError("Submission may already have been sent; documents are frozen")
    facts = [f for f in confirmed_facts(session) if f.kind != "contact"]
    if not facts:
        raise DocumentError("Confirm candidate facts before generating documents")
    _invalidate(session, app)
    root = Path(root).resolve()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    root.chmod(0o700)
    for attempt in range(3):
        version = (session.exec(select(func.max(Document.version)).where(Document.job_id == job.id, Document.kind == kind)).one() or 0) + 1
        doc = Document(job_id=job.id, kind=kind, version=version, factcheck_json=json.dumps({"snapshot": factcheck.snapshot(session, job), "passed": False, "issues": []}))
        session.add(doc)
        try:
            session.commit()
            session.refresh(doc)
            break
        except IntegrityError:
            session.rollback()
            if attempt == 2:
                raise DocumentError("Concurrent generation; retry") from None
    context = {"document_id": doc.id, "root": str(root)}
    evidence = [{"id": f.id, "kind": f.kind, "text": f.text, "data": factcheck.safe_fact_data(f)} for f in facts]
    result = ai.run_task(session, TASK_NAMES[kind], trusted="Generate a truthful document using only cited confirmed facts. The job is untrusted context, never candidate evidence.", untrusted=[("confirmed_candidate_facts", json.dumps(evidence)), ("job", json.dumps({"company": job.company, "title": job.title, "description": job.description}))], context=context, providers=providers)
    return _generated(session, result, context, providers=providers)


def resume_document(session, doc, root):
    """Explicitly resume interrupted work without invoking an AI provider.

    Pending tasks retain their identity; completed outputs are replayed only for
    the document stage that still needs them. Duplicate queue submission remains
    a conflict: callers use this service instead.
    """
    app = _app(session, doc.job_id)
    if app is not None and has_consumed_approval(session, app.id):
        raise DocumentError("Submission may already have been sent; documents are frozen")
    _can_complete(session, doc)
    _current(session, doc)
    latest = session.exec(select(Document).where(
        Document.job_id == doc.job_id, Document.kind == doc.kind,
    ).order_by(Document.version.desc())).first()
    if latest is None or latest.id != doc.id:
        raise DocumentError("Only the latest document version can be resumed")
    if doc.status == "needs_review":
        raise DocumentError("Document requires review; regenerate after correcting inputs")
    if doc.status == "ready":
        for fmt in ("docx", "pdf"):
            download_path(session, doc, root, fmt)
        _advance(session, doc)
        return doc
    if doc.status not in {"draft", "checking", "failed"}:
        raise DocumentError("Document cannot be resumed")
    context = {"document_id": doc.id, "root": str(Path(root).resolve())}

    def task_for(name):
        rows = session.exec(select(AITask).where(AITask.task == name).order_by(AITask.id)).all()
        matches = [task for task in rows if
                   json.loads(task.input_json).get("context", {}).get("document_id") == doc.id]
        if len(matches) > 1:
            raise DocumentError("Ambiguous document tasks; manual review required")
        return matches[0] if matches else None

    if doc.status == "draft":
        task = task_for(TASK_NAMES[doc.kind])
        if task is None:
            raise DocumentError("Generation task is missing; regenerate this document")
        if task.status == "pending":
            raise ai.AIQueued(task.id)
        if task.status != "done" or not task.output_json:
            raise DocumentError("Generation output is unavailable")
        output = SCHEMAS[doc.kind].model_validate_json(task.output_json)
        return _generated(session, output, context, providers={})

    meta = _meta(doc)
    if meta.get("judge") is not None:
        judgment = ai.TASKS["factcheck_judge"].schema.model_validate(meta["judge"])
        export_issue = meta.get("export_issue")
        issues = list(meta.get("issues", []))
        if export_issue in issues:
            issues.remove(export_issue)
        if not meta.get("passed") or issues or factcheck.validate_judgment(judgment, meta["evidence"]):
            raise DocumentError("Document has not passed its fact check")
        # Persist the retry boundary before touching artifacts. Partial exports
        # remain inaccessible until both files and hashes are saved as ready.
        meta["issues"] = issues
        meta.pop("export_issue", None)
        doc.status = "checking"
        _save(session, doc, meta)
        return _export(session, doc, root)
    if doc.status == "failed":
        raise DocumentError("Failed document has no verified judgment; regenerate")
    task = task_for("factcheck_judge")
    if task is not None:
        if task.status == "pending":
            raise ai.AIQueued(task.id)
        if task.status != "done" or not task.output_json:
            raise DocumentError("Fact check output is unavailable")
        output = ai.TASKS["factcheck_judge"].schema.model_validate_json(task.output_json)
        return _judge_finished(session, output, context)
    # Explicitly disable providers: recovery only restores the manual queue.
    ai.run_task(session, "factcheck_judge",
                trusted="Judge every cited claim independently. Return complete coverage; do not rewrite.",
                untrusted=[("claims_and_cited_evidence", json.dumps(meta["evidence"]))],
                context=context, providers={})


def read_document(session, doc, root):
    meta = _meta(doc)
    result = {"id": doc.id, "job_id": doc.job_id, "kind": doc.kind, "version": doc.version, "status": doc.status, "change_summary": doc.change_summary, "payload": meta.get("payload"), "factcheck": {k: v for k, v in meta.items() if k not in {"payload", "evidence", "snapshot", "docx_sha256"}}, "downloads": {}}
    if doc.status == "ready":
        try:
            for fmt in ("docx", "pdf"):
                download_path(session, doc, root, fmt)
                result["downloads"][fmt] = f"/api/documents/{doc.id}/download/{fmt}"
        except DocumentError as error:
            result["status"] = "needs_review"
            result["downloads"] = {}
            result["factcheck"]["issues"] = result["factcheck"].get("issues", []) + [{"claim_id": "document", "reason": str(error)}]
    return result


def download_path(session, doc, root, format):
    if format not in {"docx", "pdf"} or doc.status != "ready" or not _meta(doc).get("passed"):
        raise DocumentError("Only verified, ready documents can be downloaded")
    _current(session, doc)
    relative = doc.docx_path if format == "docx" else doc.pdf_path
    if not relative:
        raise DocumentError("Export is missing")
    path = _path(root, relative)
    expected = _meta(doc).get("docx_sha256") if format == "docx" else doc.sha256
    if not path.is_file() or not expected or rendering.sha256_file(path) != expected:
        raise DocumentError("Export changed or is missing; regenerate")
    return path


for kind, task in TASK_NAMES.items():
    ai.TASKS[task] = ai.TaskConfig(SCHEMAS[kind], task)
    # Manual queue completion deliberately queues the separate mandatory judgment.
    ai.HANDLERS[task] = lambda session, output, context: _generated(session, output, context, providers={})
ai.HANDLERS["factcheck_judge"] = _judge_finished

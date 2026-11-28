# Document workflow (Package D)

Source of truth: `backend/src/internship_agent/{documents,document_api,document_schemas,factcheck,rendering}.py`, `models.py`, `frontend/app/workspace.tsx`. Behavior described below is what the code does; line numbers are in those files.

## 1. Generation
- Entry: `POST /api/jobs/{job_id}/documents` (`document_api.py:46`), body `{kind: "cv"|"cover_letter"}` (`document_api.py:23-25`).
- `documents.generate_document` (`documents.py:196`) requires a non-excluded job with an Application not `Discovered` and not submitted/terminal (`documents.py:199-205`), and at least one confirmed non-contact fact (`documents.py:206-208`).
- Only `confirmed_facts` are used as inputs; contact facts are excluded from candidate evidence (`documents.py:206`); evidence passed to the model is built from confirmed facts only (`documents.py:226`).
- Every claim must cite sources: `Claim.source_fact_ids: list[int]` with `min_length=1` (`document_schemas.py:9`); `extra="forbid"` on all schemas (`document_schemas.py:7`).

## 2. Fact check
- Deterministic first: `factcheck.deterministic_check` (`factcheck.py:42`) rejects unknown/unconfirmed fact IDs, contact facts as evidence, section/kind mismatch, skills/certs not exact matches, bad job quotes, mixed parents, numbers not subset of cited facts, contact details/links, banned phrases, dropped in-progress status, and missing-information (`factcheck.py:46-91`).
- Then a mandatory semantic judge: `ai.run_task(... "factcheck_judge" ...)` (`documents.py:192`); coverage enforced by `factcheck.validate_judgment` requiring every claim exactly once (`factcheck.py:94-99`).
- Any issue sets `status = "needs_review"` and stops before export (`documents.py:161-164`, `184-187`); deterministic success alone is not readiness (`documents.py:189-190`).

## 3. Status lifecycle
- Document.status values: `draft`, `checking`, `needs_review`, `failed`, `ready` (default `draft`, `models.py:80`).
- `draft` -> `checking` after deterministic pass (`documents.py:188`); `checking` -> `ready` after judge + export (`documents.py:166`, `136`); judge/export issues -> `needs_review` (`documents.py:162`, `185`); export errors -> `failed` (`documents.py:126`).
- Resume accepts `draft`, `checking`, `failed` (`documents.py:243-244`); `needs_review` requires regeneration (`documents.py:245-246`); `ready` re-verifies exports (`documents.py:247-251`).

## 4. Versions
- Version = `max(version)+1` per `(job_id, kind)` (`documents.py:214`); unique constraint `(job_id, kind, version)` (`models.py:68`).
- Old versions are retained (no deletion path); `GET /api/jobs/{id}/documents` lists all, newest first (ordered by `Document.id` descending, `document_api.py:72-81`).
- There is no parent/lineage column; version number order is the lineage.

## 5. Preview
- `GET /api/documents/{id}` (`document_api.py:84`) calls `read_document` (`documents.py:308`), returning `payload` and `factcheck` in every status (`documents.py:310`).
- Dashboard renders payload + factcheck in a `<details>` panel (`frontend/app/workspace.tsx:794-802`).
- Downloads are offered only when `status === "ready"` (`frontend/app/workspace.tsx:775`); backend requires `ready` + `passed` + hash match (`documents.py:323-334`).

## 6. Export
- DOCX: `rendering.render_docx` (`documents.py:121`, `rendering.py:49`) writes a private staging file then `os.replace` (atomic) (`rendering.py:104-108`).
- PDF: `rendering.convert_pdf` (`documents.py:122`, `rendering.py:116`) uses LibreOffice `soffice`, checks `%PDF-` signature (`rendering.py:149-151`), atomic `os.replace` (`rendering.py:153`).
- Download: `GET /api/documents/{id}/download/{docx|pdf}` (`document_api.py:93`), filename `{kind}-{id}-v{version}.{fmt}` (`document_api.py:102`).

## 7. Failure recovery
- Export failures set `status="failed"`, append an issue, do not publish (`documents.py:125-131`).
- `POST /api/documents/{id}/resume` (`document_api.py:106`) -> `resume_document` (`documents.py:231`): only latest version; draft replays stored generation output; checking re-runs export; failed has no verified judgment.
- Providers are disabled during recovery (`documents.py:301-305`, `273`); pending tasks are queued, not re-invoked (`documents.py:268-269`, `295-296`).
- Crash recovery relies on persisted task rows + status; partial exports stay inaccessible until both files and hashes are saved as `ready` (`documents.py:284-285`).

## 8. Testing
- Synthetic fixtures and fake providers only; no real AI provider or personal data in `test_document*`.
- `test_documents.py`: success export + bad claim + judge gate.
- `test_document_api.py`: service inputs, queue recovery, list/detail payload.
- `test_document_api_queue.py`: stale facts block export, duplicate submission handling.
- `test_document_versions.py`: unique version constraint, cross-kind reuse, db persistence.
- `test_document_recovery.py`: draft/checking resume and interrupted flows.
- `test_document_export_failures.py`: first export failure cannot publish; failed regen preserves prior exports.
- `test_document_preview_gate.py`: aggregate summary claim IDs + judge completeness.
- `test_document_paths.py`: path traversal and symlink rejection, tampered PDF.
- `test_document_concurrency.py`: single generation under concurrent sessions.
- `test_document_interleavings.py`: late judge cannot replace newer version.
- `test_document_lifecycle.py`: replacement voids approval; no generation after submission.
- `test_document_judge_gate.py`: semantic judge blocks export.
- `test_document_ats.py`: DOCX/PDF ATS text and layout.
- `test_document_parent_scope.py`: parent/bullet scope in fact check.
- `test_document_privacy.py`: contact and nested bullet privacy.
- `test_document_schema_limits.py`: section uniqueness, word limit, unknown keys.
- `test_document_text_safety.py`: whitespace, non-text, number borrowing.
## 9. Not covered here
- Approval/submission flow (Package E).
- Parent/lineage field on Document (not present; version order is lineage).
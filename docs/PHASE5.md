# Phase 5: document API and status guide

Implemented: versioned CV and cover-letter generation, claim checks, server-side
DOCX templates, LibreOffice PDF conversion, and gated downloads. These checks
do not establish factual truth or guarantee ATS compatibility. Candidate review
is still required before using an export.

## Configuration and startup

`config/ai.toml` currently selects Codex only, at the user's request while their
Claude Code weekly limit is exhausted:

```toml
providers = ["codex_cli"]
[models]
codex_cli = "gpt-6.1-sol"
```

Claude adapter code remains implemented but is not selected by this configuration.
Keep the configuration file present: if absent, the code defaults to both adapters.
Generation and the separate judgment use the configured provider; unavailable or
limited providers can leave pending tasks. The preview runner explicitly uses Codex.

Start from the repository root with Python 3.13+, `uv`, an authenticated Codex CLI,
and LibreOffice's `soffice` available for PDF export:

```bash
cd backend
uv sync
uv run internship-agent
```

The server binds to `127.0.0.1:8000`. Except for `/health`, requests require
`x-session-token`, including `/docs` and `/openapi.json`. Startup replaces the
local token in `data/.session_token`; use that token through your local client.
The examples below assume `SESSION_TOKEN` is already set privately.

## API workflow

First inspect and confirm candidate facts through `GET /api/profile/facts` and
`POST /api/profile/facts/confirm` with `{"ids":[1,2]}` (use actual fact IDs).
At least one confirmed non-contact fact is required. Evaluate an existing job
with `POST /api/jobs/{job_id}/evaluate` and `{"explain":false}`. Jobs excluded by
matching cannot be tailored.

| Method and path | Usage |
| --- | --- |
| `POST /api/jobs/{job_id}/documents` | Body: `{"kind":"cv"}` or `{"kind":"cover_letter"}`; creates a new version per job and kind. |
| `GET /api/jobs/{job_id}/documents` | Lists versions, newest document ID first. |
| `GET /api/documents/{document_id}` | Reads status, payload, change summary, check results, and available download URLs. |
| `GET /api/documents/{document_id}/download/{format}` | Downloads `docx` or `pdf` after readiness, input snapshot, path, and hash checks. |
| `GET /api/ai/tasks?status=pending` | Inspects queued prompts and output schemas. |
| `POST /api/ai/tasks/{id}/submit` | Supplies schema-compatible JSON as `{"output":{...}}`. |

For example, replacing `123` with an evaluated job ID:

```bash
curl -sS http://127.0.0.1:8000/api/jobs/123/documents \
  -H "x-session-token: $SESSION_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"kind":"cv"}'
```

Generation returns `201` with document metadata, or `202` with `queued`, `task_id`,
and `document_id`. A `201` alone does not mean the export is ready: inspect `status`
and `factcheck.issues`. Missing records return `404`, validation failures `422`,
and document precondition/download conflicts `409`; invalid authentication is `403`.
Submitting queued generation can return `202` for a separate mandatory judge task.
Poll the document after completing tasks; task completion alone is not readiness.

## Status and export gates

| Document status | Meaning / next action |
| --- | --- |
| `draft` | Generation not yet completed; inspect pending AI tasks. |
| `checking` | Generated payload awaits the separate per-claim judgment. |
| `needs_review` | Checks found issues or inputs became stale; inspect issues, correct inputs, and regenerate as needed. |
| `failed` | Export failed; inspect issues, resolve conversion/input problems, and regenerate. |
| `ready` | Checks and both exports completed; inspect/download for candidate review. |

Claims must cite confirmed facts. Deterministic checks reject issues such as
unknown citations, section mismatches, unsupported numbers, non-exact job quotes,
and missing information. The separate judge must cover every claim exactly once
and support each claim before server templates render. Contact fields come from
confirmed profile facts. Templates use a single column; PDFs require `soffice`.

Exports default to `data/documents/`. Downloads recheck current facts/job inputs
and file hashes. A stale or missing/changed export loses download links on reads,
which report `needs_review`; direct download returns `409`. Regenerate it.

Application statuses are separate: a ready CV can advance `Evaluated` to
`CV Prepared`; both latest, current documents ready can advance to
`Ready for Review`. This is pending candidate review, not approval. Regeneration
can invalidate approval and require another review. Generation is blocked for
`Submitted`, `Interview`, `Rejected`, and `Offer` applications.

## Synthetic previews

`scripts/preview_documents.py` uses three **synthetic sample roles, not actual
vacancies**: SOC, penetration testing, and GRC/IT risk. Its example.com links are
placeholders. To run a single-role preview deliberately:

```bash
cd backend
uv run python ../scripts/preview_documents.py --limit 1 --max-workers 1
```

This command makes Codex calls for generation and judgment. It reads confirmed
facts from the real database in read-only mode, then writes the preview database
and exports under `data/previews/phase5/`. It submits no applications. Both flags
accept 1–3; defaults are three roles and one worker. The JSON report records
statuses, issues, and ready export paths; exit code zero requires all requested
documents ready and no reported errors. A report is not evidence of user review.

This guide describes source behavior; it does not report a test run, preview run,
or completed user review.


## Final technical verification — 2026-11-08

Backend test count: see docs/evidence/2026-11-27/c-tests.txt (673 backend tests, 2026-11-27). Six synthetic-role samples were rechecked with Codex and the final parent-aware fact-check evidence; all passed. All three CVs and three cover letters export to both DOCX and PDF and fit one page each. Files, extracted text, layout structure and representative rendered pages were inspected. No applications were submitted.

Review index: `data/previews/phase5/review/README.md`; bundle: `data/previews/phase5/Phase5_Review.zip`; machine-readable verification: `data/previews/phase5/validation_manifest.json`. User acceptance remains pending and is not implied by passing automated checks.

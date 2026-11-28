# Phase 6: dashboard and CLI

## Evidence and acceptance

### Verified

- [x] **CLI harness:** parent-verified 50 tests passed. Tests use mocked HTTP, temporary download files, and CLI subprocesses; this does not verify a live backend workflow.
- [x] **Phase 5 dependency:** the latest recorded full backend run passed 559 tests (two real-AI extraction tests excluded). Six Codex-revalidated sample documents passed their checks; all six (three CVs and three cover letters) exported to DOCX and PDF, each one page. Personal review remains pending; see [PHASE5.md](PHASE5.md).
- [x] **Source/API alignment:** the dashboard uses the backend routes listed below. Inspection confirms they are registered in the backend source; it does not establish live service behavior.

### Awaiting verification

- [ ] **Frontend:** agent-reported 12/12 Vitest tests passed; parent verification is pending. The README also reports typecheck, production build, and a Chromium smoke check, but these remain agent-reported claims pending parent verification.
- [ ] **End-to-end:** work is in progress. Do not report an end-to-end pass. The completed CLI mock tests and frontend mocks/smoke checks do not verify the integrated workflow.
- [ ] **Acceptance:** personally review the six Phase 5 exports. Verify the local dashboard against a running backend, including session setup, upload and fact confirmation, job discovery/matching, document generation and review queue, exports, and settings/tracker screens.

## Dashboard usage

Requirements: Node 22.12+, 24, or 26+; Python/backend dependencies and LibreOffice are covered by [PHASE5.md](PHASE5.md). From the repository root:

```sh
cd frontend
npm ci
cp .env.example .env.local
npm run dev
```

Keep the backend running at `http://127.0.0.1:8000` and the frontend on `http://127.0.0.1:3000`. In Settings, paste the current `data/.session_token` and use **Save & test**. Restarting the backend rotates the token. The connection indicator means a token is saved, not that the backend is continuously reachable. The token is held in this tab's `sessionStorage` and sent as `x-session-token`; the frontend accepts only plain HTTP localhost/127.0.0.1 backend origins.

The UI has Overview, Discovery, Matches, Resume, Review, Documents, Tracker, Analytics, and Settings workflows. AI tasks that return 202 are queued for manual inspection/submission in Review. Settings display provider metadata read-only. Model/provider choice is an explicit configuration/role assignment; there is no automatic model-role routing. The dashboard does not submit applications or send follow-up messages.

## Backend routes used

Routes below are defined under `/api` and require `x-session-token`.

| Workflow | Methods and paths |
| --- | --- |
| Overview and analytics | `GET /overview`, `GET /analytics` |
| Discovery and jobs | `GET /discovery/sources`, `POST /discovery/scan`, `GET /jobs`, `POST /jobs`, `GET /jobs/{job_id}`, `POST /jobs/{job_id}/evaluate` |
| Profile and review | `POST /profile/cv`, `GET /profile/facts`, `PATCH /profile/facts/{id}`, `DELETE /profile/facts/{id}`, `POST /profile/facts/confirm`, `GET /answers`, `PUT /answers/{key}`, `DELETE /answers/{key}`, `GET /ai/tasks`, `POST /ai/tasks/{id}/submit` |
| Documents | `POST /jobs/{job_id}/documents`, `GET /jobs/{job_id}/documents`, `GET /documents/{document_id}`, `GET /documents/{document_id}/download/{format}`, `POST /documents/{document_id}/resume` |
| Tracker and settings | `GET /applications`, `PATCH /applications/{application_id}`, `GET /followups`, `GET /settings`, `PUT /settings` |

`GET /health` is the unauthenticated health route. Document exports remain subject to backend readiness and review gates; the dashboard does not implement the separate verified preview gate needed to approve an application.

## CLI usage

Install the harness and expose its command from the repository root:

```sh
python3 -m venv agent-harness/.venv
agent-harness/.venv/bin/pip install -e 'agent-harness[test]'
export PATH="$PWD/agent-harness/.venv/bin:$PATH"
cli-anything-internship-agent --json health
cli-anything-internship-agent --json jobs list --limit 10
```

The CLI defaults to `http://127.0.0.1:8000`; `--url` can select another HTTP loopback origin. Authenticated calls read `data/.session_token` for each request. `/health` is unauthenticated. `--dry-run` describes POST operations without network activity or authentication; GETs still run. Remove `--dry-run` to execute a mutation. Mutations persist immediately. Generation and match explanations can invoke configured AI providers; scans can contact configured job sources. Do not use these commands as model-free smoke tests unless the operation is a dry run.

See [frontend/README.md](../frontend/README.md) and [agent-harness/README.md](../agent-harness/README.md) for supported screens, command examples, privacy details, and limitations.

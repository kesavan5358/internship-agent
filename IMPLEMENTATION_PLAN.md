# Implementation Plan

Status: **Draft for approval** · Date: 2026-11-08

Each phase: goal → acceptance criteria → smallest working increment → tests → review → update the task list → gate.

Who does what:
- **C** = Claude Code: specs, critical tests, prompts, verification.
- **X** = Codex (`gpt-6.1-sol`): implementation and the remaining tests.
- **A** = Antigravity: research.

Sizes: S ≈ half a day, M ≈ 1–2 days, L ≈ 3–4 days (part-time, with agents doing most of the typing).

## Phase 1 — Environment and capability check (S) · C
- **Goal:** prove every external dependency works before building on it.
- **Steps:**
  - `uv` with Python 3.13.
  - Node 26 / Next.js scaffold check.
  - Playwright for Python and Node, using the installed Chromium.
  - LibreOffice DOCX → PDF.
  - Smoke-test `claude -p --setting-sources "" --tools "" --json-schema` (`--bare` was tested and rejected: it skips the subscription login).
  - Smoke-test `codex exec --output-schema -s read-only -m gpt-6.1-sol`.
  - Smoke-test `agy -p --json-schema`.
- **Acceptance:** `scripts/doctor.sh` prints PASS for each item. The real AI-call command lines are recorded in the task list.

## Phase 2 — Skeleton, DB and state machine (M) · C tests → X code
- **Goal:** a running FastAPI app with all tables, Alembic migration #1, the state machine, the audit log with its triggers, redaction, and the localhost token.
- **Acceptance:** state machine, duplicate, redaction, audit-immutability, bind and token tests pass.

## Phase 3 — CV parser and candidate profile (M) · C prompts and tests → X code
- **Goal:** upload a PDF or DOCX, extract the profile (AI task), confirm or edit the facts through the API, and store the verified answers.
- **Includes:** the AI layer (`claude_cli`, `codex_cli`, `ollama`, `queue`, `FakeProvider`) with timeouts, retries, schema repair, queue fallback and `ai_call` logging.
- **Acceptance:** extraction tests pass with FakeProvider. One real `-m ai` run on the synthetic CV invents no facts. The real CV is imported and confirmed by you.

## Phase 4 — Discovery and matching (L) · A research, X code, C review
- **Goal:** Greenhouse, Lever, Ashby and SmartRecruiters sources, manual intake, robots and rate limiting, dedup, the prefilter, the deterministic score and `explain_match`.
- **A:** builds `config/sources.toml` with 30+ UAE or remote security employers and their ATS tokens. **C checks each one** by running a live read-only API call.
- **Acceptance:** recorded-fixture tests pass. A live run returns at least 1 real, relevant listing (or reports truthfully that there are 0) without errors. The score breakdown appears in the API.

## Phase 5 — Resume tailoring and cover letters (L) · C prompts, fact-check and tests → X rendering
- **Goal:** `tailor_cv`, the fact-check gate, DOCX → PDF rendering, the change summary and `cover_letter`.
- **Acceptance:** fact-check tests (planted fabrications) pass. 3 real tailored CVs, reviewed by you, contain zero unsupported claims. The PDF passes text-extraction and single-column checks.

## Phase 6 — Dashboard and CLI (L) · X frontend, CLI-Anything harness, C review
- **Goal:** all 8 dashboard sections, with filters, the Review Queue (document preview and approve button) and Settings (weights, targets, verified answers, AI provider per task, retention). Then **run CLI-Anything on the backend** to generate `cli-anything-internship-agent` (`jobs`, `match`, `docs`, `apply`, `tracker`, `tasks next|submit`) for queue mode.
- **Acceptance:** Vitest passes. Playwright e2e passes the flow "upload CV → confirm → paste job → match → tailor → review". The CLI's pytest suite passes, and a Claude Code session completes a queued task through the CLI.

## Phase 7 — Playwright application assistant with auto-submit (L) · C tests and gate → X adapters
- **Goal:** the generic, Greenhouse and Lever adapters, field mapping, sensitive-field rules, screening answers, preview screenshot plus payload hash, the approval gate, hard stops, confirmation detection, and crash resume.
- **Auto mode:** the auto-submit policy (SECURITY.md §3) creates approvals with actor `auto`; failures route to the Review Queue. After every run, an Excel report (openpyxl) is written to `reports/applications-YYYY-MM-DD.xlsx`.
- **Acceptance:** every mock-portal test in TESTING.md §4 passes, plus the auto-mode tests: a clean application auto-submits, and each failing safeguard routes to review with the right reason; the Excel report rows match the database. On one real Greenhouse or Lever internship form, everything fills correctly and the run **stops before submit** (you check it).

## Phase 7b — Job boards (M–L) · C tests → X adapters; C skill
- **Indeed, Bayt, GulfTalent (Playwright):** search and apply adapters on the shared runner, with a per-board cap, pacing and challenge pause. Tested against mock board pages (`mock-portal/indeed-like`, `bayt-like`, `gulftalent-like`); never load-tested on the real sites.
- **LinkedIn (Claude in Chrome):** the `/apply-linkedin` project skill plus CLI commands `board-queue`, `profile`, `answers`, `screening`, `apply record` and the daily counter.
- **Acceptance:** mock-board tests pass (apply, cap, pacing, challenge → pause). The Chrome dry run on a mock Easy Apply page passes. Then one real application per board with you watching, before auto mode is turned on for that board.

## Phase 8 — Tracking, follow-ups and analytics (M) · X code, C review
- **Goal:** the Tracker view, follow-up reminders and drafts (Copy only), and the analytics queries and charts.
- **Acceptance:** analytics numbers match seeded data, and follow-up dates are calculated correctly.

## Phase 9 — Integration and security review (M) · C + X review + security-auditor agent
- **Goal:** the full e2e definition-of-done flow on the mock portal; injection suite against the real `claude_cli`; failure injection (kill the backend mid-fill, kill Chromium, AI timeouts); a review of SECURITY.md against the code.
- **Acceptance:** all suites pass; no unresolved high or medium findings.

## Phase 10 — Docs and local deployment (S) · C
- **Goal:** a README with setup commands, `scripts/start.sh` (backend, frontend, optional mock portal), optional `systemd --user` units, a backup and restore command for `data/`, and the final the task list.
- **Acceptance:** setup works on a fresh clone by following the README alone. Then your first real application goes out through the system.

## Post-MVP (only after you ask)
The Workday adapter, Gmail alert ingestion, scheduled discovery, PostgreSQL.

## Estimates

| | |
|---|---|
| Total MVP | ~3–4 weeks part-time |
| Size | ~8–12k lines across Python, TypeScript and tests |
| Running cost | **$0 extra**: Claude Code, ChatGPT/Codex and Antigravity subscriptions you already have; no API keys |
| Main real cost | Your Claude usage limit (see below) |

AI calls per tailored application: about 5 (explain, tailor, judge, cover, screening). At ~20 applications and ~60 explanations a month, that's roughly 160 headless Opus calls a month. When the limit is hit, tasks fall back to Codex or the queue automatically.

## Top risks

| Risk | Mitigation |
|---|---|
| `claude -p` usage limits or behaviour change | Provider fallback to Codex or the queue; Phase 1 smoke test; an API provider can be enabled in config |
| Few UAE internships on public ATS APIs | Manual intake is a first-class path; the agy search source; the employer list researched in Phase 4 |
| Forms vary (especially Workday) | Generic adapter plus a hard stop on unknown required fields; Workday is post-MVP |
| Fabrication slipping through | A 4-step gate plus your review in the queue; nothing submits without approval |
| Opus safety classifier declining pentest-heavy text (category "cyber") | Treated as a normal failure: logged, with fallback to Codex |
| ToS or account risk on job boards | No automation on LinkedIn, Indeed, Bayt or GulfTalent |

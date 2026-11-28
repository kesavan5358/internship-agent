# Browser regression harness (Playwright)

Real Chromium end-to-end checks for the dashboard against a **real, isolated
backend**. It exercises the real FastAPI app, the real SQLite schema and the
real web UI; only the AI extraction provider is replaced, so no network calls,
no employer submissions and no real user data are involved.

## Ports (not 3000)

| Piece            | Address                  |
| ---------------- | ------------------------ |
| Dashboard (Next) | `http://127.0.0.1:13000` |
| Test backend     | `http://127.0.0.1:18000` |

The normal dashboard on `127.0.0.1:3000` is never contacted, reused or killed.
Both servers are started by Playwright with `reuseExistingServer: false`, so if
either test port is already taken the run fails loudly instead of borrowing
someone else's process. The test backend additionally refuses to bind and
exits with status 2 when `127.0.0.1:18000` is occupied.

## Commands

```bash
cd e2e
npm install          # first time only (@playwright/test)
npm test             # headless Chromium, list + HTML reporter
npm run test:headed  # same suite with a visible browser
npm run test:report  # serve and open the last HTML report
```

`npm test` runs `playwright test`, which starts both web servers itself. It does
not need the normal dashboard or the normal backend to be running or stopped.

Logging and artefacts, stated exactly:

- The **list reporter writes to stdout only**. Playwright does not persist that
  text to a file, so capture it yourself if you need it:
  `npm test 2>&1 | tee /tmp/e2e.log`.
- The **HTML report is written to `e2e/playwright-report/`** on every run (the
  reporter is configured with `open: "never"`). `npm run test:report` serves
  that directory; if the folder is absent, no run has happened yet.
- Per-test artefacts (traces on failure, failure screenshots, and the three
  success screenshots below) go to `e2e/test-results/`. Traces are retained
  only on failure; video is disabled.
- `E2E_TEST_TOKEN=<value>` overrides the test-only token for both the disposable
  backend and the spec (default `test-only-e2e-token-1117`).

Expected result: `8 passed` (1 smoke test + 7 dashboard tests).

The three success screenshots come from two checks and land in
Playwright-generated directories under `e2e/test-results/`; the slug is derived
from the test title, so these are the names from the recorded run:

- `dashboard-shows-the-matchi-3fd50-racker-and-Overview-in-sync-chromium/desktop-matching.png`
- `dashboard-shows-the-matchi-3fd50-racker-and-Overview-in-sync-chromium/desktop-overview.png`
- `dashboard-keeps-navigation-usable-at-mobile-width-chromium/mobile-tracker.png`

A screenshot exists only if the test reached that line. If an earlier assertion
fails, the PNG is absent for that run and the trace/failure screenshot in the
HTML report is the evidence instead.

## What is verified

`dashboard.spec.ts` covers, in order (serial, because it shares one backend):

1. Saving the test-only session token through Settings (`E2E_TEST_TOKEN` aware).
2. Review mode remains the default application mode.
3. Synthetic CV import (DOCX), fact confirmation, and a second PDF import of
   the same CV that must not create duplicates or pending AI tasks.
4. Manual role intake for a synthetic paid Dubai internship, and deduplication
   when the same role is saved again with tracking parameters (`utm_*`).
5. Matching breakdown, Tracker and Overview agreeing on the same single role.
6. Rejecting a wrong token with the API returning 403, then recovering with the
   test-only token.
7. Mobile-width (390x844) navigation with no horizontal overflow.

`smoke.spec.ts` checks that Chromium launches and basic form interaction works
(8 tests in total).

## Synthetic data and isolation

`serve_test_backend.py` is the backend used by the suite:

- It builds the app with `create_app(...)` against a **fresh**
  `tempfile.mkdtemp()` workspace: a new SQLite database, `settings.json` and
  `documents/` directory, all `0700`. `data/app.db`, `data/settings.json` and
  `data/documents/` are never opened or written. The workspace is not deleted
  afterwards, so a run can be inspected under `/tmp/internship-e2e-*`, but no
  path in the repo is written.
- The session token is test-only and read from the same `E2E_TEST_TOKEN`
  environment variable by both `serve_test_backend.py` and `dashboard.spec.ts`
  (default `test-only-e2e-token-1117`). `data/.session_token` is never read or
  written.
- All CV, job and profile content is synthetic: the fake extractor returns the
  fictional "Aisha Rahman" profile that matches
  `backend/tests/fixtures/synthetic_cv.{docx,pdf}` (all contact details are
  `example.com` placeholders), and the manual intake role
  ("Harbour Security Advisory", `https://example.test/...`) is invented by the
  spec. No real application, employer or personal data enters the suite.
- CORS trusts the frontend origin only because Playwright sets
  `E2E_EXTRA_ORIGIN=http://127.0.0.1:13000` for this disposable app. That
  variable is not read by the production `serve()` path.

## Provider limits

- Only `ai.FakeProvider` is injected, returning synthetic facts; no model,
  embedding, search or scraping provider is constructed.
- Discovery, employer submission, scheduling and any other outbound job stay
  unexercised. The suite asserts `applications_submitted` remains `0`; a real
  submission is never attempted.
- The token saved in the browser is `sessionStorage` only and is discarded when
  the context closes.

## Troubleshooting

- `refusing to start: 127.0.0.1:18000 is already in use` — a previous run is
  still shutting down, or something else owns 18000. Stop that process; the
  suite will not reuse it.
- Frontend timeout — Next is warming up. The dev server gets 180 s; re-running
  after a cold `npm run build` in `frontend/` is usually enough.
- Missing `backend/.venv/bin/python` — create the backend virtualenv first; the
  config uses that interpreter explicitly.

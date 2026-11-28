# Fieldwork — local internship dashboard

Phase 6 core dashboard. All implementation and dependencies live in `frontend/`. The backend is a separate process; this app does not invoke model CLIs or application browser automation.

## Run locally

Use Node **22.12+, 24, or 26+**, matching the installed Vitest engine range. Next.js and React are pinned in `package-lock.json`.

```bash
cd frontend
npm ci
cp .env.example .env.local
npm run dev
```

Open **http://127.0.0.1:3100** (localhost also works). Both `dev` and `start` explicitly bind **127.0.0.1**. Start the existing backend separately on **127.0.0.1:8000**, following its instructions. Keep port 3100 free: backend CORS permits port 3100, so if Next selects another port, stop it and free 3100.

In **Settings**, paste the current contents of the backend's `data/.session_token`. Save & test validates it against `/api/profile/facts`. Restarting the backend rotates this token; paste the new value after a restart. The connection indicator means a token is saved, not a continuous backend health check.

`NEXT_PUBLIC_BACKEND_URL` defaults to `http://127.0.0.1:8000`. Only plain HTTP localhost/127.0.0.1 origins are accepted; credentials, paths, queries, and fragments are rejected. Change this public environment variable before building if needed. Never put a session token or provider key in environment variables or URLs.

## Functional screens

- **Overview:** real `/api/overview` counts, status distribution, and navigation into the workflow.
- **Discovery:** configured `/api/discovery/sources`, selected-source `/api/discovery/scan`, manual job intake (`POST /api/jobs`), filtered job list with pagination and filtered-reason visibility.
- **Matches:** company/role/location/status/minimum-score filters; job detail, deterministic recalculation, optional AI explanation, matched/missing skills, eligibility and full breakdown. Scores are suitability rankings, not hiring probabilities.
- **Resume:** multipart PDF/DOCX CV upload (10 MiB limit), fact edits/deletions, selection and confirmation using `/api/profile/facts` routes. Import can return queued work.
- **Review:** pending `/api/ai/tasks`, visible system/prompt/schema, manually supplied JSON output submission, and verified-answer CRUD at **`/api/answers`**. Follow-on fact checks are shown after refresh. No model CLI calls.
- **Documents:** open a role in Discovery/Matches, generate CV or cover letter, list versions, read payload/fact-check metadata via `/api/documents/{id}`, download available PDF/DOCX exports. Downloads fetch an authenticated blob before creating a short-lived object URL; they never navigate to an unauthenticated backend URL.
- **Tracker:** `/api/applications` filters, status/notes/interview/follow-up edits, and copy-only `/api/followups` drafts. Backend validation and transition conflicts are displayed. Notes-only edits omit unchanged status. `Approved` requires a dedicated verified preview gate; this dashboard does not implement that gate.
- **Analytics:** real `/api/analytics` totals, response rate definition, and status bars. No seeded activity or estimates.
- **Settings:** local session connection, nationality/paid-only/weights/AI threshold, application mode/threshold/cap/adapters and retention via GET/PUT `/api/settings`. Only matching/application/retention_days are written. Provider metadata is read-only. Paid-only and application mode are never changed automatically.

Missing endpoints show **Unavailable · pending backend support**. Network, authentication, validation and conflict errors remain visible. Empty screens do not invent data. Refresh explicitly reloads current records; there is no background polling. AI 202 responses are accepted and direct the user to Review.

## Privacy and limits

The backend token exists only in this tab's `sessionStorage`, is sent as `x-session-token`, and is never put in a URL or localStorage. Clear it in Settings. Fetches omit cookies, disable caching, and refuse redirects. All backend operations happen in the client; there is no token-bearing server proxy or server-rendered private data. No external fonts/images, third-party telemetry, provider API keys, analytics SDKs, image generation, or model CLI execution are included. Next telemetry is disabled in all run/build scripts.

This is a local single-user core UI. It does not submit applications, run ATS browser automation, send follow-up emails, configure provider secrets, or bypass approval/fact-check gates. Document read uses structured payload display rather than an office/PDF editor. Deletion operations act immediately; backend audit and validation rules govern records.

## Verify

```bash
npm test
npm run typecheck
npm run build
npm start
```

Vitest tests cover session-only token handling, header authentication, redirect policy, local-origin validation, errors, queue responses/submission, multipart upload, authenticated blob downloads, settings preservation, and tracker notes-only edits. React tests use mocked API responses; they do not prove external providers or real document rendering work.

Dependency setup checked `npm view` versions, engine/peer requirements, and installed package metadata locally. Next/Tailwind setup follows [Next installation](https://nextjs.org/docs/app/getting-started/installation) and [Tailwind Next.js installation](https://tailwindcss.com/docs/installation/framework-guides/nextjs). Dependencies are pinned; use `npm ci` for the reviewed versions.

Latest local validation: **12/12 Vitest tests passed**, TypeScript passed, and the optimized Next production build passed. Production Chromium smoke check: HTTP 200, all eight sections opened without page errors, and a 390px viewport had no horizontal overflow. An isolated real-backend TestClient check returned 200 with expected list/object shapes from all ten read endpoints listed above, and 403 without a session token. It used a temporary database under `frontend/`, without live provider/model execution or changes to user data. The preview server was stopped after validation. Live discovery, generated exports and provider behavior still depend on backend configuration and were not exercised end to end.

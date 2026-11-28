# Auto-apply: tick-to-apply workflow

Status: approved by the user on 2026-11-20 (updated 2026-11-27 for Batch 02: LinkedIn Easy Apply + Indeed Apply).
Supersedes the "no submission path" parts of [SUBMISSION_POLICY.md](SUBMISSION_POLICY.md).
Everything else in that policy stays in force.

## Rule

The user's tick is the approval. The agent finds, tailors, prepares and submits on its
own. The only human step is the review list: tick one, some or all, then "Apply".
Nothing is submitted without a user approval tied to the exact payload the user saw.

User decisions (2026-11-20, Batch 02 2026-11-27): a tick means full submit; unknown form questions get an
AI-drafted answer that the user approves in the review card; "tick all" starts every
ticked job; adapters Greenhouse, Lever, Ashby, SmartRecruiters, LinkedIn Easy Apply, and Indeed Apply;
LinkedIn/Indeed via company-site redirect (default) and opt-in logged-in Easy Apply / Indeed Apply using
manual login persistent profiles (`data/browser-profiles/<board>/`) throttled by `BOARD_DAILY_CAP = 3`.

## Use cases

1. Setup (once, user): upload CV, confirm facts, answer common questions once
   (visa status, start date, stipend, relocation). Stored as `VerifiedAnswer`.
2. Find (agent, scheduled): scan sources, dedup, drop ineligible (e.g. UAE-nationals-only), score.
3. Prepare (agent): tailor CV + letter (existing fact-checked pipeline); open the real form
   WITHOUT submitting; map every field; unknown required questions get an AI draft marked
   `source="ai_draft"`; store the exact payload + screenshot as an `ApplicationPreview`;
   move the application to `Ready for Review`.
4. Review (user, the only manual step): see job, score, CV, letter, every field (drafts
   highlighted), screenshot. Edit/remember answers, reject, tick some or all, press Apply.
5. Apply (agent): per ticked job reopen the form, rebuild the payload; if its hash differs
   from the approved one, send it back to review (approval voided). Else fill, upload,
   submit, save the confirmation page as a receipt, mark `Submitted`.
6. Needs you: CAPTCHA, login wall, email code, unsupported site or missing answer. The card
   shows the reason and the apply link; the user finishes manually and marks it done.
7. Track: applied list with date + receipt; follow-ups; manual interview/reject/offer.
8. Safety: never apply twice (one Application per job, consume-once approval), daily cap,
   spacing between submissions, global pause, audit log for every step, no unconfirmed facts.

## Hard limits (never build)

- No CAPTCHA solving, stealth/fingerprint spoofing, or bot-detection evasion.
- Never store platform passwords. Logged-in sites use a dedicated browser profile at
  `data/browser-profiles/<board>/` where the user logs in by hand.
- Never submit with an unapproved or stale payload. Never invent facts.
- Tests use only local fixture forms and fake providers; never real employer sites.

## Data contract

`ApplicationPreview` (new table, migration `0004_application_preview.py`, down_revision `"0003"`):

| field | type | note |
|---|---|---|
| id | int PK | |
| application_id | int FK application.id, index | many per application; newest wins |
| adapter | str | greenhouse, lever, ashby, smartrecruiters, linkedin, indeed, manual |
| apply_url | str | |
| payload_json | str | canonical JSON, see below |
| payload_sha256 | str | sha256 of `payload_json` |
| screenshot_path | str or None | relative to document root |
| blocker | str or None | captcha, login, email_code, unsupported, missing_answer, form_changed |
| receipt_path | str or None | confirmation screenshot after submit |
| created_at | datetime | |

Payload (canonical: `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`):

```json
{"adapter": "greenhouse", "apply_url": "https://...",
 "fields": [{"key": "first_name", "label": "First name", "required": true,
             "value": "...", "source": "fact|answer|ai_draft|document|user_edit"}],
 "files": [{"field": "resume", "kind": "cv", "document_id": 7, "sha256": "..."}]}
```

Invariants:
- A field with `required: true` and empty `value` makes `blocker="missing_answer"`; such a preview cannot be approved.
- `Approval.payload_sha256` must equal the newest preview's `payload_sha256` at approve time and at submit time.
- Approval is consumed exactly once: `UPDATE approval SET consumed_at=now WHERE id=? AND consumed_at IS NULL AND voided_at IS NULL`; rowcount must be 1, else do not submit.
- Only actor `user` creates approvals (existing tracker rule). Actor `system` consumes them.

## Work packages (one builder each, a checker after each, in this order)

| # | Package | Files (only these) | Done when |
|---|---|---|---|
| P1 | Preview + review API | new `application_preview.py`, `review_api.py`, migration 0004, `models.py`, `main.py` (include router), tests `test_review_api.py` | review list, edit field, approve (hash-bound, per id result), reject; approve refused for stale/missing/blocked previews; consume-once helper tested |
| P2 | Form preparation (no submit) | new `browser_forms.py` (adapters), `preparation.py`, fixture forms `backend/tests/fixtures/forms/{greenhouse,lever,ashby,smartrecruiters}.html`, `test_preparation.py` | each fixture form read and filled into a preview; answers matched from facts/VerifiedAnswer; unknown required gets ai_draft via `ai.run_task("draft_answer")`; CAPTCHA/login fixtures give blocker |
| P3 | Submit runner | new `apply_runner.py`, `test_apply_runner.py`, `settings.py` (add `paused`, `min_gap_seconds`, `smartrecruiters`/`linkedin` adapters) | fixture submit records receipt + Submitted; changed form voids approval and returns to review; daily cap, pause and consume-once tested; one worker at a time |
| P4 | Dashboard | `frontend/app/workspace.tsx`, `frontend/lib/{api,types}.ts`, `frontend/tests/*` | stage counters bar; review list with tick/tick-all/Apply; drafts highlighted; Needs-you and Applied lists with receipts |
| P5 | Discovery feeds + LinkedIn/Indeed | link follower (job URL to company ATS), opt-in logged-in Easy Apply adapter, `data/browser-profiles/<board>/` connect flow | redirects resolved on fixtures; Easy Apply off by default, BOARD_DAILY_CAP = 3 per board per day (`backend/src/internship_agent/board_apply.py:131`), stops at every checkpoint |
| P6 | Policy + docs | `docs/SUBMISSION_POLICY.md`, `README.md` | policy states the tick-to-apply rule and hard limits above |

Verification for every package: `cd backend && uv run pytest -q` (baseline 617 passed),
plus `npm test` in `frontend` for P4. A worker exiting 0 is not acceptance.

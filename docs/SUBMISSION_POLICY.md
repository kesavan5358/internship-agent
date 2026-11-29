# Employer Submission Policy

Status: In force from 2026-11-20 (updated 2026-11-27 for Batch 02 LinkedIn Easy Apply & Indeed Apply). Applies to every employer application this project produces, prepares, reviews, or records.

## 1. Core Rule: Tick-to-Apply Workflow

The user's tick is the explicit submission approval. The agent finds, tailors, prepares, and inspects application forms autonomously, but no employer submission can occur without explicit human approval bound to the exact payload the user inspected.

- **Tick = approval of exact payload hash**: Each tick in the review dashboard approves an exact payload SHA-256 hash. The approval row records `payload_sha256` matching the newest `ApplicationPreview`.
  - Citation: `backend/src/internship_agent/application_preview.py` (`approve()` binds approval to `preview.payload_sha256`)
  - Citation: `backend/src/internship_agent/review_api.py` (`POST /api/review/approve` requires and validates `payload_sha256`)
  - Citation: `docs/AUTO_APPLY.md:9-11` (rule: "The user's tick is the approval... Nothing is submitted without a user approval tied to the exact payload the user saw")

- **Approval consumed once, right before submit click**: Approval rows are strictly single-use. The submit runner validates and consumes the approval row atomically immediately before triggering the browser's form submission button. If the claim cannot be consumed (already consumed or voided), the submission is aborted.
  - Citation: `backend/src/internship_agent/application_preview.py` (`consume_approval()` sets `consumed_at` atomically where `consumed_at IS NULL` and `voided_at IS NULL`)
  - Citation: `backend/src/internship_agent/apply_runner.py` (`claim()` in `submit_one` consumes approval right before browser submission)
  - Citation: `backend/src/internship_agent/apply_runner.py` (`submit_form` executes `before_submit()` claim callback directly before locating and clicking the submit button)

- **Changed form, stale preview, or blocker voids approval and returns to review**: If the live ATS or board form fields have changed since preview generation, if associated document files/hashes were modified, or if an inspection blocker is detected, the runner refuses to submit, voids any pending approval, records the reason, and returns the application to `Ready for Review`. Under P3 repair behaviour, `fill_failed` (input/select interaction failure) and `receipt_dir_unsafe` (symlinked or insecure receipt path) also return the application to review before any approval is claimed.
  - Citation: `backend/src/internship_agent/apply_runner.py` (`_back_to_review()` reverts application status to `Ready for Review` with blocker detail)
  - Citation: `backend/src/internship_agent/apply_runner.py` (Step 1: checks `preview.payload_sha256 == approval.payload_sha256`; on mismatch or blocker returns to review)
  - Citation: `backend/src/internship_agent/apply_runner.py` (Step 3: checks document existence and file SHA-256 match; returns to review on mismatch)
  - Citation: `backend/src/internship_agent/apply_runner.py` (`receipt_dir_unsafe` returns application to review before claim is invoked)
  - Citation: `backend/src/internship_agent/apply_runner.py` (Step 5: `blocked`, `form_changed`, or `fill_failed` status returns application to review)
  - Citation: `backend/src/internship_agent/apply_runner.py` (verifies live form shape `(key, label, required)` matches preview payload shape)
  - Citation: `backend/src/internship_agent/apply_runner.py` (`submit_form` returns `fill_failed` before claim callback if form fields fail to fill)

- **Unconfirmed submit moves to Needs You and is never retried**: If a submission was dispatched but post-submit verification does not conclusively detect confirmation, the application moves to the `Needs you` outcome and is never automatically retried to avoid duplicate applications. `is_confirmed()` requires the final URL to differ from the form URL and match `CONFIRM_URL` (`/confirmation`, `/confirmed`, `/thank-you`, `/thanks`, `/success`, `/submitted`, `/application-received`, or `?submitted=true` / `?success=true` / `?applied=1`), or the page body to contain a confirmation phrase such as "thank you for applying", "application submitted", or "application received". It returns False when a blocker is present, when visible field errors exist (`[aria-invalid=true]`, `.error`, `.field-error`, `.invalid-feedback`), when the submit button is still visible, or when the final URL looks like `login`/`signin`/`sso`/`oauth`/`error`. A form-less confirmation page is not treated as an `unsupported` blocker.
  - Citation: `backend/src/internship_agent/apply_contracts.py` (`is_confirmed`, `CONFIRM_URL`, `CONFIRM_PHRASES`, `BAD_URL`)
  - Citation: `backend/src/internship_agent/apply_runner.py` (handles `unconfirmed` outcome, records receipt screenshot, audits `submit_unconfirmed`, returns `needs_you`)
  - Citation: `backend/src/internship_agent/apply_runner.py` (`submit_form` collects blocker, visible errors, visible submit button, then calls `is_confirmed()`)
- **Board wizards use the same rule**: `board_apply._check_submission_success(page, board, form_url)` calls `is_confirmed()` and vetoes CAPTCHA/MFA/login blockers, visible validation errors, a still-visible submit button and `BAD_URL` redirects before any board success indicator; a bare "success" or "thank you" never confirms.
  - Citation: `backend/tests/test_board_apply.py` (`test_check_submission_success_rules`)

- **Claimed payload is recorded even if a newer preview arrives**: The system-submit gate in `tracker.transition` accepts the transition when *any* unblocked preview for the application stores the claimed payload hash, so a preview created after the user's approval (or after the click) cannot invalidate the payload that was actually submitted. The consumed, non-voided approval for the same hash remains mandatory.
  - Citation: `backend/src/internship_agent/tracker.py` (claimed-payload preview lookup plus consumed approval check)

- **Record failure after the click moves to Needs You as `submit_record_failed`**: The receipt path and the `Submitted` transition commit atomically. If that record fails, the receipt write is rolled back, a `submit_unconfirmed` audit row with `record_failed` detail is committed, and the runner returns `RunResult(app_id, "needs_you", "submit_record_failed")`; because the approval is already consumed it is never retried.
  - Citation: `backend/src/internship_agent/apply_runner.py` (atomic receipt + transition, rollback, committed audit, `submit_record_failed`)

- **Consumed approval is terminal for automation**: Once any approval is consumed, `approve()`, `POST /api/review/{id}/prepare`, field edits/drafts, document generation/resume, and any `Approved` -> `Ready for Review` transition (from any caller, enforced in `tracker.transition`) are refused with a 409 or `IllegalTransition`.
  - Citation: `backend/src/internship_agent/tracker.py` (`has_consumed_approval()` and the guard in `transition()`)
  - Citation: `backend/src/internship_agent/application_preview.py` (`has_consumed_approval()`; guards in `edit_field()` and `approve()`)
  - Citation: `backend/src/internship_agent/review_api.py` (409 guards in `draft_field()` and `prepare()`)
  - Citation: `backend/src/internship_agent/documents.py` (`_invalidate()`, `generate_document()`, `resume_document()`)
  - Reconciliation: the user checks the employer portal; if the submission went through, PATCH status `Submitted`; if not, apply manually on the portal and then mark `Submitted`. There is no automated retry or reset path.

- **Post-claim browser crash moves to Needs You as submit_unconfirmed and is never retried**: If browser execution raises an exception after the approval claim has already succeeded (`claimed["v"] is True`), the runner records an audit log entry for `submit_unconfirmed` with the exception text, leaves the application status as `Approved`, and returns `RunResult(app_id, "needs_you", "submit_unconfirmed")`. Because the approval was already consumed, subsequent runner iterations will never re-select or retry the application, and `GET /api/review/needs-you` lists the application with reason `submit_unconfirmed`. If an exception occurs before the claim (`claimed["v"] is False`), `submit_error` is audited, approval remains unconsumed, and the application is flagged as `needs_you`.
  - Citation: `backend/src/internship_agent/apply_runner.py` (`browser_submit`/`board_submit` exception after claim audits `submit_unconfirmed`, returns `needs_you`, never retried)

## 2. Throttling, Concurrency & Safety Controls

The execution environment enforces hard limits on submission velocity and concurrency:

- **Single runner lock**: Submissions are serialized by an exclusive process lock (`.apply-runner.lock` via non-blocking `fcntl.flock`). Multiple concurrent runner invocations fail immediately with `RunnerBusy`.
  - Citation: `backend/src/internship_agent/apply_runner.py` (`fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)`)

- **Graceful stop finishes the current submit**: `apply_runner._stop` is checked at the top of every runner iteration and after the minimum-gap wait. `apply_runner.submit_in_progress` is set inside `submit_one` `claim()` once `consume_approval` succeeds and cleared in `run_pending` finally after `submit_one` returns, so the outcome and receipt commit finish inside the window. `automation.sigterm_handler` sets `_stop` and raises `SystemExit(128+signum)` unless `submit_in_progress` is set. The API lifespan calls `apply_runner.shutdown(timeout=120)`, and `scripts/systemd/internship-autopilot.service` sets `TimeoutStopSec=130s` so systemd outlasts the drain.
  - Citation: `backend/src/internship_agent/apply_runner.py` (`submit_in_progress`, `run_pending`, `shutdown`)
  - Citation: `backend/src/internship_agent/automation.py` (`sigterm_handler`)
  - Citation: `backend/src/internship_agent/main.py` (`lifespan`)
  - Citation: `backend/tests/test_automation.py` (SIGTERM tests, `test_run_pending_clears_submit_in_progress_after_submit`)

- **Paused global switch**: The `paused` configuration flag instantly halts all pending submission processing.
  - Citation: `backend/src/internship_agent/settings.py` (`paused: bool = False`)
  - Citation: `backend/src/internship_agent/apply_runner.py` (stop check then `if getattr(settings, "paused", False): break`)

- **Daily cap**: Submissions are strictly bounded by `daily_cap` (default 10) per UTC calendar day.
  - Citation: `backend/src/internship_agent/settings.py` (`daily_cap: int = Field(default=10, ge=1, le=100)`)
  - Citation: `backend/src/internship_agent/apply_runner.py` (counts `Status.SUBMITTED` events since UTC midnight; halts when cap reached)

- **Minimum gap spacing**: The runner enforces a mandatory wait interval (`min_gap_seconds`, default 300s) between consecutive employer submissions.
  - Citation: `backend/src/internship_agent/settings.py` (`min_gap_seconds: int = Field(default=300, ge=0, le=86400)`)
  - Citation: `backend/src/internship_agent/apply_runner.py` (computes elapsed time since last submit event and sleeps for remaining duration)

- **Enabled adapters defaults to mock only**: Only explicitly enabled adapters in `settings.application.enabled_adapters` may submit forms. By default, only `"mock"` is enabled. Any application targeting an un-enabled adapter is skipped and flagged as `needs_you`.
  - Citation: `backend/src/internship_agent/settings.py` (`enabled_adapters: list[...] = Field(default_factory=lambda: ["mock"])`)
  - Citation: `backend/src/internship_agent/apply_runner.py` (checks adapter against `settings.enabled_adapters`; returns `needs_you` with reason `adapter_disabled`)

## 3. Hard Safety Limits (Never Built)

In accordance with project ethics and security constraints:

- **No CAPTCHA solving, stealth, or fingerprint evasion**: The system never circumvents CAPTCHAs, bot detections, Cloudflare turnstile, or anti-automation challenges. Detecting any challenge immediately halts automation and flags the application as blocked.
  - Citation: `docs/AUTO_APPLY.md:38-45` ("Hard limits (never build): No CAPTCHA solving, stealth/fingerprint spoofing, or bot-detection evasion")
  - Citation: `backend/src/internship_agent/browser_forms.py` (`detect_blocker()` halts immediately on `recaptcha`, `hcaptcha`, `turnstile`, etc.)

- **No stored credentials or passwords**: The agent never prompts for, stores, or transmits user passwords for job portals.
  - Citation: `docs/AUTO_APPLY.md:41-42` ("Never store platform passwords. Logged-in sites use a dedicated browser profile where user logs in by hand")
  - Citation: `backend/src/internship_agent/browser_forms.py` (detects visible password fields and classifies them as `login` blockers)

- **No invented facts**: AI answer drafting is strictly constrained to confirmed candidate facts. If confirmed profile facts cannot support an answer, the field is left blank, resulting in a `missing_answer` blocker that requires human review.
  - Citation: `docs/AUTO_APPLY.md:44` ("Never submit with an unapproved or stale payload. Never invent facts")
  - Citation: `backend/src/internship_agent/preparation.py` (`draft_answer()` trusted prompt: "Never invent or assume facts. If confirmed facts do not support an answer, return an empty string")

## 4. Job Boards & Feeds: Link Following & Opt-In Board Apply

- **LinkedIn & Indeed via company ATS links (default)**: Job postings from aggregated boards (`linkedin.com`, `indeed.com`, `ae.indeed.com`) are processed primarily by resolving the company's external ATS apply link (Greenhouse, Lever, Ashby, SmartRecruiters). Resolved ATS links always take precedence.
  - Citation: `backend/src/internship_agent/link_follower.py` (`BOARD_HOSTS = ("linkedin.com", "www.linkedin.com", "indeed.com", "www.indeed.com", "ae.indeed.com")`)
  - Citation: `backend/src/internship_agent/link_follower.py` (`_is_ats_url()` helper at lines 25-32 requires HTTPS scheme; `ats_url_in()` at 99-134 scans `<a href>`, `<link>`, and `<script>` tags, unwrapping `url=`, `dest=`, `u=` redirect wrappers)
  - Citation: `backend/src/internship_agent/link_follower.py` (`resolve_apply_url()` follows up to `max_hops` board pages to find external company ATS; halts on login wall or captcha)
  - Citation: `backend/src/internship_agent/preparation.py` (`prepare_application()` resolves board URL to external ATS link and uses resolved adapter for form snapshotting)
- **Opt-in LinkedIn Easy Apply and Indeed Apply**: When a board posting does not resolve to an external ATS link and the board adapter is explicitly enabled in settings (`settings.application.enabled_adapters`), the multi-step board engine processes the application under strict safety rules:
  - **Manual login only, no stored credentials**: The user logs in by hand using `scripts/browser_login.py <linkedin|indeed>`. Passwords are never stored or typed by the agent; the dedicated browser profile (`data/browser-profiles/<board>/`, mode 0700) keeps the session cookies created by the user's own manual login. The agent and scripts never read, print, copy, or export cookies or storage; deleting that folder logs the agent out.
    - Citation: `scripts/browser_login.py` (`main()` validates board, verifies 0700 profile, launches browser, prompts user to log in by hand)
    - Citation: `backend/src/internship_agent/board_apply.py` (`check_profile()` enforces directory existence, 0700 mode, non-symlink, and confines path to data directory)
    - Citation: `backend/src/internship_agent/apply_runner.py` (`submit_one()` verifies profile safety before launching any browser; reverts to review on failure)
  - **Blockers return to review**: Any occurrence of a login wall, CAPTCHA, MFA checkpoint, profile permission issue, profile lock, missing answer, or unsupported widget immediately halts execution, voids any pending approval, and returns the application to `Ready for Review` with the appropriate blocker reason.
    - Citation: `backend/src/internship_agent/board_apply.py` (`detect_blocker()` detects login walls, CAPTCHAs, and MFA challenges)
    - Citation: `backend/src/internship_agent/preparation.py` (unresolved board jobs with profile failure save blocker `login` or `profile_unsafe` without launching browser)
    - Citation: `backend/src/internship_agent/apply_runner.py` (runner reverts `blocked`, `form_changed`, or `fill_failed` outcomes back to review)
  - **Preview never submits**: Form preparation during preview inspects multi-step wizard fields up to 10 steps, drafts or maps answers solely to advance steps for preview generation, captures a review screenshot, and discards/cancels the application modal or tab. It never clicks a submit-type button.
    - Citation: `backend/src/internship_agent/board_apply.py` (`read_board()` extracts fields across steps and discards application; never submits)
    - Citation: `backend/src/internship_agent/preparation.py` (`prepare_application()` prepares board preview with step keys and payload `kind`/`options`)
  - **Daily board cap**: In addition to the global `daily_cap` and `min_gap_seconds`, submissions are strictly throttled by `BOARD_DAILY_CAP = 3` per board per calendar day. Further submissions are deferred while keeping the application approved.
    - Citation: `backend/src/internship_agent/board_apply.py` (`BOARD_DAILY_CAP = 3`)
    - Citation: `backend/src/internship_agent/apply_runner.py` (`run_pending()` checks board submissions today; defers 4th+ app with audit `submit_deferred "board_cap"`)
  - **Fixtures != live proof**: All automated test suites run strictly against offline local HTML fixtures (`backend/tests/fixtures/boards/`) with routed Playwright contexts (stray requests asserted 0). Passing fixture tests do not guarantee compatibility with live, evolving job board layouts; live validation requires manual verification by the user.
    - Citation: `backend/tests/test_board_apply.py` (`make_routed_context()` routes all requests to fixture files; asserts stray requests count is 0)
    - Citation: `backend/tests/test_board_wiring.py` (`test_9_e2e_fixture_linkedin_flow` validates complete end-to-end flow using local fixtures only)

## 5. Compatibility & Testing

- **Default Application Mode**: The default `application.mode` remains `review` (`backend/src/internship_agent/settings.py`). Settings reads never rewrite disk JSON files (`backend/src/internship_agent/settings.py` `load_settings` reads without writing).
- **Verification Suites**:
  - `backend/tests/test_submission_policy.py`: Pins defaults, legacy settings handling, and approval-gated system submit rules.
  - `backend/tests/test_link_follower.py`: Validates redirect unwrapping, direct ATS links, Easy Apply rejection, login wall detection, non-board URL handling, max hops enforcement, and HTTP rejection.
  - `backend/tests/test_preparation.py`: Tests preview generation, resolved URL handling, and unsupported board job fallbacks.
  - `backend/tests/test_board_apply.py`: Tests LinkedIn modal and Indeed multi-page wizard reading, step field extraction, submission, blockers, and profile validation.
  - `backend/tests/test_board_wiring.py`: Tests board preview preparation, adapter enabling, profile checks, submit routing, board daily cap, and end-to-end fixture flow.
  - Run via: `cd backend && uv run pytest -q tests/test_link_follower.py tests/test_preparation.py tests/test_submission_policy.py tests/test_board_apply.py tests/test_board_wiring.py`

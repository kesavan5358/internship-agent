# Internship Agent

A local-first, fail-closed, auditable human-in-the-loop job application platform. It treats LLM output and Playwright browser automation as untrusted execution: nothing reaches an employer without a user approval bound to the exact payload, and every uncertain outcome stops for a human.

## Engineering invariants

| Invariant | Enforced in | Proved by |
|---|---|---|
| Single-use approvals bound to `payload_sha256` | `backend/src/internship_agent/application_preview.py` (`approve`, `consume_approval`), consumed in `apply_runner.submit_one` `claim()` right before the click | `backend/tests/test_submission_policy.py`, `backend/tests/test_apply_runner.py` |
| 409 reconciliation once consumed: approve, prepare, field drafts and document edits are refused | `review_api.py`, `tracker.has_consumed_approval`, `documents._invalidate` | `backend/tests/test_review_api.py::test_approve_blocked_after_consumed_approval` |
| Atomic `SUBMITTED` + receipt screenshot in one transaction; on failure rollback, a committed `AuditLog` row (`submit_record_failed`) and Needs You triage, never a retry | `apply_runner.submit_one` | `backend/tests/test_apply_runner.py::test_22_record_failure_rolls_back_and_audits_committed`, `backend/tests/test_apply_runner.py::test_18_browser_submit_exception_after_claim_unconfirmed` |
| Strict post-click confirmation: CAPTCHA/MFA/login walls, visible validation errors, a still-visible submit button and error/login redirects all veto; a bare thank-you never confirms | `apply_contracts.is_confirmed`, shared by `apply_runner.submit_form` and `board_apply._check_submission_success` | `backend/tests/test_board_apply.py::test_check_submission_success_rules`, `backend/tests/test_apply_runner.py::test_9_unconfirmed` |
| Redirect SSRF guard while resolving apply links: HTTPS-only ATS hosts, board allowlist, bounded hops, private hosts blocked | `link_follower.py` | `backend/tests/test_link_follower.py::test_default_fetch_blocks_redirect_to_private_host` |
| PII and path redaction in logs, errors and AI calls | `security.redact`, logging filter | `backend/tests/test_security.py::test_redacts_pii`, `backend/tests/test_security.py::test_logging_filter_redacts_message_and_args`, `backend/tests/test_document_privacy.py` |
| Local-only surface: 127.0.0.1 binds, CORS limited to the 3100 dashboard, per-launch session token | `main.py` | `backend/tests/test_app.py` (`test_binds_loopback_only`, `test_token_required_everywhere_except_health`) |
| Hardened unattended runs: SIGTERM drain finishes an in-flight submit (`apply_runner.submit_in_progress`), systemd `TimeoutStopSec=130s` outlasts the 120 s runner join | `automation.sigterm_handler`, `scripts/systemd/internship-autopilot.service` | `backend/tests/test_automation.py` |

## Verification

CI (`.github/workflows/ci.yml`) runs 981 backend pytest tests including real LibreOffice PDF rendering (`libreoffice-writer` installed in CI), 46 Vitest frontend tests, and Playwright E2E (`e2e/dashboard.spec.ts`, `e2e/smoke.spec.ts`). See [TESTING.md](TESTING.md), [SECURITY.md](SECURITY.md), [ARCHITECTURE.md](ARCHITECTURE.md), [docs/SUBMISSION_POLICY.md](docs/SUBMISSION_POLICY.md).

## Install locally

Run from the repository root on Linux. Required: Bash 4.3+, Python 3.13+, `uv`,
Node.js matching `frontend/package.json` (22.12+, 24.x, or 26+), npm, `setsid`
and `flock` from util-linux. LibreOffice (`soffice`) is needed for PDF export.
AI operations need the existing Codex CLI ChatGPT login; no API key is required.
`config/ai.toml` tries the Codex CLI first and falls back to the Claude CLI; both use existing subscription logins, no API keys.

These installation commands can download dependencies; the launcher itself
does not install anything:

```bash
(cd backend && uv sync --locked)
(cd frontend && npm ci)
uv venv --python 3.13 agent-harness/.venv
uv pip install --python agent-harness/.venv/bin/python -e ./agent-harness
```

The harness is editable: changes in `agent-harness/` are used directly. No root
`.env` file is needed. [.env.example](.env.example) documents the public loopback
URLs; it holds no secrets and the launcher does not source it.

## Start and connect

```bash
./scripts/start.sh
```

Keep that terminal open. The launcher starts the backend at
<http://127.0.0.1:8000> and the dashboard at <http://127.0.0.1:3100>. Both ports
must be free; it fails on an occupied port and never kills an existing listener.
Wait for both services to report ready, then open the dashboard.

Open the local file `data/.session_token` in your editor and manually copy its
current contents into **Settings → Backend session token → Save & test
connection**. This is a local session token, not an AI API key. The backend
replaces it on every startup, so paste the new value after each restart. The
dashboard stores it in the current tab's `sessionStorage` and sends it only in
the `x-session-token` header. Keep it out of logs, URLs, screenshots and source
files. The launcher prints only the file path, never its contents.

The CLI reads the same local token file automatically. Once the backend is
running, these commands make local HTTP requests:

```bash
agent-harness/.venv/bin/cli-anything-internship-agent --json health
agent-harness/.venv/bin/cli-anything-internship-agent --json jobs list --limit 10
```

Document generation/explanation can call Codex; discovery scans can fetch
external sources. Starting the services does not trigger those operations.
Review the relevant workflow before requesting them.

### Mobile preview (opt-in)

Run `ENABLE_API_PROXY=1 ./scripts/start.sh`; the dashboard then proxies `/api/*` to the backend (`frontend/next.config.ts` rewrites), so a phone reaching only port 3100 through a port forward works; both servers still bind 127.0.0.1 and the session token is still required. Off by default.

## Stop and check

Press **Ctrl-C** in the launcher terminal, or run from another terminal:

```bash
./scripts/stop.sh
```

The launcher handles INT, TERM, HUP and normal exit, sends TERM only to the
process groups it spawned, waits up to ten seconds, then forces remaining
children to exit. If either service exits, it stops the other. `stop.sh` checks
the recorded launcher's process birth time before signaling it; it never
searches for processes by name or port. SIGKILL or a machine crash cannot run
cleanup; inspect any survivors manually before restarting.

Offline launcher checks (no services or provider calls):

```bash
bash -n scripts/start.sh scripts/stop.sh
./scripts/start.sh --help
./scripts/stop.sh --help
```

`scripts/doctor.sh` is a legacy multi-provider check whose default path invokes
Claude as well as other AI CLIs. It is **not run by the launcher** and was not
run for this batch. Do not run its default path under the current Codex-only
policy. `SKIP_AI=1` skips its AI checks, but its dependency/browser checks can
still invoke package tools; it is not the offline verification above.

## Autopilot

Autopilot runs unattended discovery scans, suitability evaluations, tailored CV
and cover letter document generation, and form preparation up to the review stage.
Nothing is ever submitted without the user's tick: the submit runner processes only
applications that have already been explicitly approved by the user. When
applications are paused in settings, submit execution is skipped while discovery
and preparation continue to run.

Run a single cycle manually:

```bash
uv run --project backend python scripts/run_automation.py --once
```

Install the systemd timer for automatic background cycles every 3 hours between
08:00 and 22:00 (Asia/Dubai):

Your own separate decision: turning on the timer starts unattended runs. No batch or agent runs this; do it only when you choose to.

```bash
cp scripts/systemd/internship-autopilot.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now internship-autopilot.timer
```

## Auto-apply

Applications follow the strict tick-to-apply workflow: the agent discovers, evaluates, tailors documents, and prepares live form snapshots, but no employer submission can occur without explicit human approval for the exact payload. Submissions are single-use, rate-limited, and automatically voided if live forms or documents change. See [Employer Submission Policy](docs/SUBMISSION_POLICY.md) and [Auto-apply Specification](docs/AUTO_APPLY.md).

## LinkedIn / Indeed apply

LinkedIn Easy Apply and Indeed Apply are opt-in multi-step wizard adapters. They require a one-time manual login by hand and explicit activation in settings.

### Manual login command
```bash
uv run python scripts/browser_login.py linkedin
uv run python scripts/browser_login.py indeed
```
The script opens a visible browser window, prompts you to log in by hand, waits for you to press Enter, and saves the session to a restricted `0700` profile in `data/browser-profiles/<board>/`. No credentials or passwords are ever stored or read.

### Enable adapter
In **Settings → Enabled adapters**, enable `linkedin` and/or `indeed`. They remain disabled by default.

### Live-validation steps
1. Run `uv run python scripts/browser_login.py linkedin` (and `indeed`), log in by hand.
2. Enable the adapter in Settings.
3. Prepare one real job: inspect fields and screenshot in the Review tab; verify nothing is submitted (LinkedIn/Indeed may retain a draft).
4. When YOU decide to go live, tick one real application yourself and watch it; this is your explicit final-submission authorization; nothing was submitted to a real employer during development. Automated tests prove behavior against offline HTML fixtures only; fixtures are not proof of live compatibility.

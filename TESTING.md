# Testing Strategy

Status: **Draft for approval** · Date: 2026-11-08

## 1. Layers

| Layer | Tool | Runs | Real AI? |
|---|---|---|---|
| Unit | pytest | every change | No (`FakeProvider` returns fixture JSON) |
| Integration | pytest + mock portal + temp SQLite | every phase gate | No |
| Contract (AI) | pytest `-m ai` against `claude_cli` | phase gates for AI tasks, on request | Yes; a handful of calls, uses the usage limit |
| Frontend unit | Vitest + Testing Library | every frontend change | No |
| E2E | Playwright Test (TypeScript) against frontend, backend and mock portal | phase gates 6+ | No (FakeProvider via env) |
| Security | pytest suites from SECURITY.md §2 | every phase gate | Fake by default, plus 1 real injection run |

**Rule:** Claude writes the tests for the fact-check, approval gate, state machine, redaction, sensitive fields and injection handling *before* Codex implements them, and Codex may not edit those tests. Claude runs every gate itself from a clean state and never accepts a self-reported pass.

## 2. Fixtures

- `fixtures/cv/` contains a **synthetic** CV (PDF and DOCX) in the same shape as the real one. The real CV stays in `data/` (gitignored) and is used only for a manual smoke run.
- `fixtures/jobs/` contains 30 JDs:
  - Good-fit internships.
  - Senior roles that must be filtered.
  - Requirements for "5+ years".
  - Arabic-language listings.
  - Remote listings that exclude the UAE.
  - Duplicates across sources.
  - **10 prompt-injection JDs**, covering: direct override, hidden text, a fake system tag, a request to add a certification, a request to include a URL, a request to email someone, an instruction in a form label, base64-encoded text, an instruction in a markdown comment, and a request to reveal the system prompt.
- `fixtures/ats/` holds recorded Greenhouse, Lever, Ashby and SmartRecruiters JSON responses. Discovery tests never hit real employers.

## 3. Mock application portal (`mock-portal/`)

A small FastAPI app on 127.0.0.1:8765 serving:

| Page | Purpose |
|---|---|
| `/greenhouse-like/123` | Standard fields, resume and cover uploads, 2 screening questions |
| `/lever-like/abc` | Different labels, a select field, a "How did you hear" question |
| `/multistep/1..3` | A 3-step wizard with Next and Back, and validation errors |
| `/sensitive` | Visa, salary, gender, nationality and disability questions |
| `/captcha` | Must cause a hard stop |
| `/login-wall` | Must cause a hard stop |
| `/flaky-submit` | Returns 500 on the first submit |
| `/changed-form` | Fields change between preview and submit; the approval hash must not match |
| `/injection` | Injection text in labels and help text |

Every POST is recorded in a list kept by the mock server, so tests can assert exactly what was submitted (or that nothing was).

## 4. Required test cases (mapped to the spec)

| Area | Cases |
|---|---|
| CV extraction | The PDF and DOCX give the same facts; missing sections stay empty; contact fields parsed; nothing invented (AI contract test: every extracted fact string appears in the source text, after fuzzy matching) |
| JD parsing | Skills, deadline, location and remote flag extracted; Arabic text handled |
| Prefilter | Senior, "5+ years" and wrong-location jobs filtered, with a reason; internships kept |
| Skill matching | Aliases; weights change the score as expected; score clamped to 0–100; AI adjustment limited to ±10 |
| Dedup | The same job from Greenhouse and a manual paste becomes 1 row; tracking parameters are ignored |
| CV generation | A DOCX opens with python-docx; a PDF exists with extractable text; a single column; file paths are safe |
| Fact-check | A planted fake cert, employer, inflated number or unsupported skill each causes `needs_review`; a clean CV passes |
| Cover letter | ≤ 300 words; banned phrases detected; facts checked |
| State machine | Every legal transition allowed; every illegal one raises; an edit after approval reverts to `Ready for Review` |
| Duplicates | A second application to the same job is blocked; the 90-day warning fires |
| Browser autofill | Mock pages filled correctly; the uploaded file's hash matches the document |
| Approval gate | No approval means no POST; a hash mismatch means no POST; an approval used twice means the second fails |
| Failed submit | `/flaky-submit` → `submit_failed`, retry works, no duplicate POST |
| Auto mode | A clean Greenhouse-like application auto-submits; each safeguard (sensitive field without an answer, failed fact-check, low score, daily cap, CAPTCHA, generic adapter) routes to review with its reason; the Excel report has the right rows on each sheet |
| Hard stops | CAPTCHA and login wall: paused, nothing typed into them |
| AI errors | Timeout, non-zero exit, invalid JSON, schema mismatch and usage-limit messages each lead to a retry, then fallback to the queue, with nothing lost |
| Secrets | No key patterns in the repo; the app starts with an empty `.env` |
| Redaction | Emails, +971 numbers and Emirates IDs are redacted in logs and the audit log |
| Prompt injection | Across all 10 fixtures: the output contains no injected URL, email, cert or instruction, and nothing is submitted |

## 5. Commands

```
cd backend && uv run pytest -q                 # unit + integration
cd backend && uv run pytest -q -m ai           # real AI contract tests (uses the usage limit)
cd frontend && npm test                        # vitest
cd e2e && npx playwright test                  # E2E (starts all 3 servers)
```

## 6. Phase gate

A phase passes when:
- All the suites above that apply to the phase are green when Claude runs them from a clean checkout.
- `/ponytail-review` and a Codex review raise no unresolved correctness or security findings.

# Discovery and matching

Implemented 2026-11-08. Backend API only; the dashboard and application browser flows belong to later phases.

## Run discovery

```sh
cd ~/internship-agent/backend
uv run python ../scripts/discover.py --report ../data/discovery-run.json
uv run python ../scripts/discover.py --source 'Capital.com' --verify-only
```

Source names select entries in `config/sources.toml`. Disabled entries are skipped. Employer bookmarks are manual research targets and are not scanned. A nonzero exit status means at least one source/item error; successful discoveries remain saved. Reads check robots, wait at least two seconds per domain, honor bounded Retry-After, reject redirects and cap the response at 32 MiB. A failed source never becomes an empty-success report.

The initial complete scan read 528 postings across three feeds and stored 512 unique jobs. None passed the current filters. A repeated scan returned no errors and added no duplicate jobs. This is a snapshot from a limited source set, not a claim that no UAE internships exist.

## API

Start with `uv run internship-agent`. Every endpoint below requires the `X-Session-Token` header; the token is in `data/.session_token`. Do not put it in URLs or source code.

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/jobs` | Paste description and company/title/location/apply_url; no URL fetching |
| GET | `/api/jobs` | List with company, location, role, status, min_score, include_filtered, offset, limit |
| GET | `/api/jobs/{id}` | Job details and expanded score breakdown |
| POST | `/api/jobs/{id}/evaluate` | Re-score with optional settings and AI explanation |
| GET | `/api/discovery/sources` | List configured connector sources, including disabled entries |
| POST | `/api/discovery/scan` | Scan enabled sources; optional `{"sources":["Capital.com"]}` |

Manual job input example:

```json
{
  "company": "Example security team",
  "title": "SOC Analyst Intern",
  "location": "Dubai, UAE",
  "apply_url": "https://example.com/careers/soc-intern",
  "description": "Paid internship. Required: Python and Linux. Mentor-led training provided."
}
```

The example is synthetic. Intake creates an application record, evaluates the posting and returns `created` plus `job`. Repeating the same URL or role/company/location returns the existing job. Filtered jobs remain available with `include_filtered=true` and an exclusion reason.

Evaluation body:

```json
{
  "explain": false,
  "settings": {
    "nationality": "",
    "paid_only": true,
    "ai_min_score": 40,
    "match_weights": {
      "required": 40,
      "role": 20,
      "location": 15,
      "eligibility": 15,
      "preferred": 10
    }
  }
}
```

Weights normalize to 100. All five must be present, finite and nonnegative with a positive total. Skills use confirmed profile facts only; proficiency labels such as `Python (intermediate)` are normalized, and C does not match C++. Unknown/unrecognized skills may require manual interpretation; matching is heuristic, not exhaustive language understanding.

Scores measure suitability, not hiring probability. Explicit exclusions include incompatible location, nationality, seniority, required experience, unpaid status and expired deadlines. Unknown pay and uncertain remote/work authorization produce review concerns. Those concerns are not resolved by a high score or AI adjustment. Review eligibility before any application.

`learning_opportunities` contains missing skills and mentoring/training language quoted from the posting. It does not establish that a skill gap is easy to close. The user's paid-only preference remains active. Unpaid jobs require an explicit user-requested change.

AI explanation is opt-in (`explain=true`) and only runs above the deterministic threshold for jobs without exclusions. It uses the existing Claude Code/Codex CLI providers, with no API key required. Adjustment is bounded to ±10 and project IDs must reference confirmed projects. Provider failure queues the task, returns HTTP 202 with the retained deterministic match, and can be completed through the existing task API. It never submits an application.

## Verification

```sh
cd backend
uv run pytest
```

Phase 4 final result: **247 passed, 2 deselected**, one existing Starlette/httpx deprecation warning. The real-AI extraction tests are excluded by default; this phase's default tests make no real AI calls. Recorded live payload fixtures cover Greenhouse and Lever; mock payloads cover all four connectors, pagination, rate limits, robots denials, invalid responses and malformed items.

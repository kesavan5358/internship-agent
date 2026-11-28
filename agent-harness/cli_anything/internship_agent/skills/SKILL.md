---
name: cli-anything-internship-agent
description: Operate the local Internship Agent HTTP backend to inspect jobs, evaluate matches, generate and download documents, handle queued AI tasks, and scan configured sources.
---

Use the running local backend. Install this harness with `pip install -e agent-harness`.
Run `cli-anything-internship-agent --json health` first. The URL defaults to
http://127.0.0.1:8000; INTERNSHIP_AGENT_URL or --url overrides it, restricted to
HTTP loopback origins. Authentication reads local data/.session_token for each
request. Use --token-file with an absolute path when needed; never expose tokens.

Use --json for results and structured errors; it also works after subcommands.
POST operations execute immediately and may persist changes or invoke AI.
Use --dry-run before a command to inspect POST payloads without network calls.
Dry-run does not suppress GETs or downloads. Never retry mutations implicitly.

Commands (generated from Click metadata):

- `top-level`: Authenticated HTTP harness; no arguments enters the REPL.
  - `health`: Read public server health without requiring a token.
  - `sources`: List configured discovery sources.
  - `scan`: Scan configured sources; empty selection scans all sources.
  - `repl`: Run commands with shared connection settings; quit or exit to leave.
- `jobs`: Inspect and add job records.
  - `jobs list`: List jobs with backend filters and pagination.
  - `jobs add`: Add a job from a JSON Intake object; backend validates fields.
- `match`: Evaluate job matching.
  - `match evaluate`: Evaluate a job using backend matching logic.
- `docs`: Generate, inspect and download backend documents.
  - `docs generate`: Generate a document; preserve queued task IDs in the result.
  - `docs list`: List a job's document versions.
  - `docs get`: Get document metadata and review state.
  - `docs resume`: Resume a document after queued generation or fact-check tasks complete.
  - `docs download`: Download and verify a document without overwriting local files.
- `tasks`: Inspect AI tasks and submit locally prepared outputs.
  - `tasks list`: List queued tasks including their output schema.
  - `tasks submit`: Submit a JSON output object, wrapped as {output: object}.

Examples:

```bash
cli-anything-internship-agent --json jobs list --limit 10
cli-anything-internship-agent --dry-run --json jobs add --input job.json
cli-anything-internship-agent --dry-run --json match evaluate 12 --explain
cli-anything-internship-agent --dry-run --json docs generate 12 --kind cv
cli-anything-internship-agent --json tasks list
cli-anything-internship-agent --dry-run --json tasks submit 9 --input output.json
cli-anything-internship-agent --dry-run --json docs resume 3
cli-anything-internship-agent --json docs get 3
cli-anything-internship-agent --json docs download 3 --format pdf --output cv.pdf
cli-anything-internship-agent --json sources
cli-anything-internship-agent --dry-run --json scan --source configured-name
```

Remove --dry-run only when execution is intended. jobs add reads a JSON object
with company, title, location, apply_url, description and optional source/remote.
tasks submit reads the raw output object, adding the output envelope itself.
Read task schemas from tasks list. Generation can return queued/task_id; submit
pending outputs, then docs resume. Resume can queue the independent fact check.
Inspect docs get before download; backend review gates remain authoritative.
Downloads verify PDF or OOXML format and refuse to overwrite existing files.

Run without a subcommand for the REPL; help shows commands and quit exits.
Start the REPL with desired global connection, JSON and dry-run options.
No local session saves are needed; the backend owns persistence.

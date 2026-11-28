# Internship Agent CLI

A Click CLI for the local Internship Agent backend: jobs, matching, documents,
queued AI tasks and configured discovery sources. Requires the repository's
running backend; this package does not start it or access its database.

From the repository root:

```bash
python3 -m venv agent-harness/.venv
agent-harness/.venv/bin/pip install -e 'agent-harness[test]'
export PATH="$PWD/agent-harness/.venv/bin:$PATH"
cli-anything-internship-agent --json health
cli-anything-internship-agent --json jobs list --limit 10
```

`INTERNSHIP_AGENT_URL` defaults to `http://127.0.0.1:8000`; `--url` overrides it.
Only HTTP loopback origins are accepted. Proxies from the environment and HTTP
redirects are disabled. Authenticated requests read `data/.session_token` afresh
for each request, relative to the source repository in editable installations.
An installed wheel searches the working directory and its ancestors; use
`--token-file /absolute/path/to/data/.session_token` from elsewhere. Never pass
or print token contents. `/health` needs no token.

`--json` works before or after commands. Results preserve backend JSON, including
202 queued/task IDs. Errors are JSON `{error: ...}` and a nonzero exit status;
HTTP errors report status codes without echoing potentially sensitive bodies.
Without `--json`, successful structured results are indented JSON.

```bash
cli-anything-internship-agent jobs list --company Example --role Intern --min-score 40
cli-anything-internship-agent --dry-run --json jobs add --input job.json
cli-anything-internship-agent --dry-run --json match evaluate 12 --explain
cli-anything-internship-agent --dry-run --json docs generate 12 --kind cv
cli-anything-internship-agent --json docs list 12
cli-anything-internship-agent --json docs get 3
cli-anything-internship-agent --json tasks list --status pending
cli-anything-internship-agent --dry-run --json tasks submit 9 --input output.json
cli-anything-internship-agent --dry-run --json docs resume 3
cli-anything-internship-agent --json docs download 3 --format pdf --output ./cv.pdf
cli-anything-internship-agent --json sources
cli-anything-internship-agent --dry-run --json scan --source configured-name
```

Remove `--dry-run` to execute the POST operation. Dry-run describes the request
without authentication or network activity. GETs, including downloads, still
execute. Backend mutations persist immediately; there is no local session file,
undo stack, or retry of mutations. Scan can fetch external configured sources
and create jobs; an empty source selection scans all configured sources.

`job.json` is an Intake JSON object containing company, title, location,
apply_url, description; optional source (default manual) and remote (boolean).
`output.json` is the task's output object matching the schema from `tasks list`;
the CLI adds the required `output` envelope. `match evaluate --settings file.json`
accepts a backend matching settings object. Backend validation remains authoritative.

Queued workflow: generate → tasks list → submit each pending output → docs resume
→ docs get → download after approval. Resume may queue the independent fact check;
repeat task inspection as indicated by the returned IDs. Generation and explain
can invoke configured AI providers. Downloads validate PDF magic/OOXML ZIP members,
write only to a new file in an existing directory, and report bytes/path in JSON.
The backend enforces document review and export eligibility.

No arguments (or `repl`) enters the shared-connection REPL. Type `help`, normal
subcommands, then `quit` or `exit`. Pipe commands with `--json` for JSON lines;
interactive mode uses the CLI-Anything skin. Connection and dry-run settings
are supplied when starting the REPL.

```bash
PATH="$PWD/agent-harness/.venv/bin:$PATH" CLI_ANYTHING_FORCE_INSTALLED=1 \
  agent-harness/.venv/bin/python -m pytest -c agent-harness/pyproject.toml \
  agent-harness/cli_anything/internship_agent/tests -v --tb=no
```

Tests use MockTransport, real temporary download files and installed subprocesses;
no real AI, job writes, scans or task submissions. See tests/TEST.md for results.

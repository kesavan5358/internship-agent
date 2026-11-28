"""Regenerate both skill copies using the requested plugin's metadata extractor."""
import importlib.util
import os
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
src = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("CLI_ANYTHING_SKILL_GENERATOR")
if not src:
    sys.exit("usage: generate_skill.py PATH/TO/cli-anything/skill_generator.py (or set CLI_ANYTHING_SKILL_GENERATOR)")
plugin = Path(src).expanduser()
spec = importlib.util.spec_from_file_location('cli_anything_skill_generator', plugin)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
metadata = module.extract_cli_metadata(str(root))
text = '''---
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

'''
for group in metadata.command_groups:
    name = group.name.lower()
    prefix = '' if name == 'cli' else name + ' '
    text += f'- `{name if name != "cli" else "top-level"}`: {group.description}\n'
    for command in group.commands:
        text += f'  - `{prefix}{command.name}`: {command.description}\n'
text += '''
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
'''
for path in [root/'skills/cli-anything-internship-agent/SKILL.md', root/'cli_anything/internship_agent/skills/SKILL.md']:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    print(path)

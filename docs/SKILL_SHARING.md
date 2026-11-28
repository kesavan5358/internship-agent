# Skill sharing and inspection

Status: implemented utility, opt-in only · Files: `scripts/skill_registry.py`,
`backend/tests/test_skill_registry.py`

The laptop hosts skills in several user-level locations. Copies drift and
duplicate discovery. This utility inspects those locations without executing
anything, and lets a person link one already-inspected, instruction-only skill
from the canonical registry (`~/.agents/skills`) into another client's skill
root. It never copies, moves, deletes or replaces a skill.

Stdlib only. No subprocess, model or network call; no auth file, key, `.env` or
supporting file content is opened. Only a regular, bounded, non-symlink
`SKILL.md` is read (at most 256 KiB); other entries are inspected by *filename*
only, recursively and without following symlinks.

## Security boundaries (fail closed)

This is a conservative static tool, not a security proof. It refuses rather than
guesses:

- Every known user root must be lexically inside `--home` and each ancestor
  component below the home must be a real directory. A symlinked `.claude`,
  `.config`, `skills`, or other ancestor redirects the scan (and `mkdir`), so
  the root is reported `trusted: false` and skipped entirely.
- The resolved skill directory must stay inside a *validated* root before
  `SKILL.md` is touched. A skill symlink may point at another validated root,
  but an escaping or redirected source is reported `escapes_root` and refused
  without reading.
- `SKILL.md` must be a regular non-symlink file, at most 256 KiB, opened with
  `O_NOFOLLOW` and re-checked with `fstat`. A symlink, FIFO/device, hard-linked
  file (`st_nlink > 1`), unreadable or oversized file is refused. The bytes
  read must equal `fstat`'s `st_size`; a file that grows or shrinks during the
  read is refused. No truncated prefix is ever treated as compatible.
- Supporting entries are scanned recursively for names only, never following
  symlinks, with a depth cap (8) and entry cap (2000) consumed *before* any
  sort or list materialisation. Any nested symlink, special file, hard-linked
  file (`st_nlink > 1`), unreadable entry or cap overflow marks the tree unsafe
  and blocks sharing.
- Sharing additionally requires well-formed, closed frontmatter with a
  top-level `name` exactly equal to the directory name. Missing, unclosed,
  malformed or mismatching frontmatter is refused.

A filename containing secret-shaped names (recursively) still classifies the
skill as `restricted`; that is a heuristic signal, not proof that a skill is
safe. Matching is case-insensitive and includes `.env`/`.env.*`/`*.env`
(e.g. `prod.env`), `.netrc`, `.pgpass`, `.git-credentials`, `.npmrc`, `.pypirc`,
SSH private keys (`id_rsa` and friends), `*.pem`/`*.key`/`*.p12`/`*.pfx`/
`*.keystore`, `credentials*`, `*credentials*.json`, `service-account*.json`,
`auth.json`, `token(s).json` and `secret(s)*`. Nothing outside the scanned skill
tree is read or hashed.

## Discovery locations

| Root id | Path | Role |
|---|---|---|
| `shared` | `~/.agents/skills` | canonical registry |
| `claude` | `~/.claude/skills` | Claude Code |
| `codex` | `~/.codex/skills` (`.system` and dotted entries excluded) | Codex |
| `opencode` | `~/.config/opencode/skills` | OpenCode |
| `gemini` | `~/.gemini/skills` | Gemini CLI |

Project directories are **never** scanned implicitly. `inventory --project-root
DIR` adds them for reporting only; they are flagged `project` and never
shareable, and `sync` rejects them as a source root.

## Commands

```bash
# Isolated fake home (global option, before the subcommand).
python3 scripts/skill_registry.py --home /tmp/fakehome status

# Read-only: every root, every skill, categories, hashes, review reasons.
python3 scripts/skill_registry.py inventory
python3 scripts/skill_registry.py inventory --shareable-only
python3 scripts/skill_registry.py inventory --project-root ./some/project/.claude/skills

# Read-only: one explicitly named skill.
python3 scripts/skill_registry.py inspect --name ponytail --source-root shared

# Read-only summary: counts per compatibility and per category.
python3 scripts/skill_registry.py status

# Dry run (default): prints the single action it *would* take.
python3 scripts/skill_registry.py sync --name ponytail --source-root shared --target claude

# Apply: creates one symlink if and only if the target name does not exist.
python3 scripts/skill_registry.py sync --name ponytail --source-root shared --target claude --apply
```

Every command prints one JSON object. `conflicts` is empty on success; exit code
is `0` with no conflicts and `2` when a conflict or refusal is reported. A
refused `inspect` — a skill that needs review, escapes its root, or contains an
unsafe entry — therefore also reports a `conflicts` entry and exits `2`; a
shareable skill exits `0` with no `conflicts` key.

`--home DIR` is a **global** option and must come *before* the subcommand
(`python3 scripts/skill_registry.py --home /tmp/fakehome status`). Tests use it
to target an isolated fake home; the real home is the default. `--source-root`
accepts a root id or a path equal to one; `--target` accepts only the root ids
`shared`, `claude`, `codex`, `opencode` and `gemini`.

## What is recorded

Per skill: `name`, frontmatter `declared_name`, `path`, `real_source` (resolved
symlink target), `source_root`, `is_symlink`, `escapes_root`, `hash` (SHA-256 of
`SKILL.md` plus sorted supporting *relative* filenames; `null` when the skill is
refused before reading), `size`, `categories`,
`compatibility`, `shareable`, `review_reasons`, `supporting` (recursive relative
names, filenames only), `supporting_truncated`, `read_ok`, `content_executed`
(always false). Inventory root entries also carry `trusted` and `reason`.

Categories are conservative static signals, not proof:

- `instruction` — every skill starts here.
- `scripts` — a `scripts`/`bin`/`src`/`lib` directory or a script-suffixed file.
- `cli` — command/terminal wording.
- `mcp` — MCP or Model Context Protocol wording.
- `client-specific` — names a specific client (Claude, Codex, OpenCode, Gemini,
  Agy, Cursor).
- `auth` — credentials/token/login wording or a credential-shaped filename.
- `restricted` — secret-shaped filenames, a symlink escaping the skill
  directory, or any nested symlink / special / unreadable entry.
- `project` — discovered under an explicitly supplied project root.

`compatibility` is `instruction-only` only when categories are exactly
`["instruction"]`, `SKILL.md` was readable, and its closed frontmatter declares
a top-level `name` equal to the directory name; everything else is `unknown`.
The tool never claims a skill is verified compatible with another client. Static
heuristics cannot prove runtime compatibility or safety.

## Synchronisation rules

- Requires explicit `--name`, `--source-root`, `--target`; dry run by default.
- `--name` must be one safe path component (`[A-Za-z0-9._-]`, max 64, no
  separators, not `.`/`..`). Traversal, absolute paths and empty names are
  rejected before any filesystem access.
- `--source-root` and `--target` must be allowlisted root ids (or, for the
  source only, a path equal to one). Project paths are rejected as sharing
  sources. Both roots are validated against the lexical home first; a symlinked
  ancestor of either root produces `source-root-untrusted` /
  `target-root-untrusted` and nothing is created.
- The resolved source must stay inside a validated allowlisted user root; a
  symlink that escapes all of them is reported as `source-escape` and refused
  before `SKILL.md` is read.
- If the source or target root is missing, only a missing target root directory
  is created — and only after its ancestors validated as real directories.
- Linking the whole root is refused.
- Only `instruction-only` + `shareable` skills with well-formed, matching
  frontmatter are linked automatically. Any `scripts`, `mcp`,
  `client-specific`, `auth`, `project` or `restricted` signal, any nested
  symlink/special/unreadable/hard-linked entry, any capped scan, any oversized
  or size-changing `SKILL.md`, or a hard-linked `SKILL.md` produces
  `needs-review` with the offending categories and reasons; nothing is written.
  Those skills need a human compatibility review.
- The entire skill directory is linked, so supporting files, references and
  assets are preserved rather than copied.
- An existing target is never overwritten: directories, files and symlinks
  (including dangling symlinks) all produce `target-exists` and are left
  byte-for-byte untouched.
- An existing symlink that already resolves to the requested source is an
  idempotent no-op: `action: "already-linked"`, `applied: false`,
  `same_source: true`, no conflict and exit code `0`. Repeating `--apply` never
  creates a duplicate and never replaces a conflicting entry.

## Client discovery commands (actual, as observed)

- Gemini CLI: `gemini skills list` enumerates installed skills.
- Codex: the app-server JSON-RPC method `skills/list` lists skills.
- OpenCode: skill discovery is via the `skill` tool; it is restricted for the
  Scout/Checker sandbox, so treat OpenCode inventory as filesystem-derived.
- Claude Code: runtime skill discovery is pending quota; filesystem inventory is
  authoritative here.
- Agy: separate client, currently unsupported pending evidence.

## Tests

```bash
cd backend && uv run pytest tests/test_skill_registry.py -q
# or from the repository root:
backend/.venv/bin/python -m pytest -c backend/pyproject.toml backend/tests/test_skill_registry.py -q
```

All tests build fake homes under `pytest`'s `tmp_path`; no real home is mutated.
Covered: dry-run writes nothing, repeated apply idempotence (same-source no-op),
existing directory / conflicting link / dangling symlink untouched, a regular
file at the target reported as `target-exists` and left untouched, traversal
names, source escape, project-only rejection, script/MCP/client-specific/auth
refusal, nested secret filenames (including `prod.env`, `.pgpass`,
`.git-credentials`, `service-account*.json` and `*credentials*.json`),
supporting directories retained through the link, codex `.system` exclusion,
secret-shaped names blocking sharing, secret content never appearing in JSON
output, symlinked/FIFO/oversized `SKILL.md` refused without reading, hard-linked
nested files and a hard-linked `SKILL.md` refused, a short read (fewer bytes than
`fstat`'s `st_size`) refused, nested symlinks and nested FIFOs refused, source
and target root ancestor symlink redirects refused (including before `mkdir`), a
dry run against a missing target root creating nothing, scan entry/depth caps
failing closed, malformed or mismatching frontmatter refused, `inspect` rejecting
`../x`, a refused `inspect` exiting `2` while a shareable one exits `0`, and the
CLI defaulting to `inventory` with no subcommand.

## Known limits

- The TOCTOU window between root validation and symlink creation is not closed:
  roots and the source are validated, then the link is created. A local process
  able to replace a path inside that window is not defended against. This is a
  local single-user tool and links are only created on an explicit `--apply`.

## Automation policy

Run the CLI explicitly from a workflow entry point. Do not add launchers,
startup hooks, watchers or background daemons, and do not modify protected
configuration. This utility is intentionally not an always-running sync.

## Workflow entry

`scripts/skills-entry.py` is a thin, allowlist-driven wrapper over
`scripts/skill_registry.py`'s `sync()`. It performs no logic of its own: for
each reviewed entry it calls `sync(home, name=..., source_root=..., target=...,
apply=args.apply)` and prints one JSON object `{"apply": bool, "results": [...]}`.

```bash
# Dry run (default) — prints what would happen, writes nothing.
python3 scripts/skills-entry.py --home /tmp/fakehome

# Apply the reviewed allowlist (explicit opt-in).
python3 scripts/skills-entry.py --home /tmp/fakehome --apply
```

- `--home` defaults to the real home; `--apply` defaults to off (dry run).
- Exit status is `0` only when every entry is `linked`, `already-linked` or
  `would-link`; any refused, conflicting or `target-exists` entry yields `1`.
- No other flags, no config file, no loops, daemons or hooks.

The allowlist (`ALLOWLIST` in `scripts/skills-entry.py`) is the review record:
it currently contains exactly one entry, `ponytail`, copied from `codex` to the
shared root, reviewed 2026-11-27 as a single instruction-only `SKILL.md`.

Adding a skill to the allowlist requires, first, running `inspect` on it and a
human compatibility review; only instruction-only, shareable skills with
well-formed, matching frontmatter may be added. The allowlist must never be
edited to bypass a `needs-review` or `target-exists` result.

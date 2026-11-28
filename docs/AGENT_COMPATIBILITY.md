# Agent discovery evidence — 2026-11-17

Runtime discovery is separate from compatibility and permission to execute a skill.

| Client | Observed evidence | Remaining limitation |
|---|---|---|
| Codex | Local app-server skills/list forceReload returned enabled agent-browser and ponytail from ~/.codex/skills. Current session advertises both. | Shared registry link test pending security repair. |
| OpenCode V2 | Local /api/skill returned105 registered skills including ~/.claude/skills and ~/.agents/skills definitions. First request returned empty while initializing; later request returned registry. | New shared ponytail not yet linked; source precedence matters. |
| Gemini CLI | gemini skills list --all returned enabled existing ~/.agents/skills entries without an inference turn. | New shared skill test pending. |
| Claude Code | Existing ~/.claude/skills tree inspected. | Quota unavailable per user; no paid inference invoked to prove discovery. Filesystem presence alone is not acceptance. |
| Antigravity | Installed client and documented Gemini-compatible discovery paths inspected. | Runtime discovery not verified; no config changed. |
| Herdr Builder | Free deepseek workers launched in target repo, produced code and test evidence. Builder permissions permit skill use subject to normal policy. | New shared skill invocation still pending. |
| Herdr Checker | Finished read-only final reviews. | Explicit checker policy denies skill loading and outside-workspace reads; do not weaken it for a discovery test. |

The installed OpenCode SDK identifies /api/skill as V2 registry endpoint; /skill returns frontend HTML on this installation. API listing is metadata-only, not a model call. Official discovery sources and semantics: https://opencode.ai/docs/skills/ . Codex protocol schemas were generated locally and initialize plus skills/list used without starting a thread/turn.

Herdr core ls --all --json verified task state independently of UI. herdr-app ls showed skfix-01-builder terminal t6q in internship-agent tab2; no GUI restart, unrelated session adoption or new orchestration framework. Earlier review launch skrev-01 used the wrong cwd and was stopped; replacement skrev-02 reviewed the real files. Core and desktop evidence must not be conflated.

No global sharing applied at this checkpoint. Utility first draft failed security review (unsafe symlink reads/nested contents); repair and final review required. No protected custom directories, launchers, credentials or shell initialization overwritten.

## 2026-11-27 skills-entry status

`scripts/skills-entry.py` (workflow entry) built and tested on fake homes via
`backend/tests/test_skill_registry.py` (61 passing after this batch's additions).
It calls `skill_registry.sync()` only; no logic is duplicated and
`skill_registry.py` is unchanged.

- Real run 2026-11-27 14:43 by user: dry run -> would-link, no conflicts;
  `--apply` -> linked. `~/.agents/skills/ponytail` -> `~/.codex/skills/ponytail`
  symlink exists. CLI tests 56 passed; e2e 8 passed.
- Client discovery listing (OpenCode/Gemini) not yet confirmed by the user.
- Claude target is excluded on purpose: `~/.claude/skills` is a protected
  custom directory and must not be overwritten or linked into automatically.
- Claude discovery remains filesystem-evidence only; no paid inference was used.

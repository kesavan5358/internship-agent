#!/usr/bin/env python3
"""Workflow entry over scripts/skill_registry.py for the reviewed skill allowlist.

Stdlib only. Does not duplicate skill_registry logic; it only calls sync().
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import skill_registry  # noqa: E402

# Reviewed 2026-11-27: single instruction-only SKILL.md; shared root (~/.agents/skills) is read by OpenCode, Gemini and Antigravity.
ALLOWLIST = [{"name": "ponytail", "source_root": "codex", "target": "shared"}]

_OK_ACTIONS = {"linked", "already-linked", "would-link"}


def run(home: Path, apply: bool) -> tuple[int, dict]:
    results = []
    exit_code = 0
    for entry in ALLOWLIST:
        result = skill_registry.sync(
            home, name=entry["name"], source_root=entry["source_root"],
            target=entry["target"], apply=apply,
        )
        results.append(result)
        if result.get("conflicts"):
            exit_code = 1
            continue
        actions = result.get("actions") or []
        if not actions or any(a.get("action") not in _OK_ACTIONS for a in actions):
            exit_code = 1
        if not all(a.get("same_source") or a.get("action") in ("linked", "would-link", "already-linked") for a in actions):
            exit_code = 1
    payload = {"apply": bool(apply), "results": results}
    return exit_code, payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Reviewed skill workflow entry")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--apply", action="store_true", default=False)
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser()
    exit_code, payload = run(home, bool(args.apply))
    print(json.dumps(payload, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

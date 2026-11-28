#!/usr/bin/env bash
# Environment check for internship-agent. Prints PASS/FAIL per dependency; exits 1 if any FAIL.
# AI checks make one tiny real call each (uses subscription limits). Skip them with: SKIP_AI=1 scripts/doctor.sh
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
fail=0
check() { # name, command...
  local name="$1"; shift
  if out="$("$@" 2>&1)"; then printf 'PASS  %-22s %s\n' "$name" "$(tail -1 <<<"$out" | cut -c1-70)"
  else printf 'FAIL  %-22s %s\n' "$name" "$(tail -1 <<<"$out" | cut -c1-120)"; fail=1; fi
}

SCHEMA='{"type":"object","properties":{"n":{"type":"integer"}},"required":["n"],"additionalProperties":false}'
echo "$SCHEMA" > "$TMP/schema.json"

check python3.13   bash -c "cd '$ROOT/backend' && uv run python -c 'import sys;assert sys.version_info[:2]==(3,13);print(sys.version.split()[0])'"
check node         node -e 'const m=+process.versions.node.split(".")[0]; if(m<22) process.exit(1); console.log(process.version)'
check pw-python    bash -c "cd '$ROOT/backend' && uv run python -c \"
from playwright.sync_api import sync_playwright
with sync_playwright() as p: b=p.chromium.launch(); print(b.version); b.close()\""
check pw-node      bash -c "cd '$ROOT/e2e' && npx playwright test smoke.spec.ts --reporter=line | tail -1"
check libreoffice  bash -c "cd '$TMP' && echo test > t.txt && soffice --headless --convert-to docx t.txt >/dev/null && soffice --headless --convert-to pdf t.docx >/dev/null && test -s t.pdf && echo docx→pdf ok"

if [[ "${SKIP_AI:-0}" != 1 ]]; then
  # --bare skips the subscription OAuth login ("Not logged in"), so isolate with --setting-sources "" instead.
  check claude-cli bash -c "cd '$TMP' && echo 'Return n=7.' | claude -p --setting-sources '' --tools '' --strict-mcp-config \
    --no-session-persistence --model claude-opus-5-5 --effort low --system-prompt 'Return JSON only.' \
    --json-schema '$SCHEMA' --output-format json | python3 -c 'import json,sys;d=json.load(sys.stdin);assert not d[\"is_error\"],d[\"result\"];assert d[\"structured_output\"]==dict(n=7);print(\"structured_output ok\")'"
  check codex-cli bash -c "cd '$TMP' && codex exec -s read-only --skip-git-repo-check -m gpt-6.1-sol --output-schema schema.json \
    -o codex.txt 'Return n=7.' >/dev/null && python3 -c 'import json;assert json.load(open(\"codex.txt\"))==dict(n=7);print(\"output-schema ok\")'"
  check agy-cli bash -c "cd '$TMP' && agy -p 'Return n=7.' --json-schema schema.json --output-format json --model gemini-3.8-flash-high \
    --print-timeout 200s | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d[\"structured_output\"]==dict(n=7);print(\"structured_output ok\")'"
fi

exit $fail

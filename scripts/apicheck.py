"""API probe for the Internship Agent backend.

Usage:
    backend/.venv/bin/python scripts/apicheck.py [--api-url URL] [--origin URL]

Reads the session token from ``data/.session_token`` relative to the repository
root, fetches ``/openapi.json``, executes safe GET requests against all
no-parameter GET endpoints (plus single-parameter GET endpoints resolved from
list responses, skipping login/browser/export/download paths), and sends one
OPTIONS CORS preflight request to ``/api/overview``.

Writes JSON results to ``docs/evidence/<YYYY-MM-DD>/apicheck.json``, prints a
one-line summary, and exits 0 only if all statuses are < 400 with no request
errors and matching CORS headers.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import quote

import httpx

SKIP_RE = re.compile(r"(login|browser|export|download)", re.IGNORECASE)
PARAM_RE = re.compile(r"\{([^}]+)\}")
PREFIX_STRIP_RE = re.compile(r"/\{[^}]+\}.*$")
LIST_KEYS = (
    "items",
    "jobs",
    "matches",
    "applications",
    "tasks",
    "documents",
    "runs",
    "data",
    "results",
)


def scrub(val: Any, token: str) -> Any:
    """Replace any occurrence of the session token with [TOKEN]."""
    if val is None:
        return None
    s = str(val)
    if not token:
        return s
    return s.replace(token, "[TOKEN]")


def extract_first_id(data: Any) -> Any:
    """Extract the first item id from a list or paginated dict response."""
    if not data:
        return None
    if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
        if data[0].get("id") is not None:
            return data[0]["id"]
    if isinstance(data, dict):
        for key in LIST_KEYS:
            arr = data.get(key)
            if isinstance(arr, list) and len(arr) > 0 and isinstance(arr[0], dict):
                if arr[0].get("id") is not None:
                    return arr[0]["id"]
    return None


def do_get(
    client: httpx.Client,
    base_url: str,
    req_path: str,
    token: str,
    origin: str,
) -> tuple[dict[str, Any], Any]:
    """Perform a single GET request and return (result_dict, parsed_json)."""
    start = time.perf_counter()
    status = 0
    acao: str | None = None
    body_snippet: str | None = None
    parsed: Any = None
    error: str | None = None

    try:
        res = client.get(
            f"{base_url}{req_path}",
            headers={
                "x-session-token": token,
                "Origin": origin,
            },
        )
        status = res.status_code
        acao = res.headers.get("access-control-allow-origin")
        text = res.text
        if status >= 400:
            body_snippet = scrub(text, token)[:200]
        else:
            try:
                parsed = res.json()
            except ValueError:
                parsed = None
    except Exception as exc:
        error = scrub(str(exc), token)[:200]

    ms = round((time.perf_counter() - start) * 1000)
    result: dict[str, Any] = {
        "path": req_path,
        "status": status,
        "ms": ms,
        "accessControlAllowOrigin": acao,
    }
    if body_snippet is not None:
        result["body"] = body_snippet
    if error is not None:
        result["error"] = error
    return result, parsed


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run safe GET and OPTIONS CORS checks against the backend API."
    )
    parser.add_argument(
        "--api-url",
        default="http://127.0.0.1:8000",
        help="Backend API base URL (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--origin",
        default="http://127.0.0.1:3100",
        help="Origin header for GET requests (default: http://127.0.0.1:3100)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_url = args.api_url.rstrip("/")
    origin = args.origin

    repo_root = Path(__file__).resolve().parent.parent
    token_path = repo_root / "data" / ".session_token"
    if not token_path.exists():
        print(f"apicheck: FAIL missing token file at {token_path}")
        return 1

    token = token_path.read_text(encoding="utf-8").strip()
    today_str = date.today().isoformat()
    out_path = repo_root / "docs" / "evidence" / today_str / "apicheck.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    list_cache: dict[str, Any] = {}

    # local probe: ignore HTTP_PROXY env, a proxy rejects 127.0.0.1 with 400 Direct IP access
    with httpx.Client(timeout=15.0, trust_env=False) as client:
        try:
            openapi_res = client.get(
                f"{base_url}/openapi.json",
                headers={"x-session-token": token},
            )
        except Exception as exc:
            err_msg = scrub(str(exc), token)
            payload = {"error": f"openapi.json request failed: {err_msg}"}
            out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            print(f"apicheck: FAIL openapi.json error={err_msg}")
            return 1

        if openapi_res.status_code >= 400:
            payload = {"error": f"openapi.json failed: {openapi_res.status_code}"}
            out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            print(f"apicheck: FAIL openapi.json status={openapi_res.status_code}")
            return 1

        openapi = openapi_res.json()
        paths: dict[str, Any] = openapi.get("paths") or {}

        no_param_paths: list[str] = []
        param_paths: list[str] = []
        for p, ops in paths.items():
            if not isinstance(ops, dict) or "get" not in ops:
                continue
            if SKIP_RE.search(p):
                continue
            if PARAM_RE.search(p):
                param_paths.append(p)
            else:
                no_param_paths.append(p)

        for p in no_param_paths:
            r, parsed = do_get(client, base_url, p, token, origin)
            if parsed is not None:
                list_cache[p] = parsed
            results.append(r)

        for p in param_paths:
            params = PARAM_RE.findall(p)
            if len(params) != 1:
                results.append({"path": p, "skipped": "multiple path params"})
                continue
            prefix = PREFIX_STRIP_RE.sub("", p)
            id_val = None
            for lp, data in list_cache.items():
                if lp == prefix or lp.startswith(prefix):
                    id_val = extract_first_id(data)
                    if id_val is not None:
                        break
            if id_val is None:
                results.append({"path": p, "skipped": "no matching list id"})
                continue
            resolved = PARAM_RE.sub(quote(str(id_val), safe=""), p, count=1)
            r, _ = do_get(client, base_url, resolved, token, origin)
            r["template"] = p
            results.append(r)

        preflight_origin = "http://localhost:3100"
        start = time.perf_counter()
        try:
            pre_res = client.options(
                f"{base_url}/api/overview",
                headers={
                    "Origin": preflight_origin,
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "x-session-token",
                },
            )
            preflight: dict[str, Any] = {
                "path": "/api/overview",
                "method": "OPTIONS",
                "origin": preflight_origin,
                "status": pre_res.status_code,
                "ms": round((time.perf_counter() - start) * 1000),
                "accessControlAllowOrigin": pre_res.headers.get("access-control-allow-origin"),
                "accessControlAllowMethods": pre_res.headers.get("access-control-allow-methods"),
                "accessControlAllowHeaders": pre_res.headers.get("access-control-allow-headers"),
            }
        except Exception as exc:
            preflight = {
                "path": "/api/overview",
                "method": "OPTIONS",
                "origin": preflight_origin,
                "error": scrub(str(exc), token),
            }

    payload = {
        "results": results,
        "preflight": preflight,
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    executed = [r for r in results if "skipped" not in r]
    failures = [
        r
        for r in executed
        if r.get("error") is not None or r.get("status", 0) == 0 or r.get("status", 0) >= 400
    ]
    get_cors_ok = all(
        r.get("accessControlAllowOrigin") in (origin, "*")
        for r in executed
        if r.get("error") is None
    )

    pre_status = preflight.get("status", 0)
    pre_acao = preflight.get("accessControlAllowOrigin")
    pre_methods = (preflight.get("accessControlAllowMethods") or "").upper()
    pre_headers = (preflight.get("accessControlAllowHeaders") or "").lower()
    preflight_ok = (
        preflight.get("error") is None
        and 200 <= pre_status < 400
        and pre_acao in (preflight_origin, "*")
        and "GET" in pre_methods
        and ("x-session-token" in pre_headers or "*" in pre_headers)
    )

    cors_ok = get_cors_ok and preflight_ok
    passed = len(failures) == 0 and cors_ok
    ok_count = len(executed) - len(failures)
    rel_out = out_path.relative_to(repo_root)
    print(
        f"apicheck: {'PASS' if passed else 'FAIL'} "
        f"{ok_count}/{len(executed)} GET ok ({len(results) - len(executed)} skipped) "
        f"preflight={pre_status} cors={'ok' if cors_ok else 'mismatch'} -> {rel_out}"
    )
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

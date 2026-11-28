#!/usr/bin/env python3
"""Headless Playwright E2E checks for the Fieldwork frontend against mocked APIs."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FIXTURES_PATH = ROOT / "scripts" / "e2e_fixtures.json"
EVIDENCE_DIR = ROOT / "docs" / "evidence" / "2026-11-28" / "e2e"

SECTIONS: list[tuple[str, str]] = [
    ("Overview", "Make your next move."),
    ("Discovery", "Discovery"),
    ("Matches", "Matches"),
    ("Resume", "Resume"),
    ("Review", "Review"),
    ("Tracker", "Tracker"),
    ("Analytics", "Analytics"),
    ("Settings", "Settings"),
]

VIEWPORTS: list[tuple[int, int]] = [
    (1024, 768),
    (1280, 800),
    (1440, 900),
    (1536, 864),
    (390, 844),
]

NEGATIVE_CONTROL_CSS = """
.primary, .primary * {
  color: #205d47 !important;
  background-color: #205d47 !important;
}
:focus-visible {
  outline: none !important;
  box-shadow: none !important;
}
@media (prefers-reduced-motion: reduce) {
  .primary:hover {
    transform: translateY(-1px) !important;
  }
}
"""


def build_applications(fixtures: dict[str, Any]) -> list[dict[str, Any]]:
    apps: list[dict[str, Any]] = []
    base_companies = [
        ("DarkMatter Cyber", "Cyber Security Intern", "Dubai, UAE", 92),
        ("Careem", "Application Security Intern", "Dubai, UAE", 86),
        ("G42 Cloud", "SOC Analyst Intern", "Abu Dhabi, UAE", 78),
        ("Talabat", "Security Engineering Intern", "Dubai, UAE", 84),
        ("Noon", "Cloud Security Intern", "Dubai, UAE", 80),
    ]
    for i in range(32):
        company, role, location, score = base_companies[i % len(base_companies)]
        apps.append(
            {
                "id": 201 + i,
                "job_id": 101 + (i % 4),
                "status": "Ready for Review" if i < 2 else "Submitted",
                "company": f"{company}" if i < 5 else f"{company} #{i + 1}",
                "role": role,
                "location": location,
                "application_url": f"https://example.com/jobs/{101 + i}",
                "score": score - (i % 7),
                "applied_at": None if i < 2 else "2026-11-27T09:00:00Z",
                "interview_status": "Pending" if i < 2 else "Screening",
                "followup_at": None,
                "notes": f"Synthetic application record {i + 1}",
            }
        )
    return apps


class MockBackend:
    """Stateful API mock for http://127.0.0.1:8000 and http://localhost:8000."""

    def __init__(
        self, fixtures: dict[str, Any], *, negative_control: bool = False
    ) -> None:
        self.fixtures = copy.deepcopy(fixtures)
        self.negative_control = negative_control
        self.applications = build_applications(self.fixtures)
        self.tasks: list[dict[str, Any]] = copy.deepcopy(self.fixtures["ai_tasks"])
        if self.tasks:
            self.tasks[0].setdefault("document", {})["latest"] = True
            superseded_task = copy.deepcopy(self.tasks[0])
            superseded_task["id"] = 502
            superseded_task["document"]["id"] = 700
            superseded_task["document"]["latest"] = False
            self.tasks.append(superseded_task)
        if self.fixtures.get("review_items"):
            first_fields = self.fixtures["review_items"][0].get("preview", {}).get("fields", [])
            first_fields.extend([
                {
                    "key": "work_authorization",
                    "label": "Do you require visa sponsorship?",
                    "kind": "select",
                    "required": False,
                    "value": "",
                    "source": "empty",
                    "sensitive": True,
                },
                {
                    "key": "why_role",
                    "label": "Why are you interested in this role?",
                    "kind": "textarea",
                    "required": False,
                    "value": "",
                    "source": "empty",
                    "sensitive": False,
                },
            ])
        self.job_docs: dict[int, list[dict[str, Any]]] = {}
        self.mutations: list[dict[str, Any]] = []
        self.unmocked_requests: list[str] = []
        self.apply_running = False

    def handle_route(self, route: Route) -> None:
        req = route.request
        parsed = urlparse(req.url)
        method = req.method.upper()
        path = parsed.path
        qs = parse_qs(parsed.query)

        if method == "OPTIONS":
            route.fulfill(
                status=204,
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
                    "Access-Control-Allow-Headers": "*",
                },
            )
            return

        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            raw_body = req.post_data
            try:
                parsed_body = json.loads(raw_body) if raw_body else None
            except Exception:
                parsed_body = raw_body
            self.mutations.append(
                {
                    "method": method,
                    "path": path,
                    "query": parsed.query,
                    "body": parsed_body,
                }
            )

        status, payload = self._dispatch(method, path, qs, req.post_data)
        if status is None:
            self.unmocked_requests.append(f"{method} {req.url}")
            route.abort()
            return

        route.fulfill(
            status=status,
            content_type="application/json",
            headers={"Access-Control-Allow-Origin": "*"},
            body=json.dumps(payload),
        )

    def _dispatch(
        self,
        method: str,
        path: str,
        qs: dict[str, list[str]],
        raw_body: str | None,
    ) -> tuple[int | None, Any]:
        if method == "GET":
            if path == "/api/overview":
                return 200, self.fixtures["overview"]
            if path == "/api/discovery/status":
                return 200, self.fixtures["discovery_status"]
            if path == "/api/discovery/sources":
                return 200, self.fixtures["discovery_sources"]
            if path == "/api/discovery/employers":
                return 200, self.fixtures["discovery_employers"]
            if path == "/api/jobs":
                mode = (qs.get("mode") or ["all"])[0]
                jobs = self.fixtures["jobs"]
                if mode == "matches":
                    jobs = [
                        j
                        for j in jobs
                        if (j.get("match") or {}).get("eligibility")
                        in {"eligible", "review"}
                    ]
                return 200, jobs
            if path.startswith("/api/documents/") and len(path.split("/")) == 4:
                doc_id = int(path.split("/")[3])
                return 200, {
                    "id": doc_id,
                    "kind": "cv",
                    "version": 1,
                    "status": "ready",
                    "change_summary": "",
                    "payload": {
                        "summary": "Grounded Dubai Cyber Security CV",
                        "matched_keywords": ["Python", "SIEM"],
                        "missing_keywords": ["Kubernetes"],
                    },
                    "factcheck": {"issues": []},
                    "downloads": {"pdf": f"/api/documents/{doc_id}/download/pdf"},
                }
            if path.startswith("/api/jobs/") and path.endswith("/documents"):
                job_id = int(path.split("/")[3])
                return 200, self.job_docs.get(job_id, [])
            if path.startswith("/api/jobs/") and len(path.split("/")) == 4:
                job_id = int(path.split("/")[3])
                for j in self.fixtures["jobs"]:
                    if j["id"] == job_id:
                        return 200, j
                return 404, {"detail": "Job not found"}
            if path == "/api/profile/facts":
                return 200, self.fixtures["facts"]
            if path == "/api/answers":
                return 200, self.fixtures["answers"]
            if path == "/api/ai/tasks":
                return 200, self.tasks
            if path == "/api/review":
                return 200, self.fixtures["review_items"]
            if path == "/api/review/needs-you":
                return 200, self.fixtures["needs_you"]
            if path == "/api/review/applied":
                return 200, self.fixtures["applied"]
            if path == "/api/applications":
                company_f = (qs.get("company") or [""])[0].strip().lower()
                role_f = (qs.get("role") or [""])[0].strip().lower()
                loc_f = (qs.get("location") or [""])[0].strip().lower()
                status_f = (qs.get("status") or [""])[0].strip().lower()
                min_score = float((qs.get("min_score") or ["0"])[0] or 0)
                filtered = [
                    a
                    for a in self.applications
                    if (not company_f or company_f in a["company"].lower())
                    and (not role_f or role_f in a["role"].lower())
                    and (not loc_f or loc_f in a["location"].lower())
                    and (not status_f or status_f in a["status"].lower())
                    and (a["score"] is None or a["score"] >= min_score)
                ]
                return 200, filtered
            if path == "/api/followups":
                return 200, self.fixtures["followups"]
            if path == "/api/analytics":
                return 200, self.fixtures["analytics"]
            if path == "/api/settings":
                return 200, self.fixtures["settings"]
            if path == "/api/apply/status":
                self.apply_running = False
                return 200, {
                    "running": False,
                    "last_results": [
                        {
                            "application_id": item["application_id"],
                            "outcome": "submitted",
                            "reason": "Mock submission complete",
                        }
                        for item in self.fixtures["review_items"]
                    ],
                }

        if method == "POST":
            if path.startswith("/api/documents/") and len(path.split("/")) == 4:
                doc_id = int(path.split("/")[3])
                return 200, {
                    "id": doc_id,
                    "kind": "cv",
                    "version": 1,
                    "status": "ready",
                    "change_summary": "",
                    "payload": {
                        "summary": "Grounded Dubai Cyber Security CV",
                        "matched_keywords": ["Python", "SIEM"],
                        "missing_keywords": ["Kubernetes"],
                    },
                    "factcheck": {"issues": []},
                    "downloads": {"pdf": f"/api/documents/{doc_id}/download/pdf"},
                }
            if path.startswith("/api/jobs/") and path.endswith("/documents"):
                if self.negative_control:
                    return 500, {"detail": "Negative control: simulated CV generation 500"}
                job_id = int(path.split("/")[3])
                body = json.loads(raw_body or "{}")
                kind = body.get("kind", "cv")
                docs = self.job_docs.setdefault(job_id, [])
                new_doc = {
                    "id": 900 + len(docs) + 1,
                    "kind": kind,
                    "version": len(docs) + 1,
                    "status": "ready",
                    "change_summary": f"Generated synthetic {kind} for job {job_id}",
                    "payload": {
                        "summary": "Grounded Dubai Cyber Security CV",
                        "matched_keywords": ["Python", "SIEM"],
                        "missing_keywords": ["Kubernetes"],
                    },
                    "factcheck": {"issues": []},
                    "downloads": {"pdf": f"/api/documents/{900 + len(docs) + 1}/download/pdf"},
                }
                docs.append(new_doc)
                return 200, new_doc
            if path.startswith("/api/review/") and path.endswith("/draft"):
                parts = path.split("/")
                key = parts[5] if len(parts) >= 6 else "answer"
                return 200, {
                    "key": key,
                    "label": key,
                    "kind": "textarea",
                    "required": False,
                    "value": "Grounded synthetic draft answer based on confirmed profile facts.",
                    "source": "ai_draft",
                }
            if path.startswith("/api/ai/tasks/") and path.endswith("/retry"):
                return 500, {"detail": "Mock AI retry failed: usage limit still active"}
            if path.startswith("/api/ai/tasks/") and path.endswith("/discard"):
                task_id = int(path.split("/")[4])
                self.tasks = [t for t in self.tasks if t["id"] != task_id]
                return 200, {"discarded": task_id}
            if path == "/api/review/approve":
                body = json.loads(raw_body or "{}")
                results = [
                    {"application_id": it["application_id"], "ok": True, "error": None}
                    for it in body.get("items", [])
                ]
                return 200, {"results": results}
            if path == "/api/apply/run":
                self.apply_running = True
                return 200, {"started": True}

        return None, None


def install_routes(page: Page, base_url: str, mock: MockBackend) -> None:
    base_origin = f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}"

    def _router(route: Route) -> None:
        url = route.request.url
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in {"http://127.0.0.1:8000", "http://localhost:8000"}:
            mock.handle_route(route)
            return
        if origin == base_origin or parsed.scheme in {"data", "blob"}:
            route.continue_()
            return
        mock.unmocked_requests.append(f"{route.request.method} {url}")
        route.abort()

    page.route("**/*", _router)


def attach_error_listeners(page: Page, console_errors: list[str]) -> None:
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )
    page.on("pageerror", lambda err: console_errors.append(str(err)))


def new_configured_page(
    browser: Any,
    base_url: str,
    mock: MockBackend,
    *,
    width: int,
    height: int,
    reduced_motion: str = "no-preference",
    negative_control: bool = False,
    console_errors: list[str] | None = None,
) -> tuple[Any, Page]:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        reduced_motion=reduced_motion,
    )
    context.add_init_script(
        'window.sessionStorage.setItem("internship-session-token", "e2e-mock-token");'
    )
    page = context.new_page()
    if console_errors is not None:
        attach_error_listeners(page, console_errors)
    install_routes(page, base_url, mock)
    page.goto(base_url, wait_until="networkidle")
    if negative_control:
        page.add_style_tag(content=NEGATIVE_CONTROL_CSS)
    return context, page


def navigate_section(page: Page, section: str, expected_heading: str) -> None:
    page.locator('nav[aria-label="Main navigation"] button', has_text=section).click()
    heading = page.locator("h1", has_text=expected_heading)
    heading.wait_for(state="visible", timeout=10000)


def run_viewport_checks(
    browser: Any, base_url: str, fixtures: dict[str, Any], *, negative_control: bool
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for width, height in VIEWPORTS:
        vp_key = f"{width}x{height}"
        mock = MockBackend(fixtures, negative_control=negative_control)
        console_errors: list[str] = []
        context, page = new_configured_page(
            browser,
            base_url,
            mock,
            width=width,
            height=height,
            negative_control=negative_control,
            console_errors=console_errors,
        )

        vp_sections: dict[str, Any] = {}
        all_ok = True
        for section, expected_h1 in SECTIONS:
            navigate_section(page, section, expected_h1)
            page.wait_for_timeout(150)
            heading_visible = page.locator("h1", has_text=expected_h1).is_visible()
            overflow = page.evaluate(
                "() => ({ scrollWidth: document.scrollingElement.scrollWidth, innerWidth: window.innerWidth })"
            )
            no_overflow = overflow["scrollWidth"] <= width + 1
            shot_dir = EVIDENCE_DIR / "negative" if negative_control else EVIDENCE_DIR
            shot_dir.mkdir(parents=True, exist_ok=True)
            shot_path = shot_dir / f"{vp_key}-{section.lower()}.png"
            page.screenshot(path=str(shot_path), full_page=True)
            sec_ok = heading_visible and no_overflow
            if not sec_ok:
                all_ok = False
            vp_sections[section] = {
                "passed": sec_ok,
                "heading_visible": heading_visible,
                "scrollWidth": overflow["scrollWidth"],
                "viewportWidth": width,
                "no_overflow": no_overflow,
                "screenshot": str(shot_path.relative_to(ROOT)),
            }

        no_console_errors = len(console_errors) == 0
        no_unmocked = len(mock.unmocked_requests) == 0
        results[vp_key] = {
            "passed": all_ok and no_console_errors and no_unmocked,
            "console_errors": console_errors,
            "unmocked_requests": mock.unmocked_requests,
            "sections": vp_sections,
        }
        context.close()
    return results


TAP_SIZE_JS = """() => {
    const els = Array.from(document.querySelectorAll('button, a, select, input, summary'));
    const offenders = [];
    const describe = (el) => {
        const id = el.id ? '#' + el.id : '';
        const cls = typeof el.className === 'string' && el.className.trim()
            ? '.' + el.className.trim().split(/\\s+/).slice(0, 3).join('.')
            : '';
        return el.tagName.toLowerCase() + id + cls;
    };
    for (const el of els) {
        const tag = el.tagName.toLowerCase();
        if (tag === 'input') {
            const t = (el.getAttribute('type') || 'text').toLowerCase();
            if (t === 'checkbox' || t === 'radio' || t === 'hidden') continue;
        }
        if (tag === 'a') {
            const inText = el.closest('p, li, dd, blockquote');
            if (inText && !el.classList.contains('button-link') && !el.classList.contains('stage-counter')) {
                continue;
            }
        }
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden') continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        if (r.height < 44) {
            offenders.push({
                selector: describe(el),
                text: (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 80),
                width: Math.round(r.width * 100) / 100,
                height: Math.round(r.height * 100) / 100,
            });
        }
    }
    return offenders;
}"""


def run_tap_size_check(
    browser: Any, base_url: str, fixtures: dict[str, Any], *, negative_control: bool
) -> dict[str, Any]:
    mock = MockBackend(fixtures, negative_control=negative_control)
    context, page = new_configured_page(
        browser,
        base_url,
        mock,
        width=390,
        height=844,
        negative_control=negative_control,
    )
    by_section: dict[str, Any] = {}
    all_offenders: list[dict[str, Any]] = []
    for section, expected_h1 in SECTIONS:
        navigate_section(page, section, expected_h1)
        page.wait_for_timeout(120)
        offenders = page.evaluate(TAP_SIZE_JS)
        by_section[section] = {"passed": len(offenders) == 0, "offenders": offenders}
        for o in offenders:
            all_offenders.append({"section": section, **o})
    context.close()
    return {
        "passed": len(all_offenders) == 0 and len(mock.unmocked_requests) == 0,
        "viewport": "390x844",
        "offender_count": len(all_offenders),
        "offenders": all_offenders[:30],
        "unmocked_requests": mock.unmocked_requests,
        "sections": by_section,
    }


CONTRAST_JS = """() => {
    const parseColor = (str) => {
        if (!str || str === 'transparent') return [0, 0, 0, 0];
        let m = str.match(/^rgba?\\(([^)]+)\\)$/i);
        if (m) {
            const parts = m[1].split(/[\\s,/]+/).filter(Boolean);
            const r = parseFloat(parts[0]) / 255;
            const g = parseFloat(parts[1]) / 255;
            const b = parseFloat(parts[2]) / 255;
            const a = parts[3] !== undefined ? (parts[3].endsWith('%') ? parseFloat(parts[3]) / 100 : parseFloat(parts[3])) : 1;
            return [r, g, b, a];
        }
        m = str.match(/^color\\(srgb\\s+([^)]+)\\)$/i);
        if (m) {
            const parts = m[1].split(/[\\s/]+/).filter(Boolean);
            const r = parseFloat(parts[0]);
            const g = parseFloat(parts[1]);
            const b = parseFloat(parts[2]);
            const a = parts[3] !== undefined ? parseFloat(parts[3]) : 1;
            return [r, g, b, a];
        }
        return [0, 0, 0, 0];
    };
    const composite = (fg, bg) => {
        const a = fg[3];
        if (a <= 0) return bg;
        if (a >= 1) return [fg[0], fg[1], fg[2], 1];
        return [
            fg[0] * a + bg[0] * (1 - a),
            fg[1] * a + bg[1] * (1 - a),
            fg[2] * a + bg[2] * (1 - a),
            1,
        ];
    };
    const lin = (c) => (c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4));
    const lum = (rgb) => 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
    const ratio = (c1, c2) => {
        const l1 = lum(c1);
        const l2 = lum(c2);
        return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    };
    const describe = (el) => {
        const id = el.id ? '#' + el.id : '';
        const cls = typeof el.className === 'string' && el.className.trim()
            ? '.' + el.className.trim().split(/\\s+/).slice(0, 3).join('.')
            : '';
        return el.tagName.toLowerCase() + id + cls;
    };

    const offenders = [];
    let ariaHiddenSkipped = 0;
    const allEls = Array.from(document.querySelectorAll('body *'));
    for (const el of allEls) {
        if (el.tagName === 'SCRIPT' || el.tagName === 'STYLE' || el.tagName === 'NOSCRIPT') continue;
        let hasDirectText = false;
        for (const n of el.childNodes) {
            if (n.nodeType === 3 && n.nodeValue && n.nodeValue.trim().length > 0) {
                hasDirectText = true;
                break;
            }
        }
        if (!hasDirectText) continue;
        if (el.closest('[aria-hidden="true"]')) {
            ariaHiddenSkipped += 1;
            continue;
        }
        if (el.matches(':disabled') || el.closest(':disabled, [aria-disabled="true"], .source-disabled')) {
            continue;
        }
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;

        const chain = [];
        let cur = el;
        while (cur) {
            chain.push(cur);
            cur = cur.parentElement;
        }
        chain.reverse();

        let bg = [1, 1, 1, 1];
        let accOpacity = 1;
        for (const node of chain) {
            const ncs = getComputedStyle(node);
            const op = parseFloat(ncs.opacity);
            accOpacity *= isNaN(op) ? 1 : op;
            const nbg = parseColor(ncs.backgroundColor);
            if (nbg[3] > 0) {
                bg = composite([nbg[0], nbg[1], nbg[2], nbg[3] * accOpacity], bg);
            }
        }
        if (accOpacity === 0) continue;

        const fgRaw = parseColor(cs.color);
        const fg = composite([fgRaw[0], fgRaw[1], fgRaw[2], fgRaw[3] * accOpacity], bg);
        const cr = ratio(fg, bg);
        const fontSize = parseFloat(cs.fontSize) || 14;
        const fwRaw = cs.fontWeight;
        const fw = fwRaw === 'bold' ? 700 : (parseFloat(fwRaw) || 400);
        const isLarge = fontSize >= 24 || (fontSize >= 18.66 && fw >= 700);
        const minReq = isLarge ? 3.0 : 4.5;
        if (cr < minReq) {
            offenders.push({
                selector: describe(el),
                text: el.textContent.trim().slice(0, 60),
                ratio: Math.round(cr * 100) / 100,
                required: minReq,
                color: cs.color,
                bg: bg.slice(0, 3).map((v) => Math.round(v * 255)),
                fontSize,
                fontWeight: fw,
            });
        }
    }
    return { offenders, aria_hidden_skipped: ariaHiddenSkipped };
}"""


def run_contrast_checks(
    browser: Any, base_url: str, fixtures: dict[str, Any], *, negative_control: bool
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    all_ok = True
    for width, height in VIEWPORTS:
        vp_key = f"{width}x{height}"
        mock = MockBackend(fixtures, negative_control=negative_control)
        context, page = new_configured_page(
            browser,
            base_url,
            mock,
            width=width,
            height=height,
            negative_control=negative_control,
        )
        vp_offenders: list[dict[str, Any]] = []
        vp_sections: dict[str, Any] = {}
        vp_skipped = 0
        for section, expected_h1 in SECTIONS:
            navigate_section(page, section, expected_h1)
            page.wait_for_timeout(120)
            res = page.evaluate(CONTRAST_JS)
            offenders = res["offenders"]
            skipped = res["aria_hidden_skipped"]
            vp_skipped += skipped
            vp_sections[section] = {
                "passed": len(offenders) == 0,
                "offender_count": len(offenders),
                "aria_hidden_skipped": skipped,
                "offenders": offenders[:10],
            }
            for o in offenders:
                vp_offenders.append({"section": section, **o})
        vp_passed = len(vp_offenders) == 0 and len(mock.unmocked_requests) == 0
        if not vp_passed:
            all_ok = False
        results[vp_key] = {
            "passed": vp_passed,
            "offender_count": len(vp_offenders),
            "aria_hidden_skipped": vp_skipped,
            "offenders": vp_offenders[:20],
            "unmocked_requests": mock.unmocked_requests,
            "sections": vp_sections,
        }
        context.close()
    return {"passed": all_ok, "viewports": results}


FOCUS_ACTIVE_JS = """() => {
    const el = document.activeElement;
    if (!el || el === document.body || el === document.documentElement) {
        return { skipped: true };
    }
    const describe = (node) => {
        const id = node.id ? '#' + node.id : '';
        const cls = typeof node.className === 'string' && node.className.trim()
            ? '.' + node.className.trim().split(/\\s+/).slice(0, 3).join('.')
            : '';
        return node.tagName.toLowerCase() + id + cls;
    };
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const inViewport = (
        r.left >= -1 &&
        r.top >= -1 &&
        r.right <= window.innerWidth + 1 &&
        r.bottom <= window.innerHeight + 1
    );
    const ow = cs.outlineStyle !== 'none' ? (parseFloat(cs.outlineWidth) || 0) : 0;
    const oo = cs.outlineStyle !== 'none' ? (parseFloat(cs.outlineOffset) || 0) : 0;
    const hasOutline = cs.outlineStyle !== 'none' && ow > 0;
    const hasShadow = cs.boxShadow !== 'none';
    const hasVisibleFocus = hasOutline || hasShadow;

    const inflate = hasOutline ? ow + Math.max(0, oo) : 0;
    const obox = {
        left: r.left - inflate,
        top: r.top - inflate,
        right: r.right + inflate,
        bottom: r.bottom + inflate,
    };

    const clippedBy = [];
    let p = el.parentElement;
    while (p) {
        const pcs = getComputedStyle(p);
        const ovX = pcs.overflowX;
        const ovY = pcs.overflowY;
        const clipOv = new Set(['hidden', 'clip', 'auto', 'scroll']);
        if (clipOv.has(ovX) || clipOv.has(ovY)) {
            const pr = p.getBoundingClientRect();
            const hClip = clipOv.has(ovX) && (obox.left < pr.left - 1 || obox.right > pr.right + 1);
            const vClip = clipOv.has(ovY) && (obox.top < pr.top - 1 || obox.bottom > pr.bottom + 1);
            if (hClip || vClip) {
                clippedBy.push({
                    ancestor: describe(p),
                    overflowX: ovX,
                    overflowY: ovY,
                    obox,
                    ancestorRect: { left: pr.left, top: pr.top, right: pr.right, bottom: pr.bottom },
                });
            }
        }
        p = p.parentElement;
    }

    return {
        skipped: false,
        selector: describe(el),
        text: (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 60),
        inNav: Boolean(el.closest('nav[aria-label="Main navigation"]')),
        inViewport,
        hasVisibleFocus,
        outlineStyle: cs.outlineStyle,
        outlineWidth: cs.outlineWidth,
        outlineOffset: cs.outlineOffset,
        boxShadow: cs.boxShadow,
        clipped: clippedBy.length > 0,
        clippedBy,
    };
}"""


def run_keyboard_check(
    browser: Any, base_url: str, fixtures: dict[str, Any], *, negative_control: bool
) -> dict[str, Any]:
    vp_results: dict[str, Any] = {}
    all_ok = True
    for width, height in VIEWPORTS:
        vp_key = f"{width}x{height}"
        mock = MockBackend(fixtures, negative_control=negative_control)
        context, page = new_configured_page(
            browser,
            base_url,
            mock,
            width=width,
            height=height,
            negative_control=negative_control,
        )

        offenders: list[dict[str, Any]] = []
        reached_nav = False
        nav_item_text = ""
        stops_checked = 0
        for idx in range(1, 41):
            page.keyboard.press("Tab")
            info = page.evaluate(FOCUS_ACTIVE_JS)
            if not info or info.get("skipped"):
                continue
            stops_checked += 1
            if info["inNav"] and "Overview" not in info["text"] and not reached_nav:
                reached_nav = True
                nav_item_text = info["text"]
            if not info["inViewport"] or not info["hasVisibleFocus"] or info["clipped"]:
                offenders.append(
                    {
                        "tab_stop": idx,
                        "selector": info["selector"],
                        "text": info["text"],
                        "inViewport": info["inViewport"],
                        "hasVisibleFocus": info["hasVisibleFocus"],
                        "clipped": info["clipped"],
                        "clippedBy": info["clippedBy"],
                    }
                )

        # Verify keyboard activation on a non-Overview nav item
        switched_section = False
        new_heading = ""
        for _ in range(25):
            info = page.evaluate(FOCUS_ACTIVE_JS)
            if info and not info.get("skipped") and info["inNav"] and "Overview" not in info["text"]:
                reached_nav = True
                nav_item_text = info["text"]
                page.keyboard.press("Enter")
                page.wait_for_timeout(200)
                new_heading = page.locator("h1").inner_text().strip()
                switched_section = new_heading != "Make your next move."
                break
            page.keyboard.press("Tab")

        vp_passed = (
            stops_checked > 0
            and len(offenders) == 0
            and reached_nav
            and switched_section
            and len(mock.unmocked_requests) == 0
        )
        if not vp_passed:
            all_ok = False
        vp_results[vp_key] = {
            "passed": vp_passed,
            "stops_checked": stops_checked,
            "offender_count": len(offenders),
            "offenders": offenders[:20],
            "unmocked_requests": mock.unmocked_requests,
            "reached_nav": reached_nav,
            "focused_nav_item": nav_item_text,
            "switched_section": switched_section,
            "new_heading": new_heading,
        }
        context.close()
    return {"passed": all_ok, "viewports": vp_results}


def _hover_and_mousedown_transform(page: Page, locator: Any) -> tuple[str, str]:
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    assert box is not None, "Target element has no bounding box"
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    page.mouse.move(cx, cy)
    page.wait_for_timeout(150)
    hover_t = locator.evaluate("el => getComputedStyle(el).transform")
    page.mouse.down()
    page.wait_for_timeout(100)
    down_t = locator.evaluate("el => getComputedStyle(el).transform")
    # Move away before mouseup so we do not trigger a click navigation.
    page.mouse.move(0, 0)
    page.mouse.up()
    page.wait_for_timeout(100)
    return hover_t, down_t


def run_reduced_motion_check(
    browser: Any, base_url: str, fixtures: dict[str, Any], *, negative_control: bool
) -> dict[str, Any]:
    identity_values = {"none", "matrix(1, 0, 0, 1, 0, 0)"}
    vp_results: dict[str, Any] = {}
    all_ok = True
    for width, height in VIEWPORTS:
        vp_key = f"{width}x{height}"
        mock = MockBackend(fixtures, negative_control=negative_control)
        context, page = new_configured_page(
            browser,
            base_url,
            mock,
            width=width,
            height=height,
            reduced_motion="reduce",
            negative_control=negative_control,
        )

        primary_btn = page.locator("button.primary").first
        primary_hover_t, primary_down_t = _hover_and_mousedown_transform(page, primary_btn)

        secondary_btn = page.locator("button.secondary").first
        secondary_hover_t, secondary_down_t = _hover_and_mousedown_transform(page, secondary_btn)

        navigate_section(page, "Matches", "Matches")
        job_row = page.locator(".job-row").first
        job_row.wait_for(state="visible", timeout=5000)
        job_row.scroll_into_view_if_needed()
        job_row.hover()
        page.wait_for_timeout(150)
        row_hover_t = job_row.evaluate("el => getComputedStyle(el).transform")

        vp_passed = (
            primary_hover_t in identity_values
            and primary_down_t in identity_values
            and secondary_hover_t in identity_values
            and secondary_down_t in identity_values
            and row_hover_t in identity_values
            and len(mock.unmocked_requests) == 0
        )
        if not vp_passed:
            all_ok = False
        vp_results[vp_key] = {
            "passed": vp_passed,
            "primary_hover_transform": primary_hover_t,
            "primary_mousedown_transform": primary_down_t,
            "secondary_hover_transform": secondary_hover_t,
            "secondary_mousedown_transform": secondary_down_t,
            "job_row_hover_transform": row_hover_t,
            "unmocked_requests": mock.unmocked_requests,
        }
        context.close()
    return {"passed": all_ok, "viewports": vp_results}


def run_hover_check(
    browser: Any, base_url: str, fixtures: dict[str, Any], *, negative_control: bool
) -> dict[str, Any]:
    vp_results: dict[str, Any] = {}
    all_ok = True
    for width, height in VIEWPORTS:
        vp_key = f"{width}x{height}"
        mock = MockBackend(fixtures, negative_control=negative_control)
        context, page = new_configured_page(
            browser,
            base_url,
            mock,
            width=width,
            height=height,
            negative_control=negative_control,
        )

        primary_btn = page.locator("button.primary").first
        primary_btn.scroll_into_view_if_needed()
        rest = primary_btn.evaluate(
            "el => ({ transform: getComputedStyle(el).transform, backgroundColor: getComputedStyle(el).backgroundColor })"
        )
        primary_btn.hover()
        page.wait_for_timeout(250)
        hovered = primary_btn.evaluate(
            "el => ({ transform: getComputedStyle(el).transform, backgroundColor: getComputedStyle(el).backgroundColor })"
        )
        changed = rest["transform"] != hovered["transform"]
        vp_passed = changed and len(mock.unmocked_requests) == 0
        if not vp_passed:
            all_ok = False
        vp_results[vp_key] = {
            "passed": vp_passed,
            "rest": rest,
            "hovered": hovered,
            "unmocked_requests": mock.unmocked_requests,
        }
        context.close()
    return {"passed": all_ok, "viewports": vp_results}


def run_workflow_checks(
    browser: Any, base_url: str, fixtures: dict[str, Any], *, negative_control: bool
) -> dict[str, Any]:
    mock = MockBackend(fixtures, negative_control=negative_control)
    context, page = new_configured_page(
        browser,
        base_url,
        mock,
        width=1440,
        height=900,
        negative_control=negative_control,
    )
    page.on("dialog", lambda d: d.accept())

    # a) Job detail & Generate CV
    try:
        navigate_section(page, "Matches", "Matches")
        first_job = page.locator(".job-row").first
        first_job.wait_for(state="visible", timeout=5000)
        first_job.click()
        detail_heading = page.locator("section.panel h2", has_text="Cyber Security Intern")
        detail_heading.wait_for(state="visible", timeout=5000)
        page.locator("button", has_text="Generate CV").click()
        doc_entry = page.locator(".record strong", has_text="CV · v1")
        doc_entry.wait_for(state="visible", timeout=3000)
        cv_post = [
            m
            for m in mock.mutations
            if m["method"] == "POST" and m["path"] == "/api/jobs/101/documents"
        ]
        wf_a = {
            "passed": detail_heading.is_visible()
            and doc_entry.is_visible()
            and len(cv_post) == 1
            and cv_post[0]["body"] == {"kind": "cv"},
            "mutations": cv_post,
        }
    except Exception as exc:
        wf_a = {"passed": False, "error": str(exc)}

    # b) Review AI task card (Failed, friendly usage-limit hint, closed Technical details, Retry -> error, Superseded collapsed)
    try:
        navigate_section(page, "Review", "Review")
        task_card = page.locator(".task-card").first
        task_card.wait_for(state="visible", timeout=5000)
        has_failed = task_card.locator(".chip-danger", has_text="Failed").is_visible()
        has_hint = task_card.locator(
            ".warning-text", has_text="The AI provider hit its usage limit."
        ).is_visible()
        has_tech_details = task_card.locator(
            "details.task-tech-details summary", has_text="Technical details"
        ).is_visible()
        has_superseded = page.locator(
            "details.superseded-tasks summary", has_text="Superseded (1)"
        ).is_visible()

        task_card.locator("button", has_text="Retry with AI").click()
        retry_err = task_card.locator(".danger-text")
        retry_err.wait_for(state="visible", timeout=5000)
        retry_err_visible = retry_err.is_visible()

        retry_posts = [
            m for m in mock.mutations if m["path"] == "/api/ai/tasks/501/retry"
        ]
        wf_b = {
            "passed": has_failed
            and has_hint
            and has_tech_details
            and has_superseded
            and retry_err_visible
            and len(retry_posts) == 1,
            "has_failed": has_failed,
            "has_hint": has_hint,
            "has_tech_details": has_tech_details,
            "has_superseded": has_superseded,
            "retry_err_visible": retry_err_visible,
        }
    except Exception as exc:
        wf_b = {"passed": False, "error": str(exc)}

    # c) Review approve flow
    try:
        page.locator("button", has_text="Tick all").click()
        apply_btn = page.locator("button", has_text="Apply to 2 ticked")
        apply_btn_visible = apply_btn.is_visible()
        apply_btn.click()
        runner_msg = page.locator(".review-actions .muted")
        runner_msg.wait_for(state="visible", timeout=5000)
        page.locator(".review-actions .muted", has_text="Runner finished.").wait_for(
            state="visible", timeout=5000
        )
        approve_posts = [m for m in mock.mutations if m["path"] == "/api/review/approve"]
        apply_posts = [m for m in mock.mutations if m["path"] == "/api/apply/run"]
        wf_c = {
            "passed": apply_btn_visible
            and len(approve_posts) == 1
            and len(apply_posts) == 1
            and len(mock.unmocked_requests) == 0,
            "approve_body": approve_posts[0]["body"] if approve_posts else None,
            "runner_status": runner_msg.inner_text(),
            "unmocked_requests": mock.unmocked_requests,
        }
    except Exception as exc:
        wf_c = {"passed": False, "error": str(exc)}

    # d) Tracker pagination & filter reset
    try:
        navigate_section(page, "Tracker", "Tracker")
        page_1_label = page.locator(".pagination span", has_text="Page 1 of 2")
        page_1_label.wait_for(state="visible", timeout=5000)
        page_1_ok = page_1_label.is_visible()
        page.locator(".pagination button", has_text="Next").click()
        page_2_label = page.locator(".pagination span", has_text="Page 2 of 2")
        page_2_label.wait_for(state="visible", timeout=5000)
        page_2_ok = page_2_label.is_visible()

        company_input = page.locator("label", has_text="Company").locator("input")
        company_input.fill("DarkMatter")
        page_reset_label = page.locator(".pagination span", has_text="Page 1 of 1")
        page_reset_label.wait_for(state="visible", timeout=5000)
        page_reset_ok = page_reset_label.is_visible()
        wf_d = {
            "passed": page_1_ok and page_2_ok and page_reset_ok,
            "page_1_ok": page_1_ok,
            "page_2_ok": page_2_ok,
            "page_reset_ok": page_reset_ok,
        }
    except Exception as exc:
        wf_d = {"passed": False, "error": str(exc)}

    # e) Settings buttons on one row at 1440
    try:
        navigate_section(page, "Settings", "Settings")
        save_btn = page.locator("button", has_text="Save & test connection")
        clear_btn = page.locator("button", has_text="Clear session")
        save_btn.wait_for(state="visible", timeout=5000)
        clear_btn.wait_for(state="visible", timeout=5000)
        b1 = save_btn.bounding_box()
        b2 = clear_btn.bounding_box()
        same_row = bool(b1 and b2 and abs(b1["y"] - b2["y"]) < 10 and b2["x"] > b1["x"])
        wf_e = {
            "passed": save_btn.is_visible() and clear_btn.is_visible() and same_row,
            "save_box": b1,
            "clear_box": b2,
            "same_row": same_row,
        }
    except Exception as exc:
        wf_e = {"passed": False, "error": str(exc)}

    context.close()
    return {
        "job_detail_cv": wf_a,
        "review_ai_task": wf_b,
        "review_approve": wf_c,
        "tracker_pagination": wf_d,
        "settings_row": wf_e,
        "unmocked_requests": mock.unmocked_requests,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run E2E Playwright checks.")
    parser.add_argument("--base-url", default="http://127.0.0.1:3210")
    parser.add_argument(
        "--out",
        default=str(EVIDENCE_DIR / "e2e.json"),
        help="Path to write JSON summary",
    )
    parser.add_argument(
        "--negative-control",
        action="store_true",
        help="Inject broken styles and failing CV generation to prove checks catch defects",
    )
    args = parser.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    fixtures = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            viewports = run_viewport_checks(
                browser, args.base_url, fixtures, negative_control=args.negative_control
            )
            tap_size = run_tap_size_check(
                browser, args.base_url, fixtures, negative_control=args.negative_control
            )
            contrast = run_contrast_checks(
                browser, args.base_url, fixtures, negative_control=args.negative_control
            )
            keyboard = run_keyboard_check(
                browser, args.base_url, fixtures, negative_control=args.negative_control
            )
            reduced_motion = run_reduced_motion_check(
                browser, args.base_url, fixtures, negative_control=args.negative_control
            )
            hover = run_hover_check(
                browser, args.base_url, fixtures, negative_control=args.negative_control
            )
            workflows = run_workflow_checks(
                browser, args.base_url, fixtures, negative_control=args.negative_control
            )
        finally:
            browser.close()

    checks = {
        "viewports": viewports,
        "tap_size_390": tap_size,
        "contrast": contrast,
        "keyboard_focus": keyboard,
        "reduced_motion": reduced_motion,
        "hover": hover,
        "workflows": workflows,
    }

    all_passed = (
        all(v["passed"] for v in viewports.values())
        and tap_size["passed"]
        and contrast["passed"]
        and keyboard["passed"]
        and reduced_motion["passed"]
        and hover["passed"]
        and all(
            v["passed"]
            for k, v in workflows.items()
            if isinstance(v, dict) and "passed" in v
        )
        and len(workflows.get("unmocked_requests", [])) == 0
    )

    summary = {
        "passed": all_passed,
        "negative_control": args.negative_control,
        "base_url": args.base_url,
        "checks": checks,
    }
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({"passed": all_passed, "negative_control": args.negative_control, "summary_path": str(out_path)}))
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())

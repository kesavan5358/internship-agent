"""Browser form detection, inspection, and snapshotting for ATS portals."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Page, sync_playwright


@dataclass
class FormField:
    key: str
    label: str
    kind: str  # text|textarea|email|tel|url|select|checkbox|radio|file
    required: bool
    options: list[str]


@dataclass
class FormSnapshot:
    adapter: str
    form_url: str
    fields: list[FormField]
    blocker: str | None


@dataclass
class Adapter:
    name: str
    hosts: tuple[str, ...]

    def form_url(self, apply_url: str) -> str:
        parsed = urlparse(apply_url)
        host = (parsed.hostname or "").lower()
        if host not in self.hosts:
            return apply_url
        if self.name == "lever":
            clean = apply_url.rstrip("/")
            if not clean.endswith("/apply"):
                return f"{clean}/apply"
            return apply_url
        if self.name == "ashby":
            clean = apply_url.rstrip("/")
            if not clean.endswith("/application"):
                return f"{clean}/application"
            return apply_url
        return apply_url


ADAPTERS: dict[str, Adapter] = {
    "greenhouse": Adapter(
        name="greenhouse",
        hosts=("boards.greenhouse.io", "job-boards.greenhouse.io"),
    ),
    "lever": Adapter(
        name="lever",
        hosts=("jobs.lever.co",),
    ),
    "ashby": Adapter(
        name="ashby",
        hosts=("jobs.ashbyhq.com",),
    ),
    "smartrecruiters": Adapter(
        name="smartrecruiters",
        hosts=("jobs.smartrecruiters.com",),
    ),
}


def adapter_for(source: str, apply_url: str) -> Adapter | None:
    src_key = (source or "").strip().lower()
    if src_key in ADAPTERS:
        return ADAPTERS[src_key]
    if apply_url:
        try:
            parsed = urlparse(apply_url)
            host = (parsed.hostname or "").lower()
            for adapter in ADAPTERS.values():
                if host in adapter.hosts:
                    return adapter
        except Exception:
            pass
    return None


def detect_blocker(page: Page) -> str | None:
    captcha_eval = """() => {
        const iframes = Array.from(document.querySelectorAll('iframe'));
        for (const iframe of iframes) {
            const src = (iframe.getAttribute('src') || '').toLowerCase();
            if (src.includes('recaptcha') || src.includes('hcaptcha') || src.includes('turnstile')) {
                return true;
            }
        }
        const els = Array.from(document.querySelectorAll('*'));
        for (const el of els) {
            const id = (el.getAttribute('id') || '').toLowerCase();
            const cls = (el.getAttribute('class') || '').toLowerCase();
            if (id.includes('recaptcha') || cls.includes('recaptcha') ||
                id.includes('hcaptcha') || cls.includes('hcaptcha') ||
                id.includes('turnstile') || cls.includes('turnstile')) {
                return true;
            }
        }
        return false;
    }"""
    if page.evaluate(captcha_eval):
        return "captcha"

    login_eval = """() => {
        const pwInputs = Array.from(document.querySelectorAll('input[type="password"]'));
        for (const pw of pwInputs) {
            const style = window.getComputedStyle(pw);
            if (style.display !== 'none' && style.visibility !== 'hidden' &&
                (pw.offsetWidth > 0 || pw.offsetHeight > 0 || pw.getClientRects().length > 0)) {
                return true;
            }
        }
        return false;
    }"""
    if page.evaluate(login_eval):
        return "login"

    has_form_els = page.evaluate("() => document.querySelectorAll('input, textarea, select').length > 0")
    if not has_form_els:
        return "unsupported"

    return None


_EXTRACT_FIELDS_JS = """() => {
    function isVisible(el) {
        if (!el) return false;
        if (el.type === 'hidden') return false;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') return false;
        return (el.offsetWidth > 0 || el.offsetHeight > 0 || el.getClientRects().length > 0);
    }

    function getOptionText(el, key) {
        let label = '';
        const id = el.getAttribute('id');
        if (id) {
            try {
                const lbl = document.querySelector(`label[for="${CSS.escape(id)}"]`);
                if (lbl && lbl.innerText && lbl.innerText.trim()) {
                    label = lbl.innerText.trim();
                }
            } catch (e) {}
        }
        if (!label) {
            const parentLabel = el.closest('label');
            if (parentLabel && parentLabel.innerText && parentLabel.innerText.trim()) {
                label = parentLabel.innerText.trim();
            }
        }
        if (!label) {
            const ariaLabel = el.getAttribute('aria-label');
            if (ariaLabel && ariaLabel.trim()) {
                label = ariaLabel.trim();
            }
        }
        if (!label) {
            const val = el.getAttribute('value');
            if (val && val.trim()) {
                label = val.trim();
            }
        }
        if (!label) {
            label = key;
        }
        return label.replace(/\\s*\\*+\\s*$/, '').trim();
    }

    function getGroupLabel(el, key) {
        const fieldset = el.closest('fieldset');
        if (fieldset) {
            const legend = fieldset.querySelector('legend');
            if (legend && legend.innerText && legend.innerText.trim()) {
                return legend.innerText.trim();
            }
        }
        try {
            const lblForKey = document.querySelector(`label[for="${CSS.escape(key)}"]`);
            if (lblForKey && lblForKey.innerText && lblForKey.innerText.trim()) {
                return lblForKey.innerText.trim();
            }
        } catch (e) {}
        return '';
    }

    function getFieldLabel(el, key) {
        const id = el.getAttribute('id');
        if (id) {
            try {
                const lbl = document.querySelector(`label[for="${CSS.escape(id)}"]`);
                if (lbl && lbl.innerText && lbl.innerText.trim()) {
                    return lbl.innerText.trim();
                }
            } catch (e) {}
        }
        const parentLabel = el.closest('label');
        if (parentLabel && parentLabel.innerText && parentLabel.innerText.trim()) {
            return parentLabel.innerText.trim();
        }
        const ariaLabel = el.getAttribute('aria-label');
        if (ariaLabel && ariaLabel.trim()) {
            return ariaLabel.trim();
        }
        const placeholder = el.getAttribute('placeholder');
        if (placeholder && placeholder.trim()) {
            return placeholder.trim();
        }
        return key;
    }

    const allEls = Array.from(document.querySelectorAll('input, textarea, select'));
    const fieldsByKey = new Map();
    const resultOrder = [];

    for (const el of allEls) {
        const tag = el.tagName.toLowerCase();
        let type = (el.getAttribute('type') || 'text').toLowerCase();

        if (type === 'hidden' || type === 'submit' || type === 'button' || type === 'reset' || type === 'image') {
            continue;
        }
        if (!isVisible(el)) {
            continue;
        }

        const nameAttr = el.getAttribute('name');
        const idAttr = el.getAttribute('id');
        const key = (nameAttr && nameAttr.trim()) ? nameAttr.trim() : ((idAttr && idAttr.trim()) ? idAttr.trim() : '');
        if (!key) {
            continue;
        }

        let kind = 'text';
        if (tag === 'textarea') {
            kind = 'textarea';
        } else if (tag === 'select') {
            kind = 'select';
        } else if (['text', 'email', 'tel', 'url', 'checkbox', 'radio', 'file'].includes(type)) {
            kind = type;
        }

        const isElRequired = el.hasAttribute('required') || el.getAttribute('aria-required') === 'true';

        if (kind === 'radio' || kind === 'checkbox') {
            const optText = getOptionText(el, key);
            if (fieldsByKey.has(key)) {
                const existing = fieldsByKey.get(key);
                if (optText && !existing.options.includes(optText)) {
                    existing.options.push(optText);
                }
                if (isElRequired) {
                    existing.required = true;
                }
                continue;
            }

            let rawLabel = getGroupLabel(el, key);
            if (!rawLabel) {
                rawLabel = getFieldLabel(el, key);
            }
            const labelEndsWithStar = /\\*\\s*$/.test(rawLabel.trim());
            const required = isElRequired || labelEndsWithStar;
            const cleanLabel = rawLabel.replace(/\\s*\\*+\\s*$/, '').trim() || key;

            const fieldObj = {
                key: key,
                label: cleanLabel,
                kind: kind,
                required: required,
                options: optText ? [optText] : []
            };
            fieldsByKey.set(key, fieldObj);
            resultOrder.push(fieldObj);
        } else if (kind === 'select') {
            const rawLabel = getFieldLabel(el, key);
            const labelEndsWithStar = /\\*\\s*$/.test(rawLabel.trim());
            const required = isElRequired || labelEndsWithStar;
            const cleanLabel = rawLabel.replace(/\\s*\\*+\\s*$/, '').trim() || key;

            const options = [];
            for (const opt of Array.from(el.querySelectorAll('option'))) {
                const val = opt.getAttribute('value');
                const text = (opt.innerText || opt.textContent || '').trim();
                if (val === '' || !text) {
                    continue;
                }
                options.push(text);
            }

            const fieldObj = {
                key: key,
                label: cleanLabel,
                kind: kind,
                required: required,
                options: options
            };
            fieldsByKey.set(key, fieldObj);
            resultOrder.push(fieldObj);
        } else {
            const rawLabel = getFieldLabel(el, key);
            const labelEndsWithStar = /\\*\\s*$/.test(rawLabel.trim());
            const required = isElRequired || labelEndsWithStar;
            const cleanLabel = rawLabel.replace(/\\s*\\*+\\s*$/, '').trim() || key;

            const fieldObj = {
                key: key,
                label: cleanLabel,
                kind: kind,
                required: required,
                options: []
            };
            fieldsByKey.set(key, fieldObj);
            resultOrder.push(fieldObj);
        }
    }

    const checkboxCounts = new Map();
    for (const el of allEls) {
        if ((el.getAttribute('type') || '').toLowerCase() === 'checkbox' && isVisible(el)) {
            const nameAttr = el.getAttribute('name');
            const idAttr = el.getAttribute('id');
            const k = (nameAttr && nameAttr.trim()) ? nameAttr.trim() : ((idAttr && idAttr.trim()) ? idAttr.trim() : '');
            if (k) {
                checkboxCounts.set(k, (checkboxCounts.get(k) || 0) + 1);
            }
        }
    }
    for (const f of resultOrder) {
        if (f.kind === 'checkbox' && (checkboxCounts.get(f.key) || 0) <= 1) {
            f.options = [];
        }
    }

    return resultOrder;
}"""


def read_form(page: Page, adapter: Adapter, form_url: str) -> FormSnapshot:
    fields_data = page.evaluate(_EXTRACT_FIELDS_JS)
    fields = [
        FormField(
            key=d["key"],
            label=d["label"],
            kind=d["kind"],
            required=d["required"],
            options=d["options"],
        )
        for d in fields_data
    ]
    blocker = detect_blocker(page)
    return FormSnapshot(
        adapter=adapter.name,
        form_url=form_url,
        fields=fields,
        blocker=blocker,
    )


def snapshot_url(url: str, adapter: Adapter, screenshot_to: Path) -> FormSnapshot:
    form_url = adapter.form_url(url)
    screenshot_to = Path(screenshot_to)
    screenshot_to.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            page = context.new_page()
            page.goto(form_url, timeout=30000, wait_until="domcontentloaded")
            blocker = detect_blocker(page)
            if blocker:
                fields = []
            else:
                snapshot = read_form(page, adapter, form_url)
                fields = snapshot.fields
            page.screenshot(path=str(screenshot_to), full_page=True)
            return FormSnapshot(
                adapter=adapter.name,
                form_url=form_url,
                fields=fields,
                blocker=blocker,
            )
        finally:
            browser.close()

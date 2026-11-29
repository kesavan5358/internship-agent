"""Multi-step job board wizard engine for LinkedIn Easy Apply and Indeed Apply."""
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Locator, Page, sync_playwright

from .apply_contracts import BAD_URL, SubmitOutcome, is_confirmed
from .browser_forms import FormField, FormSnapshot

BOARDS: dict[str, dict] = {
    "linkedin": {
        "apply_button": [
            "button.jobs-apply-button",
            "button[aria-label*='Easy Apply']",
            "button:has-text('Easy Apply')",
            ".jobs-apply-button",
        ],
        "modal_container": [
            ".jobs-easy-apply-modal",
            "[data-test-modal]",
            ".artdeco-modal",
            "div[role='dialog']",
        ],
        "step_container": [
            ".step-container:not([style*='display: none'])",
            ".jobs-easy-apply-modal div[data-step]:not([style*='display: none'])",
            ".jobs-easy-apply-modal",
        ],
        "next_button": [
            "button[aria-label='Continue to next step']",
            "button[aria-label='Review your application']",
            "button.next-btn",
            "button:has-text('Next')",
            "button:has-text('Review')",
            "button[data-easy-apply-next-button]",
        ],
        "submit_button": [
            "button[aria-label='Submit application']",
            "button.submit-btn",
            "button:has-text('Submit application')",
            "button:has-text('Submit')",
        ],
        "dismiss_button": [
            "button[aria-label='Dismiss']",
            "button.artdeco-modal__dismiss",
            "button[data-test-modal-close-btn]",
        ],
        "discard_button": [
            "button[data-control-name='discard_application_confirm_btn']",
            "button.discard-btn",
            "button[data-test-dialog-secondary-action]",
            "button:has-text('Discard')",
        ],
        "follow_company": [
            "input[name='follow-company']",
            "input[id*='follow-company']",
            "#follow-company",
            "input[type='checkbox']:has-text('Follow')",
        ],
        "success_indicator": [
            "Application submitted",
            "Your application was sent",
            "h3:has-text('Application submitted')",
            ".artdeco-inline-feedback--success",
        ],
    },
    "indeed": {
        "apply_button": [
            "button.indeed-apply-button",
            "a.indeed-apply-button",
            "button:has-text('Apply now')",
            "a:has-text('Apply now')",
            "[data-indeed-apply-button]",
        ],
        "modal_container": [
            "#indeed-apply-widget",
            ".indeed-apply-container",
            "form",
            "body",
        ],
        "step_container": [
            ".step-container:not([style*='display: none'])",
            "#indeed-apply-widget",
            "form",
            "body",
        ],
        "next_button": [
            "button.continue-btn",
            "button:has-text('Continue')",
            "button:has-text('Next')",
            "button[type='submit']:has-text('Continue')",
            "input[type='submit'][value*='Continue']",
        ],
        "submit_button": [
            "button[aria-label='Submit your application']",
            "button.submit-btn",
            "button:has-text('Submit your application')",
            "button:has-text('Submit application')",
            "button:has-text('Submit')",
            "input[type='submit'][value*='Submit']",
        ],
        "dismiss_button": [
            "a[aria-label='Close']",
            "button[aria-label='Close']",
            "a:has-text('Cancel')",
            "button:has-text('Cancel')",
            "a.cancel-link",
        ],
        "discard_button": [
            "button:has-text('Discard')",
            "button:has-text('Yes')",
        ],
        "follow_company": [
            "input[name='follow-company']",
            "input[name='follow']",
            "#follow-company",
        ],
        "success_indicator": [
            "Application submitted",
            "Your application has been submitted",
            "h1:has-text('Application submitted')",
        ],
    },
}

BOARD_DAILY_CAP = 3
BOARD_HEADLESS = True  # shortcut, live validation may need False


def board_for(url: str) -> str | None:
    if not url:
        return None
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            return "linkedin"
        if host == "indeed.com" or host.endswith(".indeed.com"):
            return "indeed"
    except Exception:
        return None
    return None


def profile_dir(data_dir: Path, board: str) -> Path:
    return Path(data_dir) / "browser-profiles" / board


def check_profile(path: Path, data_dir: Path) -> str | None:
    path = Path(path)
    data_dir = Path(data_dir)

    if path.is_symlink():
        return "profile_unsafe"

    try:
        resolved_path = path.resolve()
        resolved_data = data_dir.resolve()
        rel = resolved_path.relative_to(resolved_data)
        if rel == Path(".") or str(rel).startswith(".."):
            return "profile_unsafe"
    except (ValueError, RuntimeError):
        return "profile_unsafe"

    if not path.exists():
        return "login"

    st_mode = path.stat().st_mode & 0o777
    if st_mode != 0o700:
        return "profile_unsafe"

    try:
        if not any(path.iterdir()):
            return "login"
    except Exception:
        return "profile_unsafe"

    return None


def detect_blocker(page: Page, board: str) -> str | None:
    try:
        url = page.url.lower()
    except Exception:
        url = ""

    # 1. Captcha detection (priority)
    captcha_eval = """() => {
        const iframes = Array.from(document.querySelectorAll('iframe'));
        for (const iframe of iframes) {
            const src = (iframe.getAttribute('src') || '').toLowerCase();
            if (src.includes('recaptcha') || src.includes('hcaptcha') || src.includes('turnstile') || src.includes('arkose') || src.includes('funcaptcha')) {
                return true;
            }
        }
        const els = Array.from(document.querySelectorAll('*'));
        for (const el of els) {
            const id = (el.getAttribute('id') || '').toLowerCase();
            const cls = (el.getAttribute('class') || '').toLowerCase();
            if (id.includes('recaptcha') || cls.includes('recaptcha') ||
                id.includes('hcaptcha') || cls.includes('hcaptcha') ||
                id.includes('turnstile') || cls.includes('turnstile') ||
                id.includes('arkose') || cls.includes('arkose')) {
                return true;
            }
        }
        const bodyText = (document.body ? document.body.innerText : '').toLowerCase();
        if (bodyText.includes('security check') || bodyText.includes('verify you are human') || bodyText.includes("prove you're not a robot")) {
            return true;
        }
        return false;
    }"""
    try:
        if "/captcha" in url or page.evaluate(captcha_eval):
            return "captcha"
    except Exception:
        pass

    # 2. MFA / Checkpoint detection
    mfa_eval = """() => {
        const bodyText = (document.body ? document.body.innerText : '').toLowerCase();
        if (bodyText.includes('two-step verification') || bodyText.includes('verification code') || bodyText.includes('enter the code') || bodyText.includes('security code')) {
            return true;
        }
        const pinInput = document.querySelector('input[name*="pin"], input[id*="pin"], input[name*="code"], input[id*="code"], input[name*="challenge"]');
        if (pinInput) {
            return true;
        }
        return false;
    }"""
    try:
        if "/checkpoint" in url or "/challenge" in url or "two-step" in url:
            return "mfa"
        if page.evaluate(mfa_eval):
            return "mfa"
    except Exception:
        pass

    # 3. Login / Authwall detection
    login_eval = """() => {
        const pwInputs = Array.from(document.querySelectorAll('input[type="password"]'));
        for (const pw of pwInputs) {
            const style = window.getComputedStyle(pw);
            if (style.display !== 'none' && style.visibility !== 'hidden' &&
                (pw.offsetWidth > 0 || pw.offsetHeight > 0 || pw.getClientRects().length > 0)) {
                return true;
            }
        }
        const authEls = document.querySelectorAll('.authwall, [data-test-id="authwall"], .auth-container');
        if (authEls.length > 0) {
            return true;
        }
        const bodyText = (document.body ? document.body.innerText : '').toLowerCase();
        if (bodyText.includes('sign in to linkedin') || bodyText.includes('sign in to indeed') || bodyText.includes('sign in')) {
            return true;
        }
        return false;
    }"""
    try:
        if "/login" in url or "/auth" in url or "/signin" in url:
            return "login"
        if page.evaluate(login_eval):
            return "login"
    except Exception:
        pass

    return None


def _find_first_matching(page: Page, selectors: list[str]) -> Locator | None:
    for sel in selectors:
        try:
            loc = page.locator(sel)
            if loc.count() > 0:
                for i in range(loc.count()):
                    cand = loc.nth(i)
                    if cand.is_visible():
                        return cand
        except Exception:
            continue
    for sel in selectors:
        try:
            loc = page.locator(sel)
            if loc.count() > 0:
                return loc.first
        except Exception:
            continue
    return None


def _has_unsupported_required_widget(page: Page, board: str) -> bool:
    js = """() => {
        const selectors = [
            '[role="combobox"]',
            '[role="listbox"]',
            '.typeahead',
            '[data-test-typeahead]',
            '[aria-autocomplete="list"]',
            '[class*="typeahead"]',
            '[class*="assessment"]',
            '[id*="assessment"]',
            '[data-test-assessment]'
        ];
        for (const sel of selectors) {
            const els = Array.from(document.querySelectorAll(sel));
            for (const el of els) {
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') continue;
                if (el.offsetWidth === 0 && el.offsetHeight === 0 && el.getClientRects().length === 0) continue;

                const isReq = el.hasAttribute('required') ||
                              el.getAttribute('aria-required') === 'true' ||
                              el.querySelector('[required]') !== null ||
                              el.querySelector('[aria-required="true"]') !== null;
                const id = el.getAttribute('id') || (el.querySelector('input') ? el.querySelector('input').getAttribute('id') : '');
                let hasStar = false;
                if (id) {
                    try {
                        const lbl = document.querySelector(`label[for="${CSS.escape(id)}"]`);
                        if (lbl && /\\*\\s*$/.test(lbl.innerText.trim())) hasStar = true;
                    } catch (e) {}
                }
                const parentLabel = el.closest('label');
                if (parentLabel && /\\*\\s*$/.test(parentLabel.innerText.trim())) hasStar = true;
                const ariaLabel = el.getAttribute('aria-label') || '';
                if (/\\*\\s*$/.test(ariaLabel.trim())) hasStar = true;

                if (isReq || hasStar) {
                    return true;
                }
            }
        }
        return false;
    }"""
    try:
        return bool(page.evaluate(js))
    except Exception:
        return False


_EXTRACT_STEP_FIELDS_JS = """() => {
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

    // Determine current container: modal or active step or form
    let container = document.querySelector('.step-container:not(.hidden):not([style*="display: none"])');
    if (!container) {
        container = document.querySelector('.jobs-easy-apply-modal:not(.hidden):not([style*="display: none"])') ||
                    document.querySelector('#indeed-apply-widget') ||
                    document.querySelector('form') ||
                    document.body;
    }

    const allEls = Array.from(container.querySelectorAll('input, textarea, select'));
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
        const rawKey = (nameAttr && nameAttr.trim()) ? nameAttr.trim() : ((idAttr && idAttr.trim()) ? idAttr.trim() : '');
        if (!rawKey) {
            continue;
        }

        // Exclude follow-company checkboxes from wizard application questions
        if (rawKey === 'follow-company' || rawKey === 'follow' || idAttr === 'follow-company') {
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
            const optText = getOptionText(el, rawKey);
            if (fieldsByKey.has(rawKey)) {
                const existing = fieldsByKey.get(rawKey);
                if (optText && !existing.options.includes(optText)) {
                    existing.options.push(optText);
                }
                if (isElRequired) {
                    existing.required = true;
                }
                continue;
            }

            let rawLabel = getGroupLabel(el, rawKey);
            if (!rawLabel) {
                rawLabel = getFieldLabel(el, rawKey);
            }
            const labelEndsWithStar = /\\*\\s*$/.test(rawLabel.trim());
            const required = isElRequired || labelEndsWithStar;
            const cleanLabel = rawLabel.replace(/\\s*\\*+\\s*$/, '').trim() || rawKey;

            const fieldObj = {
                key: rawKey,
                label: cleanLabel,
                kind: kind,
                required: required,
                options: optText ? [optText] : []
            };
            fieldsByKey.set(rawKey, fieldObj);
            resultOrder.push(fieldObj);
        } else if (kind === 'select') {
            const rawLabel = getFieldLabel(el, rawKey);
            const labelEndsWithStar = /\\*\\s*$/.test(rawLabel.trim());
            const required = isElRequired || labelEndsWithStar;
            const cleanLabel = rawLabel.replace(/\\s*\\*+\\s*$/, '').trim() || rawKey;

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
                key: rawKey,
                label: cleanLabel,
                kind: kind,
                required: required,
                options: options
            };
            fieldsByKey.set(rawKey, fieldObj);
            resultOrder.push(fieldObj);
        } else {
            const rawLabel = getFieldLabel(el, rawKey);
            const labelEndsWithStar = /\\*\\s*$/.test(rawLabel.trim());
            const required = isElRequired || labelEndsWithStar;
            const cleanLabel = rawLabel.replace(/\\s*\\*+\\s*$/, '').trim() || rawKey;

            const fieldObj = {
                key: rawKey,
                label: cleanLabel,
                kind: kind,
                required: required,
                options: []
            };
            fieldsByKey.set(rawKey, fieldObj);
            resultOrder.push(fieldObj);
        }
    }

    return resultOrder;
}"""


def _extract_step_fields(page: Page, board: str, step: int) -> list[FormField]:
    fields_data = page.evaluate(_EXTRACT_STEP_FIELDS_JS)
    result: list[FormField] = []
    for d in fields_data:
        raw_key = d["key"]
        result.append(
            FormField(
                key=f"s{step}:{raw_key}",
                label=d["label"],
                kind=d["kind"],
                required=d["required"],
                options=d["options"],
            )
        )
    return result


def _fill_field(page: Page, board: str, field: FormField, val: Any, files: dict[str, Any]) -> str | None:
    raw_key = field.key.split(":", 1)[1] if ":" in field.key else field.key

    if field.kind == "file":
        fpath = files.get(field.key) or files.get(raw_key)
        if fpath is None:
            if val and (isinstance(val, Path) or (isinstance(val, str) and Path(val).exists())):
                fpath = val
        if field.required and (fpath is None or not Path(fpath).exists()):
            return f"missing file for {field.key}"
        if fpath is not None and Path(fpath).exists():
            loc = page.locator(f'input[type="file"][name="{raw_key}"], input[type="file"]#{raw_key}, input[type="file"]').first
            try:
                loc.set_input_files(str(fpath))
            except Exception as e:
                return f"failed to upload file {field.key}: {e}"
        return None

    if field.kind in ("text", "email", "tel", "url", "textarea"):
        v = "" if val is None else str(val).strip()
        if field.required and not v:
            return f"required field {field.key} is empty"
        if v:
            loc = page.locator(f'[name="{raw_key}"], #{raw_key}').first
            try:
                loc.fill(v)
            except Exception as e:
                return f"failed to fill {field.key}: {e}"
        return None

    if field.kind == "select":
        v = "" if val is None else str(val).strip()
        if field.required and not v:
            return f"required field {field.key} is empty"
        if v:
            loc = page.locator(f'select[name="{raw_key}"], select#{raw_key}').first
            options_data = loc.evaluate(
                """el => Array.from(el.options).map(o => ({
                    value: o.value,
                    text: (o.text || '').trim(),
                    label: (o.label || '').trim()
                }))"""
            )
            matched = False
            for opt in options_data:
                if opt["value"] == v or opt["text"] == v or opt["label"] == v:
                    matched = True
                    try:
                        loc.select_option(value=opt["value"])
                    except Exception:
                        loc.select_option(label=opt["label"] or opt["text"])
                    break
            if not matched:
                return f"select value {v} not an option for {field.key}"
        return None

    if field.kind == "radio":
        v = "" if val is None else str(val).strip()
        if field.required and not v:
            return f"required field {field.key} is empty"
        if v:
            radios = page.locator(f'input[type="radio"][name="{raw_key}"]')
            count = radios.count()
            matched = False
            for i in range(count):
                r = radios.nth(i)
                rval = r.get_attribute("value") or ""
                rid = r.get_attribute("id")
                label_text = ""
                if rid:
                    try:
                        label_text = page.locator(f'label[for="{rid}"]').inner_text().strip()
                    except Exception:
                        pass
                if not label_text:
                    try:
                        label_text = r.locator("xpath=ancestor::label[1]").inner_text().strip()
                    except Exception:
                        pass
                if rval == v or label_text == v:
                    r.check()
                    matched = True
                    break
            if not matched:
                return f"radio value {v} not an option for {field.key}"
        return None

    if field.kind == "checkbox":
        v = "" if val is None else str(val)
        truthy = str(v).strip() != "" and str(v).strip().lower() not in {"no", "false", "0", "off"}
        if field.required and not truthy:
            return f"required field {field.key} is unchecked"
        loc = page.locator(f'input[type="checkbox"][name="{raw_key}"], input[type="checkbox"]#{raw_key}').first
        if truthy:
            loc.check()
        else:
            loc.uncheck()
        return None

    return None


def _discard_application(page: Page, board: str, is_new_page: bool = False) -> None:
    if is_new_page:
        try:
            if not page.is_closed():
                page.close()
            return
        except Exception:
            pass

    cfg = BOARDS.get(board, {})
    dismiss_btn = _find_first_matching(page, cfg.get("dismiss_button", []))
    if dismiss_btn and dismiss_btn.is_visible():
        try:
            dismiss_btn.click()
            page.wait_for_timeout(200)
        except Exception:
            pass
        discard_btn = _find_first_matching(page, cfg.get("discard_button", []))
        if discard_btn and discard_btn.is_visible():
            try:
                discard_btn.click()
                page.wait_for_timeout(200)
            except Exception:
                pass


def _uncheck_follow_company(page: Page, board: str) -> None:
    cfg = BOARDS.get(board, {})
    for sel in cfg.get("follow_company", []):
        try:
            locs = page.locator(sel)
            count = locs.count()
            for i in range(count):
                el = locs.nth(i)
                if el.is_visible() and el.is_checked():
                    el.uncheck()
        except Exception:
            pass


def _check_submission_success(page: Page, board: str, form_url: str) -> bool:
    """Post-click check; vetoes mirror apply_contracts.is_confirmed, then board indicators."""
    cfg = BOARDS.get(board, {})
    try:
        body_text = page.inner_text("body").lower()
    except Exception:
        body_text = ""

    blocker = detect_blocker(page, board)

    try:
        has_errors = page.locator(
            "[aria-invalid=true]:visible, .error:visible, .field-error:visible, "
            ".invalid-feedback:visible, .artdeco-inline-feedback--error:visible"
        ).count() > 0
    except Exception:
        has_errors = True

    try:
        btn = _find_first_matching(page, cfg.get("submit_button", []))
        submit_visible = btn is not None and btn.is_visible()
    except Exception:
        submit_visible = True

    if is_confirmed(
        form_url,
        page.url,
        body_text,
        blocker=blocker,
        has_errors=has_errors,
        submit_visible=submit_visible,
    ):
        return True

    if blocker or has_errors or submit_visible or BAD_URL.search(page.url or ""):
        return False

    for ind in cfg.get("success_indicator", []):
        if ind.startswith("h") or ind.startswith("."):
            try:
                loc = page.locator(ind)
                if loc.count() > 0 and loc.first.is_visible():
                    return True
            except Exception:
                pass
        else:
            if ind.lower() in body_text:
                return True
    return False


def read_board(
    board: str,
    job_url: str,
    *,
    resolve: Callable[[FormField], str | None],
    screenshot_to: Path,
    open_context: Callable[[], BrowserContext] | None = None,
) -> FormSnapshot:
    """Preview-only extraction of wizard form fields up to 10 steps without submitting."""
    if board not in BOARDS:
        return FormSnapshot(adapter=board, form_url=job_url, fields=[], blocker="unsupported")

    screenshot_to = Path(screenshot_to)
    screenshot_to.parent.mkdir(parents=True, mode=0o700, exist_ok=True)

    created_own_context = False
    p_instance = None
    if open_context is not None:
        try:
            context = open_context()
        except Exception as exc:
            return FormSnapshot(adapter=board, form_url=job_url, fields=[], blocker="profile_busy")
    else:
        p_instance = sync_playwright().start()
        prof = profile_dir(Path("data"), board)
        try:
            context = p_instance.chromium.launch_persistent_context(str(prof), headless=BOARD_HEADLESS)
            created_own_context = True
        except Exception:
            p_instance.stop()
            return FormSnapshot(adapter=board, form_url=job_url, fields=[], blocker="profile_busy")

    page = context.pages[0] if context.pages else context.new_page()
    target_page = page
    all_fields: list[FormField] = []
    application_opened = False
    application_discarded = False

    try:
        page.goto(job_url, timeout=30000, wait_until="domcontentloaded")

        init_blocker = detect_blocker(page, board)
        if init_blocker:
            page.screenshot(path=str(screenshot_to), full_page=True)
            return FormSnapshot(adapter=board, form_url=job_url, fields=[], blocker=init_blocker)

        apply_btn = _find_first_matching(page, BOARDS[board]["apply_button"])
        if apply_btn is None:
            return FormSnapshot(adapter=board, form_url=job_url, fields=[], blocker="unsupported")

        new_page_opened = None

        def _on_page(p):
            nonlocal new_page_opened
            new_page_opened = p

        context.once("page", _on_page)
        application_opened = True
        apply_btn.click()
        page.wait_for_timeout(300)

        if new_page_opened is not None:
            target_page = new_page_opened
            target_page.wait_for_load_state("domcontentloaded")
        else:
            target_page = page
            target_page.wait_for_load_state("domcontentloaded")

        step = 1
        while step <= 10:
            mid_blocker = detect_blocker(target_page, board)
            if mid_blocker:
                target_page.screenshot(path=str(screenshot_to), full_page=True)
                return FormSnapshot(adapter=board, form_url=job_url, fields=all_fields, blocker=mid_blocker)

            if _has_unsupported_required_widget(target_page, board):
                target_page.screenshot(path=str(screenshot_to), full_page=True)
                return FormSnapshot(adapter=board, form_url=job_url, fields=all_fields, blocker="unsupported_field")

            step_fields = _extract_step_fields(target_page, board, step)
            all_fields.extend(step_fields)

            # Check if any required field is missing an answer
            for f in step_fields:
                val = resolve(f)
                if f.required and (val is None or (isinstance(val, str) and not val.strip() and f.kind != "checkbox")):
                    target_page.screenshot(path=str(screenshot_to), full_page=True)
                    return FormSnapshot(adapter=board, form_url=job_url, fields=all_fields, blocker="missing_answer")
                if val is not None:
                    dummy_files = {}
                    if f.kind == "file":
                        dummy_file = Path(tempfile.gettempdir()) / "dummy_cv.pdf"
                        if not dummy_file.exists():
                            dummy_file.write_bytes(b"%PDF-1.4 dummy")
                        dummy_files[f.key] = dummy_file
                        val = str(dummy_file)
                    try:
                        _fill_field(target_page, board, f, val, files=dummy_files)
                    except Exception:
                        pass

            submit_btn = _find_first_matching(target_page, BOARDS[board]["submit_button"])
            is_review = submit_btn is not None and submit_btn.is_visible()
            if is_review:
                target_page.screenshot(path=str(screenshot_to), full_page=True)
                return FormSnapshot(adapter=board, form_url=job_url, fields=all_fields, blocker=None)

            next_btn = _find_first_matching(target_page, BOARDS[board]["next_button"])
            if next_btn is None or not next_btn.is_visible():
                break

            next_btn.click()
            target_page.wait_for_timeout(300)
            step += 1

        target_page.screenshot(path=str(screenshot_to), full_page=True)
        return FormSnapshot(adapter=board, form_url=job_url, fields=all_fields, blocker=None)

    finally:
        if application_opened and not application_discarded:
            try:
                _discard_application(target_page, board, is_new_page=(target_page is not page))
                application_discarded = True
            except Exception:
                pass
        if created_own_context:
            try:
                if target_page is not page and not target_page.is_closed():
                    target_page.close()
            except Exception:
                pass
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                pass
            context.close()
            if p_instance:
                p_instance.stop()


def submit_board(
    board: str,
    job_url: str,
    *,
    fields: list[dict],
    files: dict[str, Path | str],
    receipt_to: Path,
    before_submit: Callable[[], bool],
    open_context: Callable[[], BrowserContext] | None = None,
) -> SubmitOutcome:
    """Submit application through wizard flow with strict shape verification and receipt capture."""
    receipt_to = Path(receipt_to)
    receipt_dir = receipt_to.parent
    if receipt_dir.is_symlink():
        return SubmitOutcome("blocked", "receipt_dir_unsafe", None)
    try:
        receipt_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        receipt_dir.chmod(0o700)
    except OSError:
        return SubmitOutcome("blocked", "receipt_dir_unsafe", None)

    created_own_context = False
    p_instance = None
    if open_context is not None:
        try:
            context = open_context()
        except Exception:
            return SubmitOutcome("blocked", "profile_busy", receipt_to)
    else:
        p_instance = sync_playwright().start()
        prof = profile_dir(Path("data"), board)
        try:
            context = p_instance.chromium.launch_persistent_context(str(prof), headless=BOARD_HEADLESS)
            created_own_context = True
        except Exception:
            p_instance.stop()
            return SubmitOutcome("blocked", "profile_busy", receipt_to)

    page = context.pages[0] if context.pages else context.new_page()
    target_page = page

    try:
        page.goto(job_url, timeout=30000, wait_until="domcontentloaded")

        init_blocker = detect_blocker(page, board)
        if init_blocker:
            page.screenshot(path=str(receipt_to), full_page=True)
            return SubmitOutcome("blocked", init_blocker, receipt_to)

        apply_btn = _find_first_matching(page, BOARDS[board]["apply_button"])
        if apply_btn is None:
            return SubmitOutcome("blocked", "unsupported", receipt_to)

        new_page_opened = None

        def _on_page(p):
            nonlocal new_page_opened
            new_page_opened = p

        context.once("page", _on_page)
        apply_btn.click()
        page.wait_for_timeout(300)

        if new_page_opened is not None:
            target_page = new_page_opened
            target_page.wait_for_load_state("domcontentloaded")
        else:
            target_page = page
            target_page.wait_for_load_state("domcontentloaded")

        step = 1
        while step <= 10:
            mid_blocker = detect_blocker(target_page, board)
            if mid_blocker:
                target_page.screenshot(path=str(receipt_to), full_page=True)
                return SubmitOutcome("blocked", mid_blocker, receipt_to)

            live_step_fields = _extract_step_fields(target_page, board, step)
            approved_step_fields = [f for f in fields if f.get("key", "").startswith(f"s{step}:")]

            live_shape = sorted((f.key, f.kind, f.required, tuple(f.options)) for f in live_step_fields)
            approved_shape = sorted((f.get("key"), f.get("kind"), f.get("required"), tuple(f.get("options") or [])) for f in approved_step_fields)

            if live_shape != approved_shape:
                target_page.screenshot(path=str(receipt_to), full_page=True)
                _discard_application(target_page, board, is_new_page=(target_page is not page))
                return SubmitOutcome("form_changed", "form_changed", receipt_to)

            approved_by_key = {f.get("key"): f for f in approved_step_fields}
            for lf in live_step_fields:
                appr = approved_by_key.get(lf.key)
                val = appr.get("value") if appr else None
                try:
                    err = _fill_field(target_page, board, lf, val, files=files)
                except Exception as exc:
                    err = f"error filling {lf.key}: {str(exc)[:100]}"
                if err:
                    target_page.screenshot(path=str(receipt_to), full_page=True)
                    _discard_application(target_page, board, is_new_page=(target_page is not page))
                    return SubmitOutcome("fill_failed", str(err)[:200], receipt_to)

            submit_btn = _find_first_matching(target_page, BOARDS[board]["submit_button"])
            is_review = submit_btn is not None and submit_btn.is_visible()
            if is_review:
                _uncheck_follow_company(target_page, board)

                if not before_submit():
                    target_page.screenshot(path=str(receipt_to), full_page=True)
                    _discard_application(target_page, board, is_new_page=(target_page is not page))
                    return SubmitOutcome("not_claimed", None, receipt_to)

                # Never retry the click
                submit_btn.click()
                target_page.wait_for_timeout(1000)

                confirmed = _check_submission_success(target_page, board, job_url)
                target_page.screenshot(path=str(receipt_to), full_page=True)

                if confirmed:
                    return SubmitOutcome("submitted", None, receipt_to)
                return SubmitOutcome("unconfirmed", None, receipt_to)

            next_btn = _find_first_matching(target_page, BOARDS[board]["next_button"])
            if next_btn is None or not next_btn.is_visible():
                break

            next_btn.click()
            target_page.wait_for_timeout(300)
            step += 1

        target_page.screenshot(path=str(receipt_to), full_page=True)
        return SubmitOutcome("unconfirmed", None, receipt_to)

    finally:
        if created_own_context:
            try:
                if target_page is not page and not target_page.is_closed():
                    target_page.close()
            except Exception:
                pass
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                pass
            context.close()
            if p_instance:
                p_instance.stop()

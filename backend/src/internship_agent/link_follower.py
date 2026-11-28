"""Link follower: resolve external company ATS links from job boards (LinkedIn, Indeed)."""
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx

from .browser_forms import ADAPTERS

BOARD_HOSTS = ("linkedin.com", "www.linkedin.com", "indeed.com", "www.indeed.com", "ae.indeed.com")


def _get_ats_hosts() -> set[str]:
    hosts = set()
    for adapter in ADAPTERS.values():
        for h in adapter.hosts:
            hosts.add(h.lower())
    return hosts


def _is_ats_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            return False
        host = (parsed.hostname or "").lower()
        return host in _get_ats_hosts()
    except Exception:
        return False


def is_board_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            return False
        host = (parsed.hostname or "").lower()
        return host in BOARD_HOSTS
    except Exception:
        return False


def unwrap_redirect(url: str, base_url: str) -> str:
    current = urljoin(base_url, url)
    for _ in range(5):
        try:
            parsed = urlparse(current)
            qs = parse_qs(parsed.query)
            target = None
            for key in ("url", "dest", "u"):
                if key in qs and qs[key]:
                    target = qs[key][0]
                    break
            if target:
                unquoted = unquote(target)
                current = urljoin(base_url, unquoted)
            else:
                break
        except Exception:
            break
    return current


class _LinkCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items: list[tuple[str, str]] = []
        self._in_script = False
        self._script_chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        if tag in ("a", "link"):
            href = attr_dict.get("href")
            if href:
                self.items.append(("link", href))
        elif tag == "script":
            self._in_script = True
            self._script_chunks = []

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self._in_script = False
            self.items.append(("script", "".join(self._script_chunks)))
            self._script_chunks = []

    def handle_data(self, data):
        if self._in_script:
            self._script_chunks.append(data)

    def handle_comment(self, data):
        if self._in_script:
            self._script_chunks.append(data)


def ats_url_in(html: str, base_url: str) -> str | None:
    if not html:
        return None

    collector = _LinkCollector()
    try:
        collector.feed(html)
    except Exception:
        pass

    for kind, val in collector.items:
        if kind == "link":
            val = val.strip()
            if not val:
                continue
            unwrapped = unwrap_redirect(val, base_url)
            if _is_ats_url(unwrapped):
                return unwrapped
            joined = urljoin(base_url, val)
            if _is_ats_url(joined):
                return joined
        elif kind == "script":
            clean_text = val.replace(r"\/", "/")
            candidates = re.findall(r'(?:https?://|/(?:redir|rc)[^\s"\'<>\\]*)[^\s"\'<>\\]*', clean_text)
            for cand in candidates:
                cand = cand.rstrip(",;)]}\"'")
                if not cand:
                    continue
                unwrapped = unwrap_redirect(cand, base_url)
                if _is_ats_url(unwrapped):
                    return unwrapped
                joined = urljoin(base_url, cand)
                if _is_ats_url(joined):
                    return joined

    return None


def _has_login_or_captcha(html: str) -> bool:
    if not html:
        return False
    lower = html.lower()
    if any(k in lower for k in ("recaptcha", "hcaptcha", "turnstile", "cf-turnstile", "challenge-running", "cf-chl-bypass")):
        return True
    if re.search(r'\bcaptcha\b', lower):
        return True
    if re.search(r'<input[^>]+type=["\']password["\']', lower):
        return True
    if any(w in lower for w in ("authwall", "login wall", "sign in to continue", "log in to continue", "sign in to view", "log in to view")):
        return True
    if re.search(r'<title>[^<]*(?:sign in|log in|login)[^<]*</title>', lower):
        return True
    return False


MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5


def _default_fetch(target_url: str, *, transport=None) -> tuple[str, int, str]:
    headers = {
        "User-Agent": "InternshipAgent/1.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    current_url = target_url
    redirects_followed = 0
    with httpx.Client(follow_redirects=False, timeout=15.0, transport=transport, cookies=None) as client:
        while True:
            with client.stream("GET", current_url, headers=headers) as resp:
                if 300 <= resp.status_code < 400:
                    location = resp.headers.get("location")
                    if not location:
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in resp.iter_bytes():
                            if total >= MAX_BYTES:
                                break
                            remaining = MAX_BYTES - total
                            if len(chunk) > remaining:
                                chunks.append(chunk[:remaining])
                                total = MAX_BYTES
                                break
                            chunks.append(chunk)
                            total += len(chunk)
                        text = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
                        return current_url, resp.status_code, text
                    next_url = urljoin(current_url, location)
                    if redirects_followed >= MAX_REDIRECTS:
                        return current_url, 0, ""
                    if not (is_board_url(next_url) or _is_ats_url(next_url)):
                        return current_url, 0, ""
                    redirects_followed += 1
                    current_url = next_url
                    continue

                chunks = []
                total = 0
                for chunk in resp.iter_bytes():
                    if total >= MAX_BYTES:
                        break
                    remaining = MAX_BYTES - total
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        total = MAX_BYTES
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                text = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
                return current_url, resp.status_code, text


def _find_next_board_url(html: str, base_url: str, visited: set[str]) -> str | None:
    collector = _LinkCollector()
    try:
        collector.feed(html)
    except Exception:
        pass
    for kind, val in collector.items:
        if kind == "link":
            val = val.strip()
            if not val:
                continue
            unwrapped = unwrap_redirect(val, base_url)
            if is_board_url(unwrapped) and unwrapped not in visited:
                return unwrapped
            joined = urljoin(base_url, val)
            if is_board_url(joined) and joined not in visited:
                return joined
    return None


def resolve_apply_url(url: str, *, fetch=None, max_hops: int = 3) -> str | None:
    if not is_board_url(url):
        return None

    if fetch is None:
        fetch = _default_fetch

    current_url = url
    visited: set[str] = set()

    for _ in range(max_hops):
        if not is_board_url(current_url) or current_url in visited:
            break
        visited.add(current_url)

        try:
            final_url, status, html = fetch(current_url)
        except Exception:
            return None

        if status != 200:
            return None

        if _has_login_or_captcha(html):
            return None

        if _is_ats_url(final_url):
            return final_url

        ats_url = ats_url_in(html, final_url)
        if ats_url:
            return ats_url

        next_url = _find_next_board_url(html, final_url, visited)
        if not next_url:
            break
        current_url = next_url

    return None

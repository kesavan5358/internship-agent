"""Bounded, public ATS discovery. No matching or AI calls are made here.

``scan`` returns JSON-compatible counts, error records and newly created job IDs.
``iter_source`` records malformed items on ``fetcher.errors`` and keeps going.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
import tomllib
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .dedup import add_job
from . import matching
from .models import Job, Match


class DiscoveryError(ValueError):
    """Actionable discovery failure safe to include in a scan report."""


class DiscoveryBusy(DiscoveryError):
    pass


@contextmanager
def discovery_lock(settings_path):
    """One advisory lock shared by HTTP and scheduled discovery processes."""
    path = Path(settings_path).with_name(".discovery.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DiscoveryBusy("A discovery scan is already running") from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def discovery_running(settings_path):
    """Read lock ownership without creating a lock or changing progress."""
    try:
        with Path(settings_path).with_name(".discovery.lock").open("r") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(handle, fcntl.LOCK_UN)
    except FileNotFoundError:
        pass
    return False


def evaluate_ids(session, ids, settings):
    result = dict(evaluated=0, eligible=0, review=0, excluded=0, errors=[])
    for job_id in dict.fromkeys(ids):
        try:
            job = session.get(Job, job_id)
            if job is None:
                continue
            match = matching.evaluate_job(session, job, settings=settings)
            result["evaluated"] += 1
            result[match.eligibility] += 1
        except Exception as exc:
            session.rollback()
            if len(result["errors"]) < 100:
                result["errors"].append(dict(job_id=job_id, error=f"Evaluation failed ({type(exc).__name__}); retry re-score"))
    return result


HOSTS = {
    "greenhouse": "boards-api.greenhouse.io",
    "lever": "api.lever.co",
    "ashby": "api.ashbyhq.com",
    "smartrecruiters": "api.smartrecruiters.com",
}
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
MAX_PAGES = 100


@dataclass(frozen=True)
class Source:
    name: str
    provider: str
    token: str
    enabled: bool = True

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise DiscoveryError("Source name must be nonempty")
        if self.provider not in HOSTS:
            raise DiscoveryError(f"Unsupported provider: {self.provider}")
        if not isinstance(self.token, str) or not TOKEN.fullmatch(self.token):
            raise DiscoveryError("Invalid board token; use letters, digits, dots, underscores or hyphens")
        if not isinstance(self.enabled, bool):
            raise DiscoveryError("Source enabled must be a boolean")


def load_sources(path):
    with Path(path).open("rb") as handle:
        config = tomllib.load(handle)
    rows = config.get("sources", [])
    if not isinstance(rows, list):
        raise DiscoveryError("Expected TOML [[sources]] entries")
    return [Source(**{key: row[key] for key in ("name", "provider", "token", "enabled") if key in row})
            for row in rows]


class Fetcher:
    """Synchronous HTTP client; inject client/clock/sleep for offline tests.

    Robots failures deny access; only a 404 means no robots restrictions.
    A Retry-After beyond the wait budget aborts instead of retrying early.
    """

    def __init__(self, client=None, *, interval=2.0, timeout=20.0,
                 max_bytes=32 * 1024 * 1024, max_retries=2, max_retry_after=60.0,
                 sleep=time.sleep, clock=time.monotonic):
        self.client = client if client is not None else httpx.Client()
        self._owns_client = client is None
        self.interval = max(2.0, interval)
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_retries = max(0, min(max_retries, 5))
        self.max_retry_after = max_retry_after
        self.sleep, self.clock = sleep, clock
        self._last = {}
        self._robots = {}
        self.errors = []

    def close(self):
        if self._owns_client:
            self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _validate(self, url):
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.hostname not in HOSTS.values()
                or parts.username or parts.password or parts.port not in (None, 443)
                or parts.fragment):
            raise DiscoveryError("Only HTTPS URLs on fixed public ATS API domains are allowed")
        return parts.hostname

    def _request(self, url):
        host = self._validate(url)
        stage = "robots" if urlsplit(url).path == "/robots.txt" else "board"
        for attempt in range(self.max_retries + 1):
            if host in self._last:
                self.sleep(max(0, self.interval - (self.clock() - self._last[host])))
            self._last[host] = self.clock()
            try:
                with self.client.stream("GET", url, follow_redirects=False,
                                        timeout=self.timeout,
                                        headers={"User-Agent": "InternshipAgent/1.0", "Accept": "application/json, text/plain"}) as response:
                    status = response.status_code
                    if status == 429:
                        value = response.headers.get("Retry-After", "2")
                        try:
                            delay = float(value)
                        except ValueError:
                            try:
                                delay = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
                            except (ValueError, TypeError, OverflowError):
                                raise DiscoveryError(f"Invalid Retry-After from {host}") from None
                        if not 0 <= delay <= self.max_retry_after:
                            raise DiscoveryError(f"{host} [{stage}]: Retry-After exceeds retry budget; try later")
                        if attempt == self.max_retries:
                            raise DiscoveryError(f"{host} [{stage}]: HTTP 429 retry limit reached; try later")
                        self.sleep(delay)
                        continue
                    if status == 404:
                        return status, ""
                    if status != 200:
                        raise DiscoveryError(f"{host} [{stage}]: HTTP {status}; check board token, access or provider availability")
                    length = response.headers.get("Content-Length")
                    if length and int(length) > self.max_bytes:
                        raise DiscoveryError(f"{host} [{stage}]: response exceeds body limit")
                    data = bytearray()
                    for chunk in response.iter_bytes(chunk_size=65536):
                        data.extend(chunk)
                        if len(data) > self.max_bytes:
                            raise DiscoveryError(f"{host} [{stage}]: response exceeds body limit")
                    return status, data.decode("utf-8", errors="replace")
            except (httpx.HTTPError, ValueError) as exc:
                if isinstance(exc, DiscoveryError):
                    raise
                raise DiscoveryError(f"{host} [{stage}]: request failed ({type(exc).__name__}); check provider availability") from exc
        raise DiscoveryError("Retry limit reached")

    def get_text(self, url):
        host = self._validate(url)
        stage = "robots"
        if host not in self._robots:
            self._robots[host] = None  # Fail closed, including subsequent requests.
            status, text = self._request(f"https://{host}/robots.txt")
            if status == 404:
                self._robots[host] = True
            else:
                if not text.strip() or re.search(r"<\s*(?:!doctype|html|script)", text, re.I):
                    raise DiscoveryError(f"{host} [{stage}]: invalid robots.txt; access denied")
                parser = RobotFileParser()
                parser.parse(text.splitlines())
                self._robots[host] = parser
        policy = self._robots[host]
        if policy is None or (policy is not True and not policy.can_fetch("InternshipAgent", url)):
            raise DiscoveryError(f"{host} [{stage}]: robots policy denies access")
        if policy is not True:
            delay = policy.crawl_delay("InternshipAgent")
            if delay:
                self.interval = max(self.interval, delay)
        status, text = self._request(url)
        if status == 404:
            raise DiscoveryError(f"{host} [board]: HTTP 404; check board token or posting ID")
        return text

    def get_json(self, url):
        text = self.get_text(url)
        try:
            result = json.loads(text)
        except ValueError:
            raise DiscoveryError("Expected JSON; provider returned HTML/challenge or malformed data; check access") from None
        if isinstance(result, dict) and any(key in result for key in ("error", "errors", "challenge")):
            raise DiscoveryError("Provider returned an API error/challenge; check board token and access")
        return result


BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "section", "h1", "h2", "h3", "h4", "tr"}


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if not self.hidden:
            self.parts.append("\n" if tag in BLOCK_TAGS else " ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        if not self.hidden:
            self.parts.append("\n" if tag in BLOCK_TAGS else " ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain(value):
    if not isinstance(value, str):
        raise DiscoveryError("Expected text field")
    parser = _PlainText()
    parser.feed(unescape(value))
    return "\n".join(line for raw in unescape("".join(parser.parts)).splitlines()
                     if (line := " ".join(raw.split())))


def _required(item, key):
    value = item.get(key)
    if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).strip():
        raise DiscoveryError(f"Missing or invalid {key}")
    return str(value)


def _normalize(source, item, fetcher, base):
    if not isinstance(item, dict):
        raise DiscoveryError("Posting must be an object")
    provider = source.provider
    if provider == "ashby" and not item.get("id"):
        # The public Ashby schema does not promise an id field.
        posting_url = item.get("jobUrl") or item.get("applyUrl")
        if not isinstance(posting_url, str):
            raise DiscoveryError("Ashby posting needs id, jobUrl or applyUrl")
        segments = urlsplit(posting_url).path.rstrip("/").split("/")
        if segments[-1] == "application":
            segments.pop()
        ident = segments[-1]
        if not re.fullmatch(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", ident):
            raise DiscoveryError("Ashby URL has no posting UUID")
    else:
        ident = _required(item, "id")
    if provider == "smartrecruiters":
        if not TOKEN.fullmatch(ident):
            raise DiscoveryError("Invalid posting ID")
        item = fetcher.get_json(f"{base}/{ident}")
        if not isinstance(item, dict):
            raise DiscoveryError("Posting detail must be an object")
        title = _required(item, "name")
        location = item.get("location", {})
        location_text = ", ".join(str(location[k]) for k in ("city", "region", "country") if location.get(k))
        sections = item.get("jobAd", {}).get("sections", {})
        description = "\n".join(plain(section.get("text", "")) for section in sections.values())
        if not description.strip():
            raise DiscoveryError("Posting detail has no job description")
        apply_url = _required(item, "applyUrl")
        company = item.get("company", {}).get("name") or source.name
        remote = location.get("remote", False) is True
    elif provider == "greenhouse":
        title = _required(item, "title")
        location_text = item.get("location", {}).get("name", "")
        description = plain(item.get("content", ""))
        apply_url = _required(item, "absolute_url")
        company, remote = source.name, False
    elif provider == "lever":
        title = _required(item, "text")
        location_text = item.get("categories", {}).get("location", "")
        description = plain(item.get("descriptionPlain") or item.get("description", ""))
        for section in item.get("lists", []):
            description += "\n" + plain(section.get("text", "")) + "\n" + plain(section.get("content", ""))
        description += "\n" + plain(item.get("additionalPlain") or item.get("additional", ""))
        apply_url = item.get("applyUrl") or _required(item, "hostedUrl")
        company = source.name
        remote = item.get("workplaceType") == "remote"
    else:
        title = _required(item, "title")
        location_text = item.get("location", "")
        description = plain(item.get("descriptionHtml") or item.get("descriptionPlain", ""))
        apply_url = _required(item, "applyUrl")
        company = source.name
        remote = item.get("isRemote") is True or item.get("workplaceType") == "Remote"
    locations = [location_text]
    for key in ("secondaryLocations", "allLocations"):
        extra = item.get(key, [])
        if not isinstance(extra, list):
            raise DiscoveryError(f"Invalid {key}; expected list")
        for place in extra:
            if isinstance(place, dict):
                place = place.get("location") or place.get("name") or ", ".join(
                    str(place[k]) for k in ("city", "region", "country") if place.get(k))
            if not isinstance(place, str):
                raise DiscoveryError(f"Invalid {key} entry")
            if place and place not in locations:
                locations.append(place)
    location_text = "; ".join(locations)
    if provider == "ashby" and item.get("compensation"):
        description += "\nCompensation: " + plain(json.dumps(item["compensation"], ensure_ascii=False))
    deadline = None
    for key in ("deadline", "applicationDeadline", "validThrough", "closingDate", "expirationDate"):
        if item.get(key):
            try:
                deadline = datetime.fromisoformat(str(item[key]).replace("Z", "+00:00"))
                if deadline.tzinfo:
                    deadline = deadline.astimezone(timezone.utc).replace(tzinfo=None)
            except ValueError:
                raise DiscoveryError(f"Invalid {key}; expected ISO date/time") from None
            break
    parts = urlsplit(apply_url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise DiscoveryError("Invalid application URL")
    location_text = plain(location_text)
    return dict(company=plain(company), title=plain(title), location=location_text,
                apply_url=apply_url, source=provider, source_id=ident,
                description=description.strip(), remote=remote or bool(re.search(r"\bremote\b", location_text, re.I)),
                deadline=deadline, eligibility="", skills_json="[]")


def iter_source(source, fetcher):
    """Yield normalized postings; per-item errors go to fetcher.errors.

    Injectable fetchers need only get_json/get_text; an errors list is attached
    when needed. Page/transport failures raise DiscoveryError to the caller.
    """
    if not source.enabled:
        return
    provider, token = source.provider, source.token
    host = HOSTS[provider]
    bases = {"greenhouse": f"https://{host}/v1/boards/{token}/jobs",
             "lever": f"https://{host}/v0/postings/{token}",
             "ashby": f"https://{host}/posting-api/job-board/{token}",
             "smartrecruiters": f"https://{host}/v1/companies/{token}/postings"}
    base = bases[provider]
    seen_pages = set()
    for page in range(MAX_PAGES):
        query = {"greenhouse": "content=true", "lever": f"mode=json&limit=100&skip={page * 100}",
                 "ashby": "includeCompensation=true", "smartrecruiters": f"limit=100&offset={page * 100}"}[provider]
        data = fetcher.get_json(f"{base}?{query}")
        key = "content" if provider == "smartrecruiters" else "jobs"
        rows = data if provider == "lever" else data.get(key) if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise DiscoveryError(f"{provider}: expected posting list; check token, API error or access challenge")
        signature = json.dumps(rows, sort_keys=True)
        if rows and signature in seen_pages:
            raise DiscoveryError(f"{provider}: repeated page; pagination stopped")
        seen_pages.add(signature)
        for index, item in enumerate(rows):
            try:
                if isinstance(item, dict):
                    if provider == "ashby" and item.get("isListed") is False:
                        continue
                    if provider == "smartrecruiters":
                        title = _required(item, "name")
                        if matching.role_domain(title) == "other" or re.search(matching.SENIOR, title, re.I):
                            continue
                yield _normalize(source, item, fetcher, base)
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                if not hasattr(fetcher, "errors"):
                    fetcher.errors = []
                fetcher.errors.append(dict(source=source.name, provider=provider,
                                           item=index + page * 100, error=str(exc)))
        if provider in ("greenhouse", "ashby") or len(rows) < 100:
            return
        if provider == "smartrecruiters" and isinstance(data.get("totalFound"), int) and (page + 1) * 100 >= data["totalFound"]:
            return
    raise DiscoveryError(f"{provider}: pagination limit ({MAX_PAGES}) reached; results incomplete")


def scan(session, sources, fetcher):
    """Persist discoveries using existing dedup; return counts and created IDs."""
    report = dict(created=0, duplicates=0, errors=[], job_ids=[], unscored_ids=[])
    for source in sources:
        if not source.enabled:
            continue
        start = len(getattr(fetcher, "errors", []))
        try:
            for fields in iter_source(source, fetcher):
                try:
                    job, created = add_job(session, **fields)
                    report["created" if created else "duplicates"] += 1
                    if created:
                        report["job_ids"].append(job.id)
                    elif session.get(Match, job.id) is None and job.id not in report["unscored_ids"]:
                        report["unscored_ids"].append(job.id)
                except Exception as exc:
                    session.rollback()
                    report["errors"].append(dict(source=source.name, error=f"Could not save posting: {exc}"))
        except Exception as exc:
            report["errors"].append(dict(source=source.name, error=str(exc)))
        report["errors"].extend(getattr(fetcher, "errors", [])[start:])
    return report

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlmodel import Session, or_, select

from .models import Job


def norm_title(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", text.lower().replace("&", " and "))
    return " ".join(text.split())


def norm_company(text: str) -> str:
    text = norm_title(text)
    suffix = r"(?:^| )(?:(?:fz )?(?:llc|l l c)|fze|fzco|pjsc|psc|ltd|limited|inc)$"
    while (stripped := re.sub(suffix, "", text)) != text:
        text = stripped
    return text


def norm_location(text: str) -> str:
    return re.sub(r"\bunited arab emirates\b", "uae", norm_title(text))


def fingerprint(company: str, title: str, location: str) -> str:
    normalized = "|".join((norm_company(company), norm_title(title), norm_location(location)))
    return hashlib.sha256(normalized.encode()).hexdigest()


def normalize_url(url: str) -> str:
    parts = urlsplit(url)
    tracking = {
        "gclid", "fbclid", "gh_src", "trk", "trkinfo", "refid", "trackingid",
        "lever-source", "lever-origin",
    }
    query = [
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in tracking
    ]
    query.sort(key=lambda item: item[0])
    userinfo, separator, host = parts.netloc.rpartition("@")
    netloc = userinfo + separator + host.lower()
    path = parts.path.rstrip("/") if parts.path != "/" else "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(query), ""))


def add_job(
    session: Session, *, company: str, title: str, location: str,
    apply_url: str, source: str, description: str = "", **extra,
) -> tuple[Job, bool]:
    job_fingerprint = fingerprint(company, title, location)
    apply_url = normalize_url(apply_url)
    existing = session.exec(select(Job).where(or_(
        Job.fingerprint == job_fingerprint, Job.apply_url == apply_url,
    ))).first()
    if existing is not None:
        return existing, False
    job = Job(
        company=company, title=title, location=location, apply_url=apply_url,
        source=source, description=description, fingerprint=job_fingerprint, **extra,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job, True

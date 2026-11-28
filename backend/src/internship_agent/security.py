import logging
import re

from sqlmodel import Session

from .models import AuditLog


KNOWN_PII: set[str] = set()


EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PASSPORT = re.compile(
    r"(\bpassport\b\s*(?:(?:no\.?|number)\s*)?[#:]?\s*)"
    r"(?=[A-Z0-9]*\d)[A-Z0-9]{6,12}\b",
    re.IGNORECASE,
)
NUMBERS = re.compile(
    r"https?://\S+"
    r"|(?P<emirates_id>(?<!\w)784(?:([- ])\d{4}\2\d{7}\2\d|\d{12})(?!\w))"
    r"|(?P<phone>(?<![\w/.-])(?:"
    r"(?:\(\+\d{1,3}\)[ -]*|\+|00)[1-9](?:[ -]?\d){6,14}"
    r"|05\d(?:[ -]?\d){7}"
    r"|0[2-4679](?:[ -]?\d){7}"
    r")(?!\w|[ -]*\d|[./]\d))",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    for value in sorted(KNOWN_PII, key=len, reverse=True):
        if value:
            text = re.sub(re.escape(value), "[PII]", text, flags=re.IGNORECASE)

    def replace_number(match: re.Match) -> str:
        if match.group("emirates_id"):
            return "[EMIRATES_ID]"
        if match.group("phone"):
            return "[PHONE]"
        return match.group()  # Keep numeric job IDs inside URLs.

    text = EMAIL.sub("[EMAIL]", text)
    text = PASSPORT.sub(r"\1[PASSPORT]", text)
    return NUMBERS.sub(replace_number, text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        return True


def audit(session: Session, actor: str, action: str, target: str, detail: str = "") -> AuditLog:
    row = AuditLog(actor=actor, action=action, target=target, detail_redacted=redact(detail))
    session.add(row)
    session.flush()
    return row

import logging
import re

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from internship_agent.security import RedactingFilter, audit, redact


@pytest.mark.parametrize(
    "raw,token",
    [
        ("mail me at aisha.rahman.test@example.com now", "[EMAIL]"),
        ("first.last+jobs@university.edu.ae", "[EMAIL]"),
        ("+971 50 123 4567", "[PHONE]"),
        ("+971501234567", "[PHONE]"),
        ("050 123 4567", "[PHONE]"),
        ("0501234567", "[PHONE]"),
        ("00971-50-123-4567", "[PHONE]"),
        ("(+971) 4 123 4567", "[PHONE]"),
        ("+44 20 7946 0958", "[PHONE]"),
        ("784-1990-1234567-1", "[EMIRATES_ID]"),
        ("784199012345671", "[EMIRATES_ID]"),
        ("784 1990 1234567 1", "[EMIRATES_ID]"),
    ],
)
def test_redacts_pii(raw, token):
    out = redact(raw)
    assert token in out
    assert not re.search(r"[\d@]", out), out


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Passport No: N1234567", "Passport No: [PASSPORT]"),
        ("passport number A12345678", "passport number [PASSPORT]"),
    ],
)
def test_redacts_passport_after_keyword(raw, expected):
    assert redact(raw) == expected


@pytest.mark.parametrize(
    "safe",
    [
        "Graduating 2027",
        "Applied 2026-11-08 at 14:05",
        "TCP/3000 open",
        "CVE-2021-44228",
        "lab host 192.168.56.101",
        "Python 3.13.17",
        "score 4.0/5",
        "https://boards.greenhouse.io/helpag/jobs/4567891",
        "job 7841990123 posted",
    ],
)
def test_does_not_redact_ordinary_numbers(safe):
    assert redact(safe) == safe


def test_logging_filter_redacts_message_and_args(caplog):
    log = logging.getLogger("test.redact")
    log.addFilter(RedactingFilter())
    with caplog.at_level(logging.INFO, logger="test.redact"):
        log.info("contact %s / %s", "aisha.rahman.test@example.com", "+971 50 123 4567")
    msg = caplog.records[0].getMessage()
    assert "[EMAIL]" in msg and "[PHONE]" in msg
    assert "@" not in msg and "4567" not in msg


def test_audit_writes_redacted_row(session):
    row = audit(session, actor="user", action="upload_cv", target="cv.pdf", detail="from aisha.rahman.test@example.com")
    session.commit()
    assert row.id is not None and row.at is not None
    assert "[EMAIL]" in row.detail_redacted and "@" not in row.detail_redacted


@pytest.mark.parametrize("stmt", ["UPDATE audit_log SET action = 'tampered'", "DELETE FROM audit_log"])
def test_audit_log_is_append_only(engine, session, stmt):
    audit(session, actor="system", action="a", target="t", detail="d")
    session.commit()
    with engine.connect() as c:
        with pytest.raises(DBAPIError):
            c.execute(text(stmt))
            c.commit()
    with engine.connect() as c:
        assert c.execute(text("SELECT action FROM audit_log")).scalars().all() == ["a"]

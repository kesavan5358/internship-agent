"""Low-level submit contract shared by the generic form runner and board wizards.

This module deliberately imports nothing from :mod:`apply_runner` or
:mod:`board_apply` so either side can depend on it without a cycle.
"""
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass
class SubmitOutcome:
    status: str  # submitted, blocked, form_changed, unconfirmed, not_claimed, fill_failed
    blocker: str | None
    receipt_path: Path | None


BAD_URL = re.compile(r"\b(login|log-in|signin|sign-in|sign_in|sso|oauth|error)\b", re.IGNORECASE)
CONFIRM_URL = re.compile(
    r"/(confirmation|confirmed|thank-?you|thanks|success|submitted|application-received)(?:[/?#.]|$)"
    r"|[?&](submitted|success|applied)=(true|1)\b",
    re.IGNORECASE,
)
CONFIRM_PHRASES = (
    "thank you for applying",
    "thanks for applying",
    "application submitted",
    "application received",
    "application has been received",
    "application has been submitted",
    "we have received your application",
    "we’ve received your application",
    "we've received your application",
    "your application has been submitted",
    "your application has been received",
)


def is_confirmed(form_url, final_url, body_text, *, blocker, has_errors, submit_visible) -> bool:
    """True only when the post-click page is a real confirmation, not the same form.

    Conservative on purpose: any visible blocker, validation error or still-present
    submit control vetoes confirmation, as does a login/error redirect. Bare words
    like "success" or "thank you" are not enough; a specific application phrase or a
    confirmation URL is required.
    """
    if blocker or has_errors or submit_visible:
        return False
    final_url = final_url or ""
    if BAD_URL.search(final_url):
        return False
    if final_url != form_url and CONFIRM_URL.search(final_url):
        return True
    text = (body_text or "").lower()
    return any(phrase in text for phrase in CONFIRM_PHRASES)

"""Freshness and closure checks for live job listings."""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from cios_search.plugins.sdk.dates import normalize_posted_at

DEFAULT_MAX_POST_AGE_DAYS = 30
_CLOSED_MARKERS = (
    "job is no longer available",
    "job no longer available",
    "position is no longer available",
    "position has been filled",
    "this position has been filled",
    "applications are closed",
    "application period has ended",
    "job posting has expired",
)
_VALID_THROUGH = re.compile(r'"validThrough"\s*:\s*"([^"\\]+)"', re.IGNORECASE)


def assess_freshness(
    job: dict[str, Any],
    *,
    now: datetime | None = None,
    max_age_days: int = DEFAULT_MAX_POST_AGE_DAYS,
) -> tuple[bool, str, str, str]:
    """Assess source-provided posting time before a job enters scoring.

    A currently returned result is *source verified* only when its source date
    is known and within the configured age window. Unknown dates are never
    silently treated as newly posted.
    """
    checked_at = (now or datetime.now(UTC)).astimezone(UTC)
    posted_at = normalize_posted_at(job.get("posted_at"), now=checked_at)
    if not posted_at:
        return False, "unknown_date", "Source did not provide a usable posting date", ""

    posted = datetime.fromisoformat(posted_at)
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=UTC)
    if posted > checked_at + timedelta(days=1):
        return False, "unknown_date", "Source returned an implausible future posting date", posted_at
    if posted < checked_at - timedelta(days=max_age_days):
        return False, "stale", f"Posted more than {max_age_days} days ago", posted_at

    return True, "active_source_verified", "Fresh posting returned by the source", posted_at


def assess_open_detail(
    job: dict[str, Any], *, now: datetime | None = None
) -> tuple[bool, str, str]:
    """Reject a fresh listing when its fetched detail explicitly says it closed."""
    text = " ".join(str(job.get(key) or "") for key in ("title", "description")).lower()
    if any(marker in text for marker in _CLOSED_MARKERS):
        return False, "closed", "The listing detail says the position is closed"

    match = _VALID_THROUGH.search(str(job.get("description") or ""))
    if match:
        valid_through = normalize_posted_at(match.group(1), now=now)
        if valid_through:
            expiry = datetime.fromisoformat(valid_through)
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=UTC)
            reference = (now or datetime.now(UTC)).astimezone(UTC)
            if expiry < reference:
                return False, "closed", "The listing's application deadline has passed"

    return (
        True,
        str(job.get("validity_status") or "active_source_verified"),
        str(job.get("validity_reason") or "Fresh posting returned by the source"),
    )

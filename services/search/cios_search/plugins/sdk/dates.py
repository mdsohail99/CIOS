"""Strict posted-date normalisation.

Converts ISO strings, epoch seconds/milliseconds, and common relative
phrases ("Posted Today", "Reposted 6 Days Ago") to UTC ISO-8601.
Returns "" for anything unparseable or unbounded (e.g. "30+ Days Ago")
so a stale job can never pass the 30-day freshness gate.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

_RELATIVE_RE = re.compile(
    r"(?:re)?posted\s+(today|yesterday|\d+\s*(?:day|week|month)s?\s*ago)",
    re.IGNORECASE)
_DAYS_AGO_RE = re.compile(r"(\d+)\s*\+?\s*days?\s*ago", re.IGNORECASE)
_UNBOUNDED_RE = re.compile(r"30\s*\+\s*days?", re.IGNORECASE)


def normalize_posted_at(value, now: datetime | None = None) -> str:
    """Normalise a posted date to UTC ISO-8601, or "" when unknown."""
    if value is None:
        return ""
    now = now or datetime.now(UTC)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    if isinstance(value, (int, float)):
        # Epoch seconds vs milliseconds, by magnitude.
        seconds = value / 1000.0 if value > 10**11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tz=UTC).isoformat()
        except (ValueError, OverflowError, OSError):
            return ""
    text = str(value).strip()
    if not text:
        return ""
    if _UNBOUNDED_RE.search(text):
        return ""
    low = text.lower()
    if low in ("today", "posted today", "just posted"):
        return now.isoformat()
    if low in ("yesterday", "posted yesterday"):
        return (now - timedelta(days=1)).isoformat()
    m = _DAYS_AGO_RE.search(text)
    if m:
        days = int(m.group(1))
        if days > 365:
            return ""
        return (now - timedelta(days=days)).isoformat()
    m = re.search(r"(\d+)\s*weeks?\s*ago", low)
    if m:
        return (now - timedelta(weeks=int(m.group(1)))).isoformat()
    m = re.search(r"(\d+)\s*months?\s*ago", low)
    if m:
        return (now - timedelta(days=30 * int(m.group(1)))).isoformat()
    # ISO-8601 (handles trailing Z).
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        dt = None
    if dt is not None:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%b %d, %Y", "%B %d, %Y",
                "%d %B %Y", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=UTC)
            return dt.isoformat()
        except ValueError:
            continue
    return ""

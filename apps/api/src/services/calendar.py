"""Interview invites from Gmail -> calendar, with reminders (spec §16.8).

Flow: a synced Gmail message classified ``interview`` is handed to
:func:`create_calendar_event_for_invite` with its body text (see
``services/gmail_sync.py:handle_interview_invite`` and the
``on_interview`` hook in ``services/email-sync/src/gmail_client.py``).
The invite is parsed for a date/time, employer, role, location and
meeting link; a calendar event is created for THAT user; the linked
Interview row is updated and ``interview.scheduled`` is published.
Nothing here invents a time: an invite with no usable date/time is
recorded as a ``status="unparsed"`` CalendarEvent row with a plain
``parse_note`` saying what was missing — never a guessed time.

Calendar connection is PER-USER, in priority order:

1. The user's own Google Calendar OAuth (vault token
   ``calendar_secret_name(user.id)``, scope ``calendar.events``,
   granted by that user in Settings -> Gmail -> Calendar). Events are
   created on their primary calendar with a popup reminder.
2. The user's own / enabled MCP calendar server (``calendar.create``,
   allowlisted in ``mcp/policy.py``) — the per-user MCP servers W1-C
   built, resolved for that user only.
3. No calendar connected: the event is still stored locally
   (``provider="local"``) with its real time and reminder, so
   Interviews shows it honestly; the user can push it to a calendar
   later (POST /api/v1/calendar/events/{id}/push) once they connect one.

Dedupe: one Gmail invite creates at most one row — the dedupe key is
``CalendarEvent.source_gmail_id`` (the Gmail message id). A second
sync of the same invite returns the existing row, never a duplicate
event. Generated audio / tokens are never stored here; the only rows
written are CalendarEvent (+ the linked Interview) and audit rows.
"""
from __future__ import annotations

import html as _html
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.event_bus import publish
from ..core.vault import calendar_secret_name, get_secret, has_secret
from ..models.models import CalendarEvent, ConfigEntry, Email, Interview

log = logging.getLogger(__name__)

CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_REMINDER_MINUTES = 30
DEFAULT_DURATION_MINUTES = 60

# Timezone abbreviations a sender may write in an invite. A small
# generic map, not user data and not a location default: when no
# timezone is stated at all the time is treated as UTC and the
# parse note says so.
_TZ_ABBREV = {
    "UTC": 0, "GMT": 0, "BST": 60, "CET": 60, "CEST": 120,
    "AWST": 480, "ACST": 570, "ACDT": 630, "AEST": 600, "AEDT": 660,
    "NZST": 720, "NZDT": 780, "IST": 330, "JST": 540, "SGT": 480,
    "EST": -300, "EDT": -240, "CST": -360, "CDT": -300,
    "MST": -420, "MDT": -360, "PST": -480, "PDT": -420,
}

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")
_MONTH_RE = "|".join(_MONTHS) + "|" + "|".join(m[:3] for m in _MONTHS)
_WEEKDAY_RE = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
_TIME_RE = r"(\d{1,2}):(\d{2})\s*([AaPp][Mm])?"
_MEETING_LINK_RE = re.compile(
    r"https?://[^\s\"'<>)]*(?:zoom\.us/j|meet\.google\.com/[a-z-]+|"
    r"teams\.microsoft\.com/l/meetup-join|webex\.com/meet|"
    r"webex\.com/join)[^\s\"'<>)]*", re.IGNORECASE)


@dataclass
class ParsedInvite:
    parseable: bool
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    title: str = "Interview"
    location: str | None = None
    meeting_link: str | None = None
    company: str | None = None
    role: str | None = None
    note: str = ""  # honest caveat, e.g. no timezone stated -> UTC
    reason: str = ""  # why unparseable, when parseable is False
    external_event_id: str | None = None


_ICS_DURATION_RE = re.compile(
    r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$",
    re.IGNORECASE,
)


def _unescape_ics_text(value: str) -> str:
    """Unescape RFC 5545 TEXT escapes (\\n/\\N, \\,, \\;, \\\\)."""
    return re.sub(
        r"\\([nN,;\\])",
        lambda m: "\n" if m.group(1) in ("n", "N") else m.group(1),
        value,
    )


def _unfold_ics_lines(ics_text: str) -> list[str]:
    """Unfold RFC 5545 folded content lines (CRLF/LF followed by space or tab)."""
    normalised = (ics_text or "").replace("\r\n", "\n").replace("\r", "\n")
    unfolded = re.sub(r"\n[ \t]", "", normalised)
    return unfolded.split("\n")


def _split_ics_property(line: str) -> tuple[str, dict[str, str], str] | None:
    """Split a content line into (NAME, params_dict, value), respecting quotes."""
    in_quotes = False
    colon_idx = -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = i
            break
    if colon_idx <= 0:
        return None
    head = line[:colon_idx]
    value = line[colon_idx + 1:]

    parts: list[str] = []
    start = 0
    in_quotes = False
    for i, ch in enumerate(head):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ";" and not in_quotes:
            parts.append(head[start:i])
            start = i + 1
    parts.append(head[start:])

    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for raw_param in parts[1:]:
        if "=" not in raw_param:
            continue
        k, v = raw_param.split("=", 1)
        params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _parse_ics_duration(raw: str | None) -> timedelta | None:
    if not raw:
        return None
    m = _ICS_DURATION_RE.fullmatch(raw.strip())
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    weeks = int(m.group(2) or 0)
    days = int(m.group(3) or 0)
    hours = int(m.group(4) or 0)
    minutes = int(m.group(5) or 0)
    seconds = int(m.group(6) or 0)
    if not any((weeks, days, hours, minutes, seconds)):
        return timedelta(0)
    return sign * timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)


def _parse_ics_datetime(
    raw: str, params: dict[str, str]
) -> tuple[datetime | None, date | None, bool, str | None, bool]:
    """Parse an RFC 5545 DTSTART/DTEND value.

    Returns ``(dt, d_only, all_day, tzid, floating)``.
    Never invents a clock time for date-only values (``dt`` stays ``None``).
    """
    value = (raw or "").strip()
    value_type = (params.get("VALUE") or "").upper()
    tzid = params.get("TZID") or None

    if value_type == "DATE" or re.fullmatch(r"\d{8}", value):
        try:
            d_only = datetime.strptime(value[:8], "%Y%m%d").date()
        except ValueError:
            return None, None, False, tzid, False
        return None, d_only, True, tzid, False

    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?", value, re.IGNORECASE)
    if not m:
        return None, None, False, tzid, False
    try:
        naive = datetime(
            int(m.group(1)), int(m.group(2)), int(m.group(3)),
            int(m.group(4)), int(m.group(5)), int(m.group(6)),
        )
    except ValueError:
        return None, None, False, tzid, False

    if m.group(7):
        return naive.replace(tzinfo=UTC), naive.date(), False, "UTC", False
    if tzid:
        try:
            return naive.replace(tzinfo=ZoneInfo(tzid)), naive.date(), False, tzid, False
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            fallback_tz = _tz_from_token(tzid)
            if fallback_tz is not None:
                return naive.replace(tzinfo=fallback_tz), naive.date(), False, tzid, False
            # Unknown TZID: leave naive/floating so caller discloses honestly.
            return naive, naive.date(), False, tzid, True
    return naive, naive.date(), False, None, True


def parse_ics_events(ics_text: str) -> list[dict]:
    """Pure-Python RFC 5545 ``VEVENT`` parser.

    Handles CRLF/LF line unfolding, ``SUMMARY``, ``DTSTART`` (UTC ``Z``,
    ``TZID=...``, date-only ``YYYYMMDD``, floating local), ``DTEND``,
    ``DURATION``, ``LOCATION``, ``DESCRIPTION`` (unescaping ``\\n``,
    ``\\,``, ``\\;``, ``\\\\``), ``UID``, and meeting links
    (Zoom/Meet/Teams/Webex). Never guesses missing times: date-only
    events keep ``starts_at=None`` with ``all_day=True``.
    """
    if not ics_text or "BEGIN:VEVENT" not in ics_text.upper():
        return []

    events: list[dict] = []
    current: dict | None = None
    in_nested = 0  # skip VALARM / sub-components inside VEVENT

    for line in _unfold_ics_lines(ics_text):
        stripped = line.strip()
        if not stripped:
            continue
        upper = stripped.upper()
        if upper == "BEGIN:VEVENT":
            current = {"_raw_props": {}}
            in_nested = 0
            continue
        if upper == "END:VEVENT":
            if current is not None:
                props: dict[str, tuple[dict[str, str], str]] = current.pop("_raw_props")
                uid = props["UID"][1].strip() if "UID" in props and props["UID"][1].strip() else None
                summary = _unescape_ics_text(props["SUMMARY"][1]).strip() if "SUMMARY" in props else ""
                description = (
                    _unescape_ics_text(props["DESCRIPTION"][1]).strip()
                    if "DESCRIPTION" in props else ""
                )
                location = (
                    _unescape_ics_text(props["LOCATION"][1]).strip()
                    if "LOCATION" in props else None
                ) or None

                starts_at: datetime | None = None
                start_date: date | None = None
                all_day = False
                tzid: str | None = None
                floating = False
                if "DTSTART" in props:
                    starts_at, start_date, all_day, tzid, floating = _parse_ics_datetime(
                        props["DTSTART"][1], props["DTSTART"][0]
                    )

                ends_at: datetime | None = None
                end_date: date | None = None
                if "DTEND" in props:
                    ends_at, end_date, _, _, _ = _parse_ics_datetime(
                        props["DTEND"][1], props["DTEND"][0]
                    )

                dur = _parse_ics_duration(props["DURATION"][1]) if "DURATION" in props else None
                if ends_at is None and starts_at is not None and dur is not None:
                    ends_at = starts_at + dur

                link_haystack = "\n".join(part for part in (location, description, summary) if part)
                link_m = _MEETING_LINK_RE.search(link_haystack)
                meeting_link = link_m.group(0) if link_m else None

                events.append({
                    "uid": uid,
                    "summary": summary or None,
                    "description": description or None,
                    "location": location,
                    "meeting_link": meeting_link,
                    "starts_at": starts_at,
                    "ends_at": ends_at,
                    "start_date": start_date.isoformat() if start_date else None,
                    "end_date": end_date.isoformat() if end_date else None,
                    "all_day": all_day,
                    "tzid": tzid,
                    "floating": floating,
                    "duration_seconds": int(dur.total_seconds()) if dur is not None else None,
                })
            current = None
            in_nested = 0
            continue
        if current is None:
            continue
        if upper.startswith("BEGIN:"):
            in_nested += 1
            continue
        if upper.startswith("END:"):
            in_nested = max(0, in_nested - 1)
            continue
        if in_nested > 0:
            continue
        parsed_prop = _split_ics_property(line)
        if parsed_prop is None:
            continue
        prop_name, params, prop_value = parsed_prop
        # First occurrence wins for single-valued fields we care about.
        current["_raw_props"].setdefault(prop_name, (params, prop_value))

    return events


def _plain_text(body: str) -> str:
    """Strip HTML tags/entities so invite parsing sees the words."""
    text = _html.unescape(body or "")
    if "<" in text and ">" in text:
        text = re.sub(r"<[^>]+>", " ", text)
    return _html.unescape(text)


def _tz_from_token(token: str | None) -> timezone | None:
    if not token:
        return None
    token = token.strip()
    if token.upper() == "Z":
        return UTC
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", token)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))
    minutes = _TZ_ABBREV.get(token.upper())
    if minutes is not None:
        return timezone(timedelta(minutes=minutes))
    return None


def _parse_ampm(hour: int, minute: int, ampm: str | None) -> tuple[int, int] | None:
    if ampm:
        ampm = ampm.lower()
        if hour < 1 or hour > 12:
            return None
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    elif hour > 23:
        return None
    return hour, minute


def _strptime_candidates(date_text: str, time_text: str | None) -> list[tuple[str, list[str]]]:
    """(datetime string, strptime formats) pairs to try, in order."""
    if time_text is None:
        return []
    return [(f"{date_text} {time_text}",
             ["%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p", "%d %B %Y %H:%M",
              "%d %B %Y %I:%M %p", "%d %b %Y %H:%M", "%d %b %Y %I:%M %p",
              "%B %d, %Y %H:%M", "%B %d, %Y %I:%M %p",
              "%B %d %Y %H:%M", "%B %d %Y %I:%M %p",
              "%b %d, %Y %H:%M", "%b %d, %Y %I:%M %p",
              "%b %d %Y %H:%M", "%b %d %Y %I:%M %p",
              "%A, %d %B %Y %H:%M", "%A, %d %B %Y %I:%M %p",
              "%A %d %B %Y %H:%M", "%A %d %B %Y %I:%M %p"])]


def _try_parse(date_text: str, time_text: str | None, tz: timezone | None) -> datetime | None:
    for text, formats in _strptime_candidates(date_text, time_text):
        for fmt in formats:
            try:
                parsed = datetime.strptime(text, fmt)
            except ValueError:
                continue
            return parsed.replace(tzinfo=tz or UTC)
    return None


def _find_datetime(text: str) -> tuple[datetime | None, str, str]:
    """Find a date+time in invite text.

    Returns (starts_at, note, reason). A date with no identifiable
    time is NOT enough — the reason says so and no time is invented.
    """
    # 1. ISO datetime, e.g. 2026-12-05T14:00:00+08:00 or 2026-12-05 14:00 Z.
    m = re.search(r"(\d{4}-\d{2}-\d{2})[T ](\d{1,2}:\d{2})(?::\d{2})?"
                  r"\s*(Z|[+-]\d{2}:?\d{2}|[A-Za-z]{3,4})?", text)
    if m:
        tz = _tz_from_token(m.group(3))
        starts = _try_parse(m.group(1), m.group(2), tz)
        if starts:
            note = "" if m.group(3) else "No timezone was stated in the invite — the time is shown as UTC."
            return starts, note, ""
    # 2. Date and time adjacent on one line, e.g. "Friday, 5 December
    #    2026 at 2:00 PM AWST" or "December 5, 2026, 14:00".
    date_pat = (rf"(?:{_WEEKDAY_RE},?\s+)?(\d{{1,2}})\s+({_MONTH_RE})\s+(\d{{4}})"
                rf"|(?:{_WEEKDAY_RE},?\s+)?({_MONTH_RE})\s+(\d{{1,2}}),?\s+(\d{{4}})")
    for line in text.splitlines():
        dm = re.search(date_pat, line, re.IGNORECASE)
        if not dm:
            continue
        # Prefer a time introduced by "at" ("... at 2:00 PM"); else
        # accept a time only when it is the single time on the line —
        # a line with several times (office hours, lunch) does not
        # say which one is the interview.
        tm = re.search(r"\bat\s+" + _TIME_RE + r"\s*([A-Za-z]{3,4}|[+-]\d{2}:?\d{2}|Z)?", line)
        if not tm:
            if len(re.findall(_TIME_RE, line)) != 1:
                continue
            tm = re.search(_TIME_RE + r"\s*([A-Za-z]{3,4}|[+-]\d{2}:?\d{2}|Z)?", line)
        if not tm:
            continue
        date_text = " ".join(g for g in dm.groups() if g)
        time_text = f"{tm.group(1)}:{tm.group(2)}" + (f" {tm.group(3)}" if tm.group(3) else "")
        tz = _tz_from_token(tm.group(4))
        starts = _try_parse(date_text, time_text, tz)
        if starts:
            note = "" if tm.group(4) else "No timezone was stated in the invite — the time is shown as UTC."
            return starts, note, ""
    # 3. Labelled Date:/Time: lines.
    date_line = re.search(r"Date\s*:\s*(.+)", text, re.IGNORECASE)
    time_line = re.search(r"Time\s*:\s*(.+)", text, re.IGNORECASE)
    if date_line and time_line:
        dm = re.search(date_pat, date_line.group(1), re.IGNORECASE)
        tm = re.search(_TIME_RE + r"\s*([A-Za-z]{3,4}|[+-]\d{2}:?\d{2}|Z)?",
                       time_line.group(1))
        if dm and tm:
            date_text = " ".join(g for g in dm.groups() if g)
            time_text = f"{tm.group(1)}:{tm.group(2)}" + (f" {tm.group(3)}" if tm.group(3) else "")
            starts = _try_parse(date_text, time_text, _tz_from_token(tm.group(4)))
            if starts:
                return starts, ("" if tm.group(4) else
                                "No timezone was stated in the invite — the time is shown as UTC."), ""
    # 4. A date somewhere and exactly one time-like token in the whole
    #    text — combine them. More than one time and no adjacency
    #    means the interview time cannot be told apart from the rest.
    dm = re.search(date_pat, text, re.IGNORECASE)
    if dm:
        times = re.findall(_TIME_RE, text)
        if len(times) == 1:
            hour, minute, ampm = times[0]
            hm = _parse_ampm(int(hour), int(minute), ampm or None)
            if hm:
                date_text = " ".join(g for g in dm.groups() if g)
                starts = _try_parse(date_text, f"{hm[0]:02d}:{hm[1]:02d}", None)
                if starts:
                    return starts, "No timezone was stated in the invite — the time is shown as UTC.", ""
        if not times:
            return None, "", (f"Found a date ({dm.group(0).strip()}) but no time — "
                              "a time is needed to create a calendar event.")
        return None, "", ("Found a date but more than one time in the invite — "
                          "the interview time cannot be told apart from the rest.")
    return None, "", "No date or time was found in the invite."


def _duration_minutes(text: str) -> int:
    m = re.search(r"duration\s*:?\s*(\d+)\s*(hours?|hrs?|minutes?|mins?)", text, re.IGNORECASE)
    if not m:
        return DEFAULT_DURATION_MINUTES
    value = int(m.group(1))
    if m.group(2).lower().startswith("hour") or m.group(2).lower().startswith("hr"):
        return max(15, min(8 * 60, value * 60))
    return max(15, min(8 * 60, value))


def _company_from_sender(sender: str) -> str | None:
    addr = (sender or "").strip()
    if "@" in addr:
        domain = addr.split("@")[-1].strip(">").lower()
        domain = re.sub(r"^(mail|hr|careers|jobs|hiring|recruiting|talent)\.", "", domain)
        label = domain.split(".")[0]
        if label and label not in {"gmail", "outlook", "hotmail", "yahoo", "icloud"}:
            return label.replace("-", " ").title()
    return None


def _role_from_subject(subject: str) -> str | None:
    subject = (subject or "").strip()
    m = re.search(r"interview[^—\-:]*[—\-:]\s*(.+?)(?:\s+at\s+|\s*[-–|]\s*|\s*$)", subject, re.IGNORECASE)
    if m and m.group(1).strip():
        role = m.group(1).strip()
        if len(role) <= 120 and "interview" not in role.lower():
            return role
    m = re.search(r"interview\s+for\s+(?:the\s+|a\s+)?(.+?)(?:\s+role|\s+position|\s+at\s+|\s*$)",
                  subject, re.IGNORECASE)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return None


def parse_interview_invite(
    subject: str,
    sender: str,
    body: str,
    ics_content: str | None = None,
) -> ParsedInvite:
    """Parse an interview invite (subject + sender + plain/HTML body, optional ``.ics``).

    When ``ics_content`` is provided (or ``BEGIN:VEVENT`` appears in ``body``),
    structured RFC 5545 calendar data is parsed first. Never invents a date or
    time: ``parseable`` is False with a plain-words ``reason`` when no usable
    date+time is found."""
    raw_body = body or ""
    ics_source = ics_content if (ics_content and "BEGIN:VEVENT" in ics_content.upper()) else (
        raw_body if "BEGIN:VEVENT" in raw_body.upper() else None
    )
    if ics_source is not None:
        ics_events = parse_ics_events(ics_source)
        if ics_events:
            ev = ics_events[0]
            company = _company_from_sender(sender)
            role = _role_from_subject(subject)
            title = (ev.get("summary") or "").strip()[:300]
            if not title:
                if role and company:
                    title = f"Interview: {role} at {company}"
                elif role:
                    title = f"Interview: {role}"
                elif company:
                    title = f"Interview with {company}"
                elif (subject or "").strip():
                    title = (subject or "").strip()[:300]
                else:
                    title = "Interview"
            meeting_link = ev.get("meeting_link")
            if not meeting_link:
                fallback_m = _MEETING_LINK_RE.search(f"{subject or ''}\n{_plain_text(raw_body)}")
                meeting_link = fallback_m.group(0) if fallback_m else None
            location = ev.get("location") or meeting_link
            starts_at = ev.get("starts_at")
            ends_at = ev.get("ends_at")
            if starts_at is None:
                if ev.get("all_day") and ev.get("start_date"):
                    reason = (
                        f"Found an all-day date ({ev['start_date']}) in the calendar invite "
                        "but no start time — a time is needed to create a calendar event."
                    )
                else:
                    reason = "No date or time was found in the calendar invite."
                return ParsedInvite(
                    parseable=False,
                    title=title,
                    location=location,
                    meeting_link=meeting_link,
                    company=company,
                    role=role,
                    reason=reason,
                    external_event_id=ev.get("uid"),
                )
            note = ""
            if starts_at.tzinfo is None:
                starts_at = starts_at.replace(tzinfo=UTC)
                if ev.get("tzid"):
                    note = (
                        f"Timezone '{ev['tzid']}' was not recognized — "
                        "the time is shown as UTC."
                    )
                else:
                    note = "No timezone was stated in the invite — the time is shown as UTC."
            if ends_at is not None and ends_at.tzinfo is None:
                ends_at = ends_at.replace(tzinfo=UTC)
            if ends_at is None:
                ends_at = starts_at + timedelta(minutes=DEFAULT_DURATION_MINUTES)
            return ParsedInvite(
                parseable=True,
                starts_at=starts_at,
                ends_at=ends_at,
                title=title,
                location=location,
                meeting_link=meeting_link,
                company=company,
                role=role,
                note=note,
                external_event_id=ev.get("uid"),
            )

    text = _plain_text(raw_body)
    combined = f"{subject or ''}\n{text}"
    meeting = _MEETING_LINK_RE.search(combined)
    meeting_link = meeting.group(0) if meeting else None
    location = None
    loc_m = re.search(r"(?:Location|Where|Venue|Address)\s*:\s*([^\n.;]+)", text,
                      re.IGNORECASE)
    if loc_m and loc_m.group(1).strip():
        location = loc_m.group(1).strip()[:300]
    elif meeting_link:
        location = meeting_link
    company = _company_from_sender(sender)
    role = _role_from_subject(subject)
    if role and company:
        title = f"Interview: {role} at {company}"
    elif role:
        title = f"Interview: {role}"
    elif company:
        title = f"Interview with {company}"
    elif (subject or "").strip():
        title = (subject or "").strip()[:300]
    else:
        title = "Interview"
    starts, note, reason = _find_datetime(combined)
    if starts is None:
        return ParsedInvite(parseable=False, title=title, location=location,
                            meeting_link=meeting_link, company=company, role=role,
                            reason=reason)
    ends = starts + timedelta(minutes=_duration_minutes(combined))
    description = (f"Interview invite from {sender}." if sender else "Interview invite.")
    if meeting_link:
        description += f"\nMeeting link: {meeting_link}"
    return ParsedInvite(parseable=True, starts_at=starts, ends_at=ends, title=title,
                        location=location, meeting_link=meeting_link, company=company,
                        role=role, note=note)


# ---------------------------------------------------------------------------
# Calendar backends (per-user only — never a shared/owner calendar)
# ---------------------------------------------------------------------------


class CalendarBackend(Protocol):
    """One user's calendar. ``create_event`` returns the provider's
    event id, or None when the provider gives none."""
    id: str
    name: str

    def create_event(self, parsed: ParsedInvite, *, reminder_minutes: int) -> str | None: ...


def _google_client_credentials() -> tuple[str, str]:
    """This install's Google OAuth client (same client Gmail uses —
    see gmail_sync._google_client_credentials, duplicated here
    because gmail_sync imports this module and cannot be imported
    back). Raises RuntimeError when the client is not configured."""
    import os

    from ..core.config import settings

    client_id = os.environ.get("CIOS_GMAIL_CLIENT_ID") or settings.gmail_client_id
    client_secret = get_secret("gmail_client_secret")
    if not client_id or not client_secret:
        raise RuntimeError("Google sign-in is not configured for this install")
    return client_id, client_secret


class GoogleCalendarBackend:
    """The user's own Google Calendar (primary calendar), via their
    own OAuth refresh token in the vault. ``service`` is injectable
    for tests (a fake googleapiclient service)."""
    id = "google-calendar"
    name = "Google Calendar"

    def __init__(self, user_id: str, service=None):
        self.user_id = str(user_id)
        self._service = service

    def _service_obj(self):
        if self._service is not None:
            return self._service
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        token = get_secret(calendar_secret_name(self.user_id))
        if not token:
            raise RuntimeError("Google Calendar is not connected for this user")
        client_id, client_secret = _google_client_credentials()
        creds = Credentials(token=None, refresh_token=token,
                            token_uri=GOOGLE_TOKEN_URI, client_id=client_id,
                            client_secret=client_secret,
                            scopes=[CALENDAR_EVENTS_SCOPE])
        return build("calendar", "v3", credentials=creds)

    def create_event(self, parsed: ParsedInvite, *, reminder_minutes: int) -> str | None:
        if parsed.starts_at is None or parsed.ends_at is None:
            return None  # no usable times: nothing to create
        body = {
            "summary": parsed.title,
            "start": {"dateTime": parsed.starts_at.isoformat(), "timeZone": "UTC"},
            "end": {"dateTime": parsed.ends_at.isoformat(), "timeZone": "UTC"},
            "reminders": {"useDefault": False,
                          "overrides": [{"method": "popup", "minutes": reminder_minutes}]},
        }
        if parsed.location:
            body["location"] = parsed.location
        description = parsed.title
        if parsed.meeting_link:
            description += f"\nMeeting link: {parsed.meeting_link}"
        body["description"] = description
        created = self._service_obj().events().insert(calendarId="primary", body=body).execute()
        return (created or {}).get("id")


class McpCalendarBackend:
    """The user's calendar through their own / enabled MCP calendar
    server (``calendar.create``, allowlisted). ``client`` is
    injectable for tests (a fake McpClient)."""
    id = "mcp-calendar"
    name = "Calendar (MCP)"

    def __init__(self, user_id: str, db: Session, client=None):
        self.user_id = str(user_id)
        self._db = db
        self._client = client

    def create_event(self, parsed: ParsedInvite, *, reminder_minutes: int) -> str | None:
        if parsed.starts_at is None or parsed.ends_at is None:
            return None  # no usable times: nothing to create
        from ..mcp.client import McpClient, McpRegistry

        client = self._client or McpClient(McpRegistry())
        result = client.call_tool(
            "google-calendar", "calendar.create",
            {"title": parsed.title,
             "start": parsed.starts_at.isoformat(),
             "end": parsed.ends_at.isoformat(),
             "location": parsed.location or "",
             "description": parsed.meeting_link or "",
             "reminderMinutes": reminder_minutes},
            db=self._db, user_id=self.user_id)
        try:
            data = json.loads(result.get("result") or "")
            if isinstance(data, dict) and data.get("id"):
                return str(data["id"])
        except (ValueError, TypeError):
            pass
        return None


def google_calendar_connected(db: Session, user_id: str) -> bool:
    return has_secret(calendar_secret_name(str(user_id)))


def mcp_calendar_enabled(db: Session, user_id: str) -> bool:
    try:
        from ..mcp.client import McpRegistry

        return bool(McpRegistry().is_enabled("google-calendar", db=db, user_id=str(user_id)))
    except (ImportError, OSError, RuntimeError, ValueError):  # no usable MCP registry
        return False


def calendar_status(db: Session, user_id: str) -> dict:
    """Honest per-user calendar state for Settings / Interviews."""
    google = google_calendar_connected(db, user_id)
    mcp = mcp_calendar_enabled(db, user_id)
    return {"googleConnected": google, "mcpConnected": mcp,
            "connected": google or mcp,
            "reminderMinutes": DEFAULT_REMINDER_MINUTES}


def _resolve_backend(db: Session, user_id: str):
    """This user's calendar, in priority order: their own Google
    Calendar, then their MCP calendar server, else None (local-only)."""
    if google_calendar_connected(db, user_id):
        return GoogleCalendarBackend(user_id)
    if mcp_calendar_enabled(db, user_id):
        return McpCalendarBackend(user_id, db)
    return None


def _link_interview(db: Session, user_id: str, email: Email | None,
                    event: CalendarEvent, parsed: ParsedInvite) -> Interview | None:
    """Link the event to the application's Interview row (create it
    when the invite names an application), with the real time —
    never an invented one."""
    if not email or not email.application_id:
        return None
    interview = db.query(Interview).filter(
        Interview.application_id == email.application_id,
        Interview.user_id == str(user_id)).first()
    if not interview:
        interview = Interview(id=str(uuid.uuid4()), user_id=str(user_id),
                              application_id=email.application_id)
        db.add(interview)
        db.flush()
    if parsed.parseable and parsed.starts_at is not None:
        interview.scheduled_at = parsed.starts_at
        if parsed.location:
            interview.location = parsed.location
    interview.calendar_event_id = event.id
    event.interview_id = interview.id
    db.flush()
    return interview


def create_calendar_event_for_invite(db: Session, user, email: Email, body: str,
                                     backend=None, ics_content: str | None = None) -> dict:
    """Turn one synced interview invite into a calendar event for
    this user. Dedupe on the Gmail id; never raises — a backend
    failure or an unparseable invite is recorded on the row
    (``status`` + ``parse_note``) and returned honestly, so a sync
    can never be broken by the calendar step.

    Returns {"created": bool, "eventId": str, "status": str,
    "provider": str, "reason": str} — ``created`` is False only when
    the row already existed (a re-sync of the same invite)."""
    user_id = str(user.id)
    gmail_id = email.gmail_id
    existing = db.query(CalendarEvent).filter(
        CalendarEvent.user_id == user_id,
        CalendarEvent.source_gmail_id == gmail_id).first()
    if existing:
        return {"created": False, "eventId": existing.id, "status": existing.status,
                "provider": existing.provider, "reason": "already exists for this invite"}
    parsed = parse_interview_invite(
        email.subject or "", email.sender or "", body or "", ics_content=ics_content
    )
    if not parsed.parseable:
        event = CalendarEvent(
            id=str(uuid.uuid4()), user_id=user_id, provider="local",
            external_event_id=parsed.external_event_id,
            title=parsed.title, status="unparsed", parse_note=parsed.reason,
            location=parsed.location, reminder_minutes=DEFAULT_REMINDER_MINUTES,
            source_gmail_id=gmail_id)
        db.add(event)
        db.flush()
        write_audit(db, actor=f"user:{user_id}", action="calendar.invite_unparsed",
                    entity_type="calendar-event", entity_id=event.id, user_id=user_id,
                    details={"gmail_id": gmail_id, "reason": parsed.reason})
        db.commit()
        return {"created": True, "eventId": event.id, "status": "unparsed",
                "provider": "local", "reason": parsed.reason}
    chosen = backend if backend is not None else _resolve_backend(db, user_id)
    provider = chosen.id if chosen is not None else "local"
    external_id: str | None = None
    failure: str | None = None
    if chosen is not None:
        try:
            external_id = chosen.create_event(parsed, reminder_minutes=DEFAULT_REMINDER_MINUTES)
        except Exception as exc:  # noqa: BLE001 — recorded on the row, never raised
            failure = str(exc)[:300]
            log.warning("calendar_create_failed", extra={"user_id": user_id, "error": failure})
    event = CalendarEvent(
        id=str(uuid.uuid4()), user_id=user_id, provider=provider,
        external_event_id=external_id or parsed.external_event_id, title=parsed.title,
        starts_at=parsed.starts_at, ends_at=parsed.ends_at,
        location=parsed.location,
        description=(f"Interview invite from {email.sender}."
                     + (f"\nMeeting link: {parsed.meeting_link}" if parsed.meeting_link else "")),
        reminder_minutes=DEFAULT_REMINDER_MINUTES,
        status="failed" if failure else "created",
        parse_note=(parsed.note or None) if not failure else f"Calendar create failed: {failure}",
        source_gmail_id=gmail_id)
    db.add(event)
    db.flush()
    interview = _link_interview(db, user_id, email, event, parsed)
    if failure:
        write_audit(db, actor=f"user:{user_id}", action="calendar.event_failed",
                    entity_type="calendar-event", entity_id=event.id, user_id=user_id,
                    details={"gmail_id": gmail_id, "provider": provider})
    else:
        write_audit(db, actor=f"user:{user_id}", action="calendar.event_created",
                    entity_type="calendar-event", entity_id=event.id, user_id=user_id,
                    details={"gmail_id": gmail_id, "provider": provider,
                             "reminder_minutes": DEFAULT_REMINDER_MINUTES})
    db.commit()
    if not failure and interview is not None:
        publish("interview.scheduled",
                {"user_id": user_id, "application_id": email.application_id,
                 "interview_id": interview.id, "calendar_event_id": event.id,
                 "starts_at": parsed.starts_at.isoformat() if parsed.starts_at else None})
    return {"created": True, "eventId": event.id,
            "status": "failed" if failure else "created",
            "provider": provider,
            "reason": failure or parsed.note or ""}


def push_calendar_event(db: Session, user, event: CalendarEvent, backend=None) -> dict:
    """Push a stored local/failed event to the user's connected
    calendar. Idempotent: an event that already has a provider event
    id is not pushed twice. Returns the same outcome shape as the
    invite flow."""
    user_id = str(user.id)
    if event.user_id != user_id:
        raise ValueError("Calendar event belongs to a different user")
    if event.external_event_id:
        return {"created": False, "eventId": event.id, "status": event.status,
                "provider": event.provider, "reason": "already on a calendar"}
    if event.status == "unparsed" or not event.starts_at:
        return {"created": False, "eventId": event.id, "status": event.status,
                "provider": event.provider,
                "reason": event.parse_note or "No date or time to push — the invite could not be parsed."}
    chosen = backend if backend is not None else _resolve_backend(db, user_id)
    if chosen is None:
        return {"created": False, "eventId": event.id, "status": event.status,
                "provider": event.provider, "reason": "No calendar is connected yet"}
    parsed = ParsedInvite(parseable=True, starts_at=event.starts_at, ends_at=event.ends_at,
                          title=event.title or "Interview", location=event.location,
                          meeting_link=None)
    try:
        external_id = chosen.create_event(parsed, reminder_minutes=event.reminder_minutes or 30)
    except Exception as exc:  # noqa: BLE001 — recorded, never raised
        event.status = "failed"
        event.parse_note = f"Calendar create failed: {str(exc)[:300]}"
        db.commit()
        return {"created": False, "eventId": event.id, "status": "failed",
                "provider": chosen.id, "reason": str(exc)[:300]}
    event.provider = chosen.id
    event.external_event_id = external_id
    event.status = "created"
    event.parse_note = None
    db.commit()
    return {"created": True, "eventId": event.id, "status": "created",
            "provider": chosen.id, "reason": ""}


def set_google_calendar_consented(db: Session, user_id: str, connected: bool) -> None:
    """Record per-user that this user granted the calendar.events
    scope (ConfigEntry plugin "calendar", key "google"). The token
    itself lives in the vault, never here."""
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == str(user_id), ConfigEntry.plugin_id == "calendar",
        ConfigEntry.key == "google").first()
    value = {"connected": bool(connected)}
    if row:
        row.value = value
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=str(user_id), plugin_id="calendar",
                           key="google", value=value, updated_by="system:calendar-oauth"))

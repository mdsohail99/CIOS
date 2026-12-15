"""Single-use CAS approval cards backed by StateStore (Phase 4.3 / B4, B5).

Why a nonce and not "yes": a tap payload is untrusted input from an external
messaging transport. Every card mints an unguessable nonce, and the target
application is resolved from the stored nonce payload—never from "whatever is
pending".

Why CAS via ``StateStore.consume_once``: double taps or concurrent desktop and
mobile approvals must never reach two submit calls. ``consume_once`` atomically
pops the actionable card payload so at most one caller wins.

Outbound payload allowlist (B5): :func:`render_card` and
:func:`render_whatsapp_card` accept only the card dict (no ``**kwargs``) and
render allowlisted, whitespace-collapsed, length-capped fields only. Profile
fields, resume text, evidence chunks, and secret material cannot enter the card.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from ....core.state_store import StateStore, get_state_store
from ....models.models import ChannelCard

#: Actionable window for an approval card (15 minutes).
DEFAULT_TTL_S = 900

#: Durable card metadata retention window (7 days) for typed expiry/replay status.
_META_TTL_S = 7 * 86_400

#: Callback payload prefixes shared by renderer and dispatcher.
APPROVE_ACTION = "ap"
REJECT_ACTION = "rj"

#: Typed rejection reasons (never raised as unhandled exceptions).
UNKNOWN_NONCE = "unknown_nonce"
EXPIRED = "expired"
ALREADY_CONSUMED = "already_consumed"

#: Unambiguous 4-character short code alphabet (omits I, O, 0, 1) for WhatsApp replies.
_SHORT_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

_MAX_DESCRIPTION = 900

_BODY = """{company} — {role}

<b>Location</b>  {location}
<b>Salary</b>    {salary}
<b>Mode</b>      {work_mode}
<b>Posted</b>    {posted}
<b>Score</b>     {score}
<b>Status</b>    {status}

<b>Posting</b>
{description}

{documents}{reason}"""

_DOCUMENTS = """<b>Documents</b>
{links}
"""

# Serializes local StateStore consume_once + cardmeta consumed_at update so a
# concurrent loser never observes consumed_at=None between pop and meta update.
_CONSUME_LOCK = threading.Lock()


def _card_key(nonce: str) -> str:
    return f"channels:card:{nonce}"


def _meta_key(nonce: str) -> str:
    return f"channels:cardmeta:{nonce}"


def _shortcode_key(user_id: str, short_code: str) -> str:
    return f"channels:shortcode:{user_id}:{short_code}"


def _now() -> datetime:
    return datetime.now(UTC)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _hash_nonce(nonce: str) -> str:
    return hashlib.sha256(str(nonce).encode("utf-8")).hexdigest()


def _card_from_db_row(row: ChannelCard, nonce: str) -> dict[str, Any]:
    try:
        payload = json.loads(row.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    out = dict(payload)
    out.update(
        {
            "nonce": nonce,
            "application_id": row.application_id,
            "user_id": row.user_id,
            "short_code": row.short_code,
            "created_at": _as_utc(row.created_at).isoformat() if row.created_at else None,
            "expires_at": _as_utc(row.expires_at).isoformat() if row.expires_at else None,
            "consumed_at": _as_utc(row.consumed_at).isoformat() if row.consumed_at else None,
        }
    )
    return out


def _one_line(value: Any, limit: int = 200) -> str:
    """Collapse whitespace and truncate to prevent prompt/markup injection."""
    text = " ".join(str(value or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _or_unknown(value: Any, limit: int = 200) -> str:
    return _one_line(value, limit) or "not stated"


def _html_escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _html_escape_attr(value: str) -> str:
    return _html_escape(value).replace('"', "&quot;")


def _generate_short_code(user_id: str, store: StateStore) -> str:
    for _ in range(32):
        code = "".join(secrets.choice(_SHORT_CODE_ALPHABET) for _ in range(4))
        if store.get(_shortcode_key(user_id, code)) is None:
            return code
    return "".join(secrets.choice(_SHORT_CODE_ALPHABET) for _ in range(4))


def create_card(
    application_id: str,
    *,
    user_id: str,
    company: str | None,
    role: str | None,
    status: str | None,
    reason: str | None = None,
    location: str | None = None,
    salary: str | None = None,
    work_mode: str | None = None,
    posted: str | None = None,
    score: Any = None,
    description: str | None = None,
    job_url: str | None = None,
    resume_url: str | None = None,
    cover_url: str | None = None,
    ttl_s: int = DEFAULT_TTL_S,
    store: StateStore | None = None,
    db: Session | None = None,
    channel: str = "auto",
    action: str = "approve_submit",
) -> dict[str, Any]:
    """Mint a single-use nonce + 4-char short code and store card state in StateStore (+ optional DB)."""
    st = store or get_state_store()
    uid = str(user_id)
    now = _now()
    nonce = secrets.token_urlsafe(24)
    short_code = _generate_short_code(uid, st)
    expires_dt = now + timedelta(seconds=ttl_s)
    expires_at = expires_dt.isoformat()

    card: dict[str, Any] = {
        "nonce": nonce,
        "application_id": str(application_id),
        "user_id": uid,
        "company": company,
        "role": role,
        "status": status,
        "reason": reason,
        "location": location,
        "salary": salary,
        "work_mode": work_mode,
        "posted": posted,
        "score": score,
        "description": description,
        "job_url": job_url,
        "resume_url": resume_url,
        "cover_url": cover_url,
        "provider_message_id": None,
        "short_code": short_code,
        "outcome": None,
        "created_at": now.isoformat(),
        "expires_at": expires_at,
        "consumed_at": None,
    }
    meta: dict[str, Any] = {
        "nonce": nonce,
        "application_id": str(application_id),
        "user_id": uid,
        "company": company,
        "role": role,
        "status": status,
        "short_code": short_code,
        "provider_message_id": None,
        "outcome": None,
        "created_at": card["created_at"],
        "expires_at": expires_at,
        "consumed_at": None,
    }

    st.set(_card_key(nonce), dict(card), ttl_seconds=float(ttl_s))
    st.set(_meta_key(nonce), meta, ttl_seconds=float(_META_TTL_S))
    st.set(_shortcode_key(uid, short_code), nonce, ttl_seconds=float(_META_TTL_S))
    if db is not None:
        persisted_payload = {k: v for k, v in card.items() if k != "nonce"}
        db.add(
            ChannelCard(
                user_id=uid,
                channel=str(channel or "auto")[:32],
                nonce_hash=_hash_nonce(nonce),
                short_code=short_code,
                application_id=str(application_id),
                action=str(action or "approve_submit")[:64],
                payload_json=json.dumps(persisted_payload, default=str),
                expires_at=expires_dt,
                consumed_at=None,
            )
        )
        db.commit()
    return card


def resolve_short_code(
    user_id: str,
    short_code: str,
    store: StateStore | None = None,
) -> str | None:
    """Resolve a user-scoped 4-character WhatsApp reply code to its card nonce."""
    uid = str(user_id or "").strip()
    code = (short_code or "").strip().upper()
    if not uid or not code:
        return None
    st = store or get_state_store()
    nonce = st.get(_shortcode_key(uid, code))
    return str(nonce) if isinstance(nonce, str) and nonce else None


def get_card(
    nonce: str,
    store: StateStore | None = None,
    db: Session | None = None,
) -> dict[str, Any] | None:
    """Return the active card payload or durable metadata for ``nonce``, else ``None``."""
    if not nonce:
        return None
    st = store or get_state_store()
    payload = st.get(_card_key(nonce))
    meta = st.get(_meta_key(nonce))
    if isinstance(payload, dict):
        merged = dict(payload)
        if isinstance(meta, dict):
            for field in ("consumed_at", "outcome", "provider_message_id"):
                if meta.get(field) is not None:
                    merged[field] = meta[field]
        return merged
    if isinstance(meta, dict):
        return dict(meta)
    if db is not None:
        row = (
            db.query(ChannelCard)
            .filter(ChannelCard.nonce_hash == _hash_nonce(nonce))
            .first()
        )
        if row is not None:
            return _card_from_db_row(row, nonce)
    return None


def consume_card(
    nonce: str,
    *,
    user_id: str | None = None,
    store: StateStore | None = None,
    db: Session | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Atomically claim a single-use approval card via DB CAS and/or ``StateStore.consume_once``.

    Returns ``(payload, None)`` on success, or ``(None, reason)`` where
    ``reason`` is one of :data:`UNKNOWN_NONCE`, :data:`ALREADY_CONSUMED`, or
    :data:`EXPIRED`. Never allows a mismatched ``user_id`` to consume another
    user's card.
    """
    if not nonce:
        return None, UNKNOWN_NONCE
    st = store or get_state_store()
    uid = str(user_id) if user_id is not None else None

    with _CONSUME_LOCK:
        if db is not None:
            db_row = (
                db.query(ChannelCard)
                .filter(ChannelCard.nonce_hash == _hash_nonce(nonce))
                .first()
            )
            if db_row is not None:
                if uid is not None and db_row.user_id != uid:
                    return None, UNKNOWN_NONCE
                now = _now()
                if db_row.consumed_at is not None:
                    return None, ALREADY_CONSUMED
                if _as_utc(db_row.expires_at) <= now:
                    return None, EXPIRED
                updated = (
                    db.query(ChannelCard)
                    .filter(
                        ChannelCard.id == db_row.id,
                        ChannelCard.consumed_at.is_(None),
                    )
                    .update({"consumed_at": now}, synchronize_session=False)
                )
                db.commit()
                if not updated:
                    return None, ALREADY_CONSUMED
                payload = st.consume_once(_card_key(nonce))
                now_iso = now.isoformat()
                meta = st.get(_meta_key(nonce))
                if isinstance(meta, dict):
                    updated_meta = dict(meta)
                    updated_meta["consumed_at"] = now_iso
                    st.set(_meta_key(nonce), updated_meta, ttl_seconds=float(_META_TTL_S))
                if isinstance(payload, dict):
                    claimed = dict(payload)
                    claimed["consumed_at"] = now_iso
                    return claimed, None
                db.refresh(db_row)
                return _card_from_db_row(db_row, nonce), None

        meta = st.get(_meta_key(nonce))
        if uid is not None:
            if isinstance(meta, dict) and meta.get("user_id") != uid:
                return None, UNKNOWN_NONCE
            if meta is None:
                peek = st.get(_card_key(nonce))
                if isinstance(peek, dict) and peek.get("user_id") != uid:
                    return None, UNKNOWN_NONCE

        payload = st.consume_once(_card_key(nonce))
        if isinstance(payload, dict):
            now_iso = _now().isoformat()
            updated_meta = (
                dict(meta)
                if isinstance(meta, dict)
                else {
                    "nonce": nonce,
                    "application_id": payload.get("application_id"),
                    "user_id": payload.get("user_id"),
                    "company": payload.get("company"),
                    "role": payload.get("role"),
                    "status": payload.get("status"),
                    "short_code": payload.get("short_code"),
                    "expires_at": payload.get("expires_at"),
                    "outcome": None,
                }
            )
            updated_meta["consumed_at"] = now_iso
            st.set(_meta_key(nonce), updated_meta, ttl_seconds=float(_META_TTL_S))
            claimed = dict(payload)
            claimed["consumed_at"] = now_iso
            return claimed, None

        if meta is None or not isinstance(meta, dict):
            return None, UNKNOWN_NONCE
        if meta.get("consumed_at"):
            return None, ALREADY_CONSUMED
        return None, EXPIRED


def _update_db_card_payload(db: Session | None, nonce: str, field: str, value: Any) -> None:
    if db is None or not nonce:
        return
    row = (
        db.query(ChannelCard)
        .filter(ChannelCard.nonce_hash == _hash_nonce(nonce))
        .first()
    )
    if row is None:
        return
    try:
        payload = json.loads(row.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload[field] = value
    row.payload_json = json.dumps(payload, default=str)
    db.commit()


def set_card_outcome(
    nonce: str,
    outcome: str | None,
    store: StateStore | None = None,
    db: Session | None = None,
) -> None:
    """Persist the final outcome label onto durable card metadata."""
    if not nonce:
        return
    st = store or get_state_store()
    meta = st.get(_meta_key(nonce))
    if isinstance(meta, dict):
        updated = dict(meta)
        updated["outcome"] = outcome
        st.set(_meta_key(nonce), updated, ttl_seconds=float(_META_TTL_S))
    _update_db_card_payload(db, nonce, "outcome", outcome)


def set_message_id(
    nonce: str,
    message_id: str | None,
    store: StateStore | None = None,
    db: Session | None = None,
) -> None:
    """Persist the outbound provider message ID onto durable card metadata."""
    if not nonce or not message_id:
        return
    st = store or get_state_store()
    meta = st.get(_meta_key(nonce))
    if isinstance(meta, dict):
        updated = dict(meta)
        updated["provider_message_id"] = str(message_id)
        st.set(_meta_key(nonce), updated, ttl_seconds=float(_META_TTL_S))
    _update_db_card_payload(db, nonce, "provider_message_id", str(message_id))


def render_keyboard(card: dict[str, Any]) -> dict[str, Any]:
    """Telegram inline keyboard carrying the nonce for Approve / Reject."""
    nonce = str(card.get("nonce") or "")
    if not nonce:
        return {}
    return {
        "inline_keyboard": [
            [
                {"text": "Approve", "callback_data": f"{APPROVE_ACTION}:{nonce}"},
                {"text": "Reject", "callback_data": f"{REJECT_ACTION}:{nonce}"},
            ]
        ]
    }


def render_card(card: dict[str, Any]) -> str:
    """Render the Telegram HTML approval card from allowlisted fields only (B5)."""
    description = _one_line(card.get("description"), _MAX_DESCRIPTION)
    if description:
        description = _html_escape(description)
    else:
        description = "<i>No description was stored for this posting.</i>"

    links: list[str] = []
    posting_url = _one_line(card.get("job_url"), 400)
    if posting_url.startswith(("http://", "https://")):
        links.append(f'<a href="{_html_escape_attr(posting_url)}">View the posting</a>')
    resume_url = _one_line(card.get("resume_url"), 400)
    if resume_url.startswith(("http://", "https://")):
        links.append(f'<a href="{_html_escape_attr(resume_url)}">Preview tailored resume</a>')
    cover_url = _one_line(card.get("cover_url"), 400)
    if cover_url.startswith(("http://", "https://")):
        links.append(f'<a href="{_html_escape_attr(cover_url)}">Preview cover letter</a>')

    documents = _DOCUMENTS.format(links="\n".join(links)) if links else ""
    reason_text = _one_line(card.get("reason"), 300)

    return _BODY.format(
        company=_html_escape(_one_line(card.get("company"), 120) or "Unknown company"),
        role=_html_escape(_one_line(card.get("role"), 160) or "Unknown role"),
        location=_html_escape(_or_unknown(card.get("location"), 120)),
        salary=_html_escape(_or_unknown(card.get("salary"), 80)),
        work_mode=_html_escape(_or_unknown(card.get("work_mode"), 40)),
        posted=_html_escape(_or_unknown(card.get("posted"), 40)),
        score=_html_escape(_or_unknown(card.get("score"), 20)),
        status=_html_escape(_one_line(card.get("status"), 40) or "pending-approval"),
        description=description,
        documents=documents,
        reason=(f"\n<i>{_html_escape(reason_text)}</i>\n" if reason_text else ""),
    )


def render_whatsapp_card(card: dict[str, Any]) -> str:
    """Render a plain-text WhatsApp approval card with short-code reply commands."""
    company = _one_line(card.get("company"), 120) or "Unknown company"
    role = _one_line(card.get("role"), 160) or "Unknown role"
    location = _or_unknown(card.get("location"), 120)
    salary = _or_unknown(card.get("salary"), 80)
    work_mode = _or_unknown(card.get("work_mode"), 40)
    score = _or_unknown(card.get("score"), 20)
    status = _one_line(card.get("status"), 40) or "pending-approval"
    short_code = _one_line(card.get("short_code"), 12) or "----"
    summary = _one_line(card.get("description"), 400) or "No description stored."
    lines = [
        f"*{company} — {role}*",
        f"Code: {short_code}",
        f"Location: {location} | Mode: {work_mode}",
        f"Salary: {salary} | Score: {score} | Status: {status}",
        f"Summary: {summary}",
    ]
    posting_url = _one_line(card.get("job_url"), 400)
    if posting_url.startswith(("http://", "https://")):
        lines.append(f"Posting: {posting_url}")
    reason = _one_line(card.get("reason"), 240)
    if reason:
        lines.append(f"Note: {reason}")
    lines.append(f"Reply: AP {short_code} to Approve | RJ {short_code} to Reject")
    return "\n".join(lines)


def render_whatsapp_notice(
    notice_type: str,
    card: dict[str, Any],
    *,
    detail: str | None = None,
) -> str:
    """Render a plain-text WhatsApp status notice for approval lifecycle events."""
    company = _one_line(card.get("company"), 120) or "Unknown company"
    role = _one_line(card.get("role"), 160) or "Unknown role"
    short_code = _one_line(card.get("short_code"), 12) or "----"
    extra = f" — {_one_line(detail, 240)}" if detail else ""
    if notice_type == "session_expired_refilling":
        return (
            f"[{short_code}] Session expired for {company} — {role}. "
            f"Re-filling application form now and sending a fresh approval card shortly.{extra}"
        )
    if notice_type == "refilled":
        return (
            f"[{short_code}] Form re-filled for {company} — {role}. "
            f"Please review the fresh approval card.{extra}"
        )
    if notice_type == "submitted":
        return f"[{short_code}] Submitted: {company} — {role}.{extra}"
    if notice_type == "rejected":
        return f"[{short_code}] Rejected: {company} — {role}.{extra}"
    if notice_type == "failed":
        return f"[{short_code}] Action failed for {company} — {role}{extra}"
    return f"[{short_code}] Update ({_one_line(notice_type, 40)}): {company} — {role}{extra}"

"""Gmail sync: Gmail connector only, gmail.readonly, dedupe on gmail_id.
Interview/Offer/Rejected ALWAYS need confirmation (docs/api/email-sync.md).

Gmail consent is PER-USER: each signed-in user connects THEIR OWN Gmail
account through Google OAuth, and the refresh token is stored in the
vault under ``gmail_secret_name(user.id)`` — never under one shared
name, never in the DB, never logged, never returned by any endpoint.
One user's token can never sync, report, or disconnect another user's
Gmail. No mock/fake Gmail client exists in any production path: the
only Gmail client is services/email-sync/src/gmail_client.py (real
Gmail API); fakes live in tests only, injected via its ``service=``
parameter.

Moved verbatim from ``routers/email.py`` (design §8): this is the core
Gmail implementation; the router keeps only endpoints.
"""
from __future__ import annotations

import importlib.util
import os
import secrets
import sys
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.config import settings
from ..core.paths import repo_root
from ..core.state_store import get_state_store
from ..core.vault import get_secret
from ..models.models import Application, ApplicationEvent, ConfigEntry, Email

# The scope a user must grant at connect time before CIOS may send mail
# from their Gmail. Consent is recorded per user (ConfigEntry, plugin
# "gmail", key "send_scope") at OAuth callback time, from the scopes
# Google actually granted — never assumed from the requested scopes.
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"


def gmail_send_consented(db: Session, user_id: str) -> bool:
    """Whether this user granted gmail.send when they connected Gmail.
    A user who connected with read-only consent must reconnect and
    allow sending before anything is sent from their account."""
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == str(user_id), ConfigEntry.plugin_id == "gmail",
        ConfigEntry.key == "send_scope").first()
    return bool(row and (row.value or {}).get("sendConsented"))


def set_gmail_send_consented(db: Session, user_id: str, consented: bool) -> None:
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == str(user_id), ConfigEntry.plugin_id == "gmail",
        ConfigEntry.key == "send_scope").first()
    value = {"sendConsented": bool(consented)}
    if row:
        row.value = value
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=str(user_id), plugin_id="gmail",
                           key="send_scope", value=value, updated_by="system:gmail-oauth"))


def send_gmail_message(db: Session, user_id: str, to: str, subject: str, body: str,
                       service=None) -> str:
    """Send one message from this user's own Gmail account.

    Requires this user's own vault refresh token AND their recorded
    gmail.send consent. Raises RuntimeError (never sends, never claims
    a send) when Gmail is not connected, consent is missing, or the
    Gmail client cannot be loaded; other exceptions from the Gmail API
    propagate for the caller to report honestly. ``service`` is
    injectable for tests (a fake Gmail service)."""
    from ..core.vault import gmail_secret_name as _gmail_secret_name

    token = get_secret(_gmail_secret_name(str(user_id)))
    if not token:
        raise RuntimeError("Gmail is not connected — connect Gmail first")
    if not gmail_send_consented(db, user_id):
        raise RuntimeError(
            "Gmail sending is not allowed yet — reconnect Gmail and allow "
            "sending when Google asks")
    client = _load_gmail_client()
    send_fn = getattr(client, "send_gmail_email", None)
    if service is not None:
        send_message = getattr(client, "send_message", None)
        if not callable(send_message):
            raise RuntimeError("Gmail client cannot send messages")
        return send_message(service, to, subject, body)
    if not callable(send_fn):
        raise RuntimeError("Gmail client cannot send messages")  # noqa: TRY004 — missing send capability is a client-configuration error, not a mistyped argument; RuntimeError is the established contract
    return send_fn(token, to, subject, body)

_GMAIL_CLIENT_MODULE: object | None = None


def _load_gmail_client():
    """Load services/email-sync/src/gmail_client.py by file path.

    That directory is hyphenated (``services/email-sync``), so it is NOT
    an importable package — the old ``from services.email_sync.src.
    gmail_client import ...`` raised ImportError and sync silently
    returned 0 processed. Loading by path is the fix; the module is
    cached after the first load. Raises ImportError if the file is
    missing (callers turn that into a 502, never a silent 0).
    """
    global _GMAIL_CLIENT_MODULE
    if _GMAIL_CLIENT_MODULE is not None:
        return _GMAIL_CLIENT_MODULE
    path = repo_root() / "services" / "email-sync" / "src" / "gmail_client.py"
    if not path.is_file():
        raise ImportError(f"Gmail client not found at {path}")
    spec = importlib.util.spec_from_file_location("cios_gmail_client", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load Gmail client from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["cios_gmail_client"] = module
    spec.loader.exec_module(module)
    _GMAIL_CLIENT_MODULE = module
    return module


# One-time OAuth CSRF states (shared by Gmail & Calendar) stored in StateStore
# with TTL expiry and atomic single-use CAS consumption.
_OAUTH_STATE_TTL_SECONDS = 600
_OAUTH_STATE_PREFIX = "oauth:google:"


def _register_oauth_state(user_id: str) -> str:
    state = secrets.token_urlsafe(32)
    get_state_store().set(f"{_OAUTH_STATE_PREFIX}{state}", user_id, ttl_seconds=_OAUTH_STATE_TTL_SECONDS)
    return state


def _consume_oauth_state(state: str) -> str | None:
    user_id = get_state_store().consume_once(f"{_OAUTH_STATE_PREFIX}{state}")
    return user_id if isinstance(user_id, str) else None


def _gmail_redirect_uri(request: Request) -> str:
    override = os.environ.get("CIOS_GMAIL_REDIRECT_URI")
    if override:
        return override
    return str(request.base_url).rstrip("/") + "/api/v1/email/oauth/callback"


def _google_client_credentials() -> tuple[str, str]:
    """Google OAuth client id/secret from env/vault (never from code).

    Client id: CIOS_GMAIL_CLIENT_ID env or settings.gmail_client_id.
    Client secret: vault ``gmail_client_secret`` (env fallback
    CIOS_SECRET_GMAIL_CLIENT_SECRET). Raises 409 when not configured.
    """
    client_id = os.environ.get("CIOS_GMAIL_CLIENT_ID") or settings.gmail_client_id
    client_secret = get_secret("gmail_client_secret")
    if not client_id or not client_secret:
        # Plain user words only: no env-var names, no vault/secret names
        # — the frontend surfaces this detail verbatim, and the user
        # cannot fix a missing server-side Google sign-in themselves.
        raise HTTPException(
            status_code=409,
            detail="Gmail isn't set up yet — the Google sign-in for this app hasn't been "
                   "configured. Ask the person who set up the app to finish the Gmail "
                   "setup, then try connecting again.")
    return client_id, client_secret

# kind -> (proposed status, confidence threshold, needs confirmation)
KIND_MAP = {
    "acknowledgement": ("acknowledged", 0.80, False),
    "shortlist": ("shortlisted", 0.80, False),
    "assessment": (None, 0.82, False),
    "interview": ("interview", 0.85, True),
    "offer": ("offer", 0.90, True),
    "rejection": ("rejected", 0.85, True),
    "follow-up": (None, 0.70, False),
    "other": (None, 0.0, False),
}
# Forward-only status order; backwards transitions are never auto-applied.
STATUS_ORDER = {
    "draft": 0, "pending-approval": 1, "ready-to-submit": 1, "waiting-for-user": 1,
    "submission-unknown": 2, "applied": 2, "acknowledged": 3,
    "shortlisted": 4, "interview": 5, "offer": 6, "rejected": 6,
    "no-response": 2, "withdrawn": 9, "expired": 9,
}
# Sender/domain allowlist: empty = no restriction configured; when set in
# central config (email.allowlist_domains) only those domains are processed.
ALLOWED_DOMAINS: list[str] = []

ASSESSMENT_LINK_HINTS: tuple[str, ...] = (
    "coding challenge",
    "hackerrank",
    "codesignal",
    "codility",
    "online assessment",
    "technical assessment",
    "online test",
    "take-home",
    "take home",
    "assessment link",
)


def classify_email(subject: str, sender: str, snippet: str = "") -> tuple[str, float]:
    text = f"{subject} {snippet}".lower()
    if any(k in text for k in (
        "job offer",
        "we are pleased to offer",
        "offer of employment",
        "conditional offer",
        "offer letter",
    )):
        return "offer", 0.92
    if any(k in text for k in ("interview", "invite you to interview", "interview invitation")):
        return "interview", 0.88
    if any(k in text for k in ASSESSMENT_LINK_HINTS):
        return "assessment", 0.85
    if any(k in text for k in (
        "unsuccessful",
        "not proceeding",
        "regret to inform",
        "not selected",
        "move forward with other candidates",
        "decided to proceed with other",
        "not the right fit",
    )):
        return "rejection", 0.88
    if any(k in text for k in ("shortlisted", "progressed to the next stage", "next stage")):
        return "shortlist", 0.84
    if any(k in text for k in ("thank you for applying", "application received", "we received your application")):
        return "acknowledgement", 0.86
    if any(k in text for k in ("following up", "additional information", "could you please provide")):
        return "follow-up", 0.75
    return "other", 0.5


def handle_interview_invite(db: Session, user, email: Email, body: str = "",
                            backend=None) -> dict:
    """Turn one synced interview invite into a calendar event for
    this user (services/calendar.py). Never raises and never breaks
    the sync: an unparseable invite or a calendar failure is recorded
    on the CalendarEvent row and returned honestly."""
    from .calendar import create_calendar_event_for_invite

    try:
        return create_calendar_event_for_invite(db, user, email, body or "", backend=backend)
    except Exception as exc:  # noqa: BLE001 — calendar must never break sync
        return {"created": False, "eventId": None, "status": "failed",
                "provider": "local", "reason": str(exc)[:300]}


def process_email(db: Session, user, gmail_id: str, subject: str, sender: str,
                  snippet: str = "", application_id: str | None = None,
                  body: str = "") -> Email:
    """Dedupe on gmail_id; classify; propose (never auto-apply Interview/
    Offer/Rejected without confirmation). Returns the stored Email row.

    ``body`` is the message text when the caller fetched it (the sync
    hook passes the full body for interview invites): an interview
    invite with a body is handed to the calendar flow after the row
    is stored, so the invite can become a calendar event with a
    reminder. A call without a body stores the email only — the
    calendar step runs when the body is fetched (sync hook or
    POST /api/v1/calendar/from-email/{email_id})."""
    existing = db.query(Email).filter(Email.user_id == user.id, Email.gmail_id == gmail_id).first()
    if existing:
        return existing
    if ALLOWED_DOMAINS:
        domain = (sender.split("@")[-1] if "@" in sender else "").lower()
        if domain not in ALLOWED_DOMAINS:
            raise HTTPException(status_code=403, detail="Sender domain not on allowlist")
    kind, confidence = classify_email(subject, sender, snippet)
    proposed, threshold, needs_confirm = KIND_MAP[kind]
    status_proposed = proposed if (proposed and confidence >= threshold) else None
    email = Email(id=str(uuid.uuid4()), user_id=user.id, gmail_id=gmail_id,
                  application_id=application_id, kind=kind, confidence=confidence,
                  subject=subject, sender=sender, received_at=datetime.now(UTC),
                  status_proposed=status_proposed, confirmed=False)
    db.add(email)
    db.flush()
    # Status transition only (acknowledgement/shortlist), only forward, only when matched.
    # This changes CRM status, never submits an application.
    if status_proposed and not needs_confirm and application_id:
        app = db.query(Application).filter(Application.id == application_id, Application.user_id == user.id).first()
        if app and STATUS_ORDER.get(status_proposed, 0) > STATUS_ORDER.get(app.status, 0):
            old = app.status
            app.status = status_proposed
            db.add(ApplicationEvent(id=str(uuid.uuid4()), application_id=app.id, user_id=user.id,
                                    event_type="email_received", from_status=old, to_status=status_proposed,
                                    actor="email-sync", details={"gmail_id": gmail_id, "kind": kind}))
            write_audit(db, actor="email-sync", action="email.transition_applied", entity_type="application",
                        entity_id=app.id, user_id=user.id, details={"kind": kind, "to": status_proposed})
    db.commit()
    db.refresh(email)
    if kind == "interview" and body:
        # Calendar flow (spec §16.8): the invite body carries the
        # date/time the snippet usually does not. Runs after the
        # commit, and never raises into the sync.
        handle_interview_invite(db, user, email, body)
    return email

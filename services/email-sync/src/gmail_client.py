"""Gmail connector — gmail.readonly + gmail.send scopes (docs/api/email-sync.md).

OAuth tokens live in the vault, never in code/logs/DB. Sync every 15 min
(via the API's background scheduler) + manual. Dedupe on gmail_id.
Interview/Offer/Rejected always need confirmation — enforced in the API
router, not here.

Sending is per-user: a message is sent only with the sending user's own
refresh token, and only when that user granted the gmail.send scope when
connecting (the API records the grant per user; a user who connected
with read-only consent must reconnect and allow sending). No shared
token is ever used to send.

Import note: this file lives in ``services/email-sync/`` (hyphenated
directory), so it is NOT an importable Python package — ``services.
email_sync`` does not exist. The API router loads it by file path
(importlib) and injects ``process_email``; this module must never import
the router itself (that was the old circular/broken import: the router
imported a non-existent ``services.email_sync`` package while this file
imported ``src.routers.email``, a path that only resolves by accident of
``sys.path``). All Google libraries are imported lazily inside functions
so loading this module needs no Google libs and no network.
"""
from __future__ import annotations

import logging
import os
import urllib.parse
import urllib.request
from datetime import UTC, datetime

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/gmail.send"]
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
# Google Calendar scope for the per-user calendar OAuth (routers/
# calendar.py): a separate consent from Gmail — granting Gmail access
# never grants calendar access, and vice versa.
CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URI = "https://oauth2.googleapis.com/revoke"


def _vault_secret(name: str) -> str | None:
    """Best-effort vault read (API's vault when on the path), else env.

    The vault's own lookup already falls back to ``CIOS_SECRET_<NAME>``
    env vars, so this is just the env fallback for standalone use.
    """
    try:
        from src.core.vault import get_secret  # type: ignore

        value = get_secret(name)
        if value:
            return value
    except Exception as exc:  # noqa: BLE001 — keyring/vault read is best-effort; env fallback follows
        log.debug("email_sync.vault_read_failed error=%s", type(exc).__name__)
    return os.environ.get(f"CIOS_SECRET_{name.upper()}") or None


def _resolve_credential(name: str, env_name: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    return os.environ.get(env_name) or _vault_secret(name) or ""


def get_gmail_service(refresh_token: str | None = None, client_id: str | None = None,
                      client_secret: str | None = None):
    """Build the Gmail API client from the vault OAuth token.

    Raises RuntimeError when no Gmail OAuth token is connected — the user
    must connect Gmail via the OAuth flow first. Never use the user's
    real Gmail without that connection. Tokens are never logged.
    """
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    token = refresh_token or _vault_secret("gmail_oauth_refresh_token")
    if not token:
        raise RuntimeError("Gmail is not connected — no OAuth token in the vault")
    creds = Credentials(token=None, refresh_token=token,
                        client_id=_resolve_credential("gmail_client_id", "CIOS_GMAIL_CLIENT_ID", client_id),
                        client_secret=_resolve_credential("gmail_client_secret",
                                                          "CIOS_SECRET_GMAIL_CLIENT_SECRET", client_secret),
                        token_uri=GOOGLE_TOKEN_URI, scopes=SCOPES)
    return build("gmail", "v1", credentials=creds)


def build_oauth_flow(client_id: str, client_secret: str, redirect_uri: str, scopes=None):
    """Google OAuth consent flow (gmail.readonly, offline access so a
    refresh token is issued). No network call — just builds the flow.
    ``scopes`` overrides the Gmail scopes (the calendar OAuth flow
    passes CALENDAR_SCOPES); the Gmail flow passes nothing."""
    from google_auth_oauthlib.flow import Flow

    return Flow.from_client_config(
        {"web": {"client_id": client_id, "client_secret": client_secret,
                 "auth_uri": GOOGLE_AUTH_URI, "token_uri": GOOGLE_TOKEN_URI}},
        scopes=list(scopes) if scopes else SCOPES, redirect_uri=redirect_uri)


def exchange_code_for_refresh_token(flow, code: str) -> str:
    """Exchange an OAuth authorization code for a refresh token.

    Returns the refresh token only (the caller stores it in the vault
    and must never log or return it). Raises ValueError when Google
    issues no refresh token — e.g. the user already consented without
    offline access; re-consent with prompt=consent is required then.
    """
    flow.fetch_token(code=code)
    refresh_token = getattr(flow.credentials, "refresh_token", None)
    if not refresh_token:
        raise ValueError("Google did not issue a refresh token for this consent — "
                         "disconnect Gmail and reconnect, granting offline access")
    return refresh_token


def revoke_refresh_token(refresh_token: str) -> bool:
    """Revoke a refresh token at Google. Best-effort: returns False
    (never raises) when Google is unreachable — the local vault copy
    is still cleared by the caller, so a failed revoke never blocks
    disconnect."""
    try:
        data = urllib.parse.urlencode({"token": refresh_token}).encode()
        req = urllib.request.Request(GOOGLE_REVOKE_URI, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except OSError:  # network/revoke failure: report failure, never block disconnect
        return False


def build_message(to: str, subject: str, body: str) -> dict:
    """One plain-text message as Gmail expects it: a base64url-encoded
    RFC 2822 message in ``{"raw": ...}``. No HTML, no attachments."""
    import base64
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return {"raw": raw}


def send_message(service, to: str, subject: str, body: str) -> str:
    """Send one message through an already-built Gmail service (the
    caller's own authenticated service). Returns the Gmail message id.
    Raises whatever the Gmail API raises — callers map failures to
    honest send outcomes, never a claimed send."""
    result = service.users().messages().send(
        userId="me", body=build_message(to, subject, body)).execute()
    return result.get("id", "")


def send_gmail_email(refresh_token: str, to: str, subject: str, body: str,
                     client_id: str | None = None, client_secret: str | None = None) -> str:
    """Send one message with one user's own refresh token. The token
    must have been granted the gmail.send scope — a read-only grant
    fails at Google with a 403, which the caller reports honestly."""
    service = get_gmail_service(refresh_token=refresh_token,
                                client_id=client_id, client_secret=client_secret)
    return send_message(service, to, subject, body)


def extract_text_body(full_message: dict) -> str:
    """Plain-text body of a Gmail message fetched with format="full":
    walks the MIME parts for text/plain (base64url), falls back to
    the HTML part with tags stripped, else the snippet. Returns ""
    when nothing readable is present — the caller records that
    honestly instead of inventing a body."""
    import base64
    import html as _html
    import re as _re

    def _decode(part: dict) -> str:
        data = (part.get("body") or {}).get("data") or ""
        if not data:
            return ""
        try:
            return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        except ValueError:  # bad base64: undecodable part
            return ""

    payload = full_message.get("payload") or {}
    parts: list[dict] = []
    stack = [payload]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        parts.append(node)
        stack.extend(node.get("parts") or [])
    for part in parts:
        if part.get("mimeType") == "text/plain":
            text = _decode(part)
            if text.strip():
                return text
    for part in parts:
        if part.get("mimeType") == "text/html":
            text = _decode(part)
            if text.strip():
                return _html.unescape(_re.sub(r"<[^>]+>", " ", text))
    return full_message.get("snippet") or ""


def sync_gmail_for_user(db, user, process_email=None, service=None,
                        refresh_token: str | None = None, on_interview=None) -> dict:
    """Fetch messages since last sync, classify, store via ``process_email``
    (dedupe + mapping, injected by the API router — this module never
    imports the router). Returns the EmailSyncResult dict.

    ``service`` is injectable for tests (a fake Gmail service); when
    omitted the real Gmail API client is built from the vault token.

    ``on_interview`` (injected by the API router) is called for every
    interview-kind message with the full message body, so the invite
    can become a calendar event (spec §16.8). It receives
    ``(db, user, email_row, body_text)`` and returns an outcome dict;
    a failing hook never breaks the sync, and its counts are reported
    in the result (``calendarEventsCreated`` /
    ``calendarInvitesUnparsed``) instead of being silently dropped.
    """
    if process_email is None:
        # Fallback for standalone use only: resolves when apps/api/src
        # is on sys.path. The router always injects process_email.
        try:
            from src.routers.email import process_email as _process_email  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "process_email must be injected by the API router — "
                "services/email-sync is not an importable package") from exc
        process_email = _process_email
    if service is None:
        service = get_gmail_service(refresh_token=refresh_token)
    result = service.users().messages().list(userId="me", maxResults=50).execute()
    messages = result.get("messages", [])
    processed = proposed = awaiting = 0
    calendar_created = calendar_unparsed = 0
    for msg in messages:
        full = service.users().messages().get(userId="me", id=msg["id"], format="metadata").execute()
        headers = {h["name"].lower(): h["value"] for h in full.get("payload", {}).get("headers", [])}
        email = process_email(db, user, gmail_id=msg["id"], subject=headers.get("subject", ""),
                              sender=headers.get("from", ""), snippet=full.get("snippet", ""))
        processed += 1
        if email.status_proposed:
            proposed += 1
            # A dismissed or already-confirmed proposal is not awaiting
            # anything — a re-sync that re-sees the same message (dedupe
            # returns the stored row) must not count it again (QA round 5).
            if email.kind in ("interview", "offer", "rejection") and not email.dismissed and not email.confirmed:
                awaiting += 1
        # Interview invites -> calendar (spec §16.8): the metadata
        # fetch has no body, so fetch the full message for the date
        # and time. A body that cannot be fetched is passed as "" —
        # the handler records the invite as unparsed instead of
        # inventing a time. A failing hook never breaks the sync.
        if email.kind == "interview" and on_interview is not None:
            try:
                full_msg = service.users().messages().get(
                    userId="me", id=msg["id"], format="full").execute()
                body_text = extract_text_body(full_msg)
            except Exception as exc:  # noqa: BLE001 — unreadable body, not a sync failure
                log.debug("email_sync.calendar_body_unreadable error=%s", type(exc).__name__)
                body_text = ""
            try:
                outcome = on_interview(db, user, email, body_text) or {}
            except Exception as exc:  # noqa: BLE001 — calendar must never break sync
                log.warning("email_sync.interview_hook_failed error=%s", type(exc).__name__)
                outcome = {}
            if outcome.get("created") and outcome.get("status") == "created":
                calendar_created += 1
            elif outcome.get("status") == "unparsed":
                calendar_unparsed += 1
    return {"syncedAt": datetime.now(UTC), "emailsProcessed": processed,
            "updatesProposed": proposed, "updatesAwaitingConfirmation": awaiting,
            "calendarEventsCreated": calendar_created,
            "calendarInvitesUnparsed": calendar_unparsed}

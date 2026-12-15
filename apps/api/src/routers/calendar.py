"""Calendar endpoints (spec §16.8): interview invites from Gmail ->
calendar, with reminders.

Per-user only: the Google Calendar connection is the signed-in user's
own OAuth (scope ``calendar.events``, token in their vault — never a
shared or owner calendar), and the MCP path uses that user's own /
enabled calendar server. Events are listed from this user's
CalendarEvent rows; nothing here reads or writes another user's rows.
"""
from __future__ import annotations

import os
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.database import get_db
from ..core.security import get_current_user
from ..core.vault import (
    calendar_secret_name,
    delete_secret,
    get_secret,
    gmail_secret_name,
    has_secret,
    set_secret,
)
from ..models.models import CalendarEvent, Email
from ..schemas import CalendarEventOut, CalendarStatusOut
from ..services.calendar import (
    CALENDAR_EVENTS_SCOPE,
    calendar_status,
    push_calendar_event,
    set_google_calendar_consented,
)
from ..services.gmail_sync import (
    _consume_oauth_state,
    _google_client_credentials,
    _load_gmail_client,
    _register_oauth_state,
    handle_interview_invite,
)

router = APIRouter(tags=["Calendar"])


def _event_out(row: CalendarEvent) -> CalendarEventOut:
    return CalendarEventOut(
        id=row.id, interviewId=row.interview_id, provider=row.provider,
        externalEventId=row.external_event_id, title=row.title,
        startsAt=row.starts_at, endsAt=row.ends_at, location=row.location,
        description=row.description, reminderMinutes=row.reminder_minutes or 30,
        status=row.status or "created", parseNote=row.parse_note,
        sourceGmailId=row.source_gmail_id, createdAt=row.created_at)


@router.get("/api/v1/calendar/status", response_model=CalendarStatusOut)
def get_calendar_status(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """This user's calendar state: their own Google Calendar OAuth,
    their MCP calendar server, and the default reminder."""
    return CalendarStatusOut(**calendar_status(db, str(user.id)))


@router.get("/api/v1/calendar/events", response_model=list[CalendarEventOut])
def list_calendar_events(limit: int = Query(default=50, ge=1, le=200),
                         db: Session = Depends(get_db), user=Depends(get_current_user)):
    """This user's calendar events, soonest first (rows without a
    time — unparseable invites — last). The Interviews page renders
    these, including the honest note on rows that could not be parsed."""
    rows = (db.query(CalendarEvent).filter(CalendarEvent.user_id == user.id)
            .order_by(CalendarEvent.starts_at.is_(None),
                      CalendarEvent.starts_at.asc(),
                      CalendarEvent.created_at.desc())
            .limit(limit).all())
    return [_event_out(r) for r in rows]


@router.post("/api/v1/calendar/from-email/{email_id}")
def create_from_email(email_id: uuid.UUID, db: Session = Depends(get_db),
                      user=Depends(get_current_user)):
    """Re-attempt the calendar step for one stored interview email:
    re-fetch the message body from this user's Gmail and run the
    invite flow. Used for invites that arrived before a calendar was
    connected, or that could not be parsed on the first sync. Dedupe
    applies — an invite that already has an event is not duplicated."""
    email = db.query(Email).filter(Email.id == str(email_id), Email.user_id == user.id).first()
    if not email:
        raise HTTPException(status_code=404, detail="Email not found")
    if email.kind != "interview":
        raise HTTPException(status_code=422, detail="Only interview invites can be added to the calendar")
    if (email.provider or "gmail") != "gmail":
        outcome = handle_interview_invite(db, user, email, email.subject or "")
        return {"emailId": email.id, **outcome}
    if not has_secret(gmail_secret_name(str(user.id))):
        raise HTTPException(status_code=409, detail="Gmail is not connected — connect Gmail first")
    try:
        client = _load_gmail_client()
        full = client.get_gmail_service(
            refresh_token=get_secret(gmail_secret_name(str(user.id)))).users().messages().get(
            userId="me", id=email.gmail_id, format="full").execute()
        body = client.extract_text_body(full)
    except ImportError as exc:
        raise HTTPException(status_code=502, detail="Gmail service could not be loaded") from exc
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Could not read the invite from Gmail: {exc}") from exc
    outcome = handle_interview_invite(db, user, email, body)
    return {"emailId": email.id, **outcome}


@router.post("/api/v1/calendar/events/{event_id}/push")
def push_event(event_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Push a stored local/failed event to this user's connected
    calendar. Idempotent: an event already on a calendar is not
    pushed twice; an unparsed invite has no time to push."""
    event = db.query(CalendarEvent).filter(CalendarEvent.id == str(event_id),
                                           CalendarEvent.user_id == user.id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Calendar event not found")
    try:
        outcome = push_calendar_event(db, user, event)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if outcome["status"] == "failed":
        raise HTTPException(status_code=502, detail=outcome["reason"] or "Calendar create failed")
    if not outcome["created"] and outcome["status"] == "unparsed":
        raise HTTPException(status_code=409, detail=outcome["reason"])
    if not outcome["created"] and outcome["reason"] == "No calendar is connected yet":
        raise HTTPException(status_code=409, detail="No calendar is connected yet — connect Google Calendar in Settings → Gmail → Calendar first")
    return {"eventId": event.id, **outcome}


# --- Per-user Google Calendar OAuth (calendar.events scope only) ---


def _calendar_redirect_uri(request: Request) -> str:
    override = os.environ.get("CIOS_CALENDAR_REDIRECT_URI")
    if override:
        return override
    return str(request.base_url).rstrip("/") + "/api/v1/calendar/oauth/callback"


@router.get("/api/v1/calendar/oauth/connect")
def calendar_oauth_connect(request: Request, user=Depends(get_current_user),
                           format: str | None = None):
    """Start Google OAuth for Calendar (calendar.events scope only,
    offline access so a refresh token is issued). Same pattern as the
    Gmail connect: ``?format=json`` returns the consent URL for the
    UI; a plain visit redirects straight to Google. The user signs in
    to THEIR OWN Google account — the token belongs to them alone."""
    client_id, client_secret = _google_client_credentials()
    client = _load_gmail_client()
    flow = client.build_oauth_flow(client_id, client_secret, _calendar_redirect_uri(request),
                                   scopes=[CALENDAR_EVENTS_SCOPE])
    state = _register_oauth_state(str(user.id))
    auth_url, _ = flow.authorization_url(access_type="offline", include_granted_scopes="true",
                                         prompt="consent", state=state)
    if format == "json":
        return {"authUrl": auth_url}
    return RedirectResponse(url=auth_url, status_code=307)


@router.get("/api/v1/calendar/oauth/callback")
def calendar_oauth_callback(request: Request, code: str | None = None, state: str | None = None,
                            error: str | None = None, db: Session = Depends(get_db)):
    """Google redirects here after Calendar consent. Exchanges the
    code for a refresh token and stores it in the vault under this
    user's own calendar name — never logged, never returned. The
    Gmail token (if any) is untouched: Calendar consent is separate."""
    if error:
        raise HTTPException(status_code=400, detail=f"Google OAuth failed: {error}")
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing OAuth code or state — restart Calendar connect")
    user_id = _consume_oauth_state(state)
    if not user_id:
        raise HTTPException(status_code=400,
                            detail="Invalid or expired OAuth state — restart Calendar connect")
    client_id, client_secret = _google_client_credentials()
    client = _load_gmail_client()
    flow = client.build_oauth_flow(client_id, client_secret, _calendar_redirect_uri(request),
                                   scopes=[CALENDAR_EVENTS_SCOPE])
    try:
        refresh_token = client.exchange_code_for_refresh_token(flow, code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, RuntimeError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Could not exchange the Google authorization code") from exc
    set_secret(calendar_secret_name(user_id), refresh_token)
    set_google_calendar_consented(db, user_id, True)
    db.commit()
    write_audit(db, actor=f"user:{user_id}", action="calendar.connected", entity_type="user",
                entity_id=user_id, user_id=user_id, details={})
    db.commit()
    web_app_url = os.environ.get("CIOS_WEB_APP_URL", "").rstrip("/")
    if web_app_url:
        return RedirectResponse(url=f"{web_app_url}/settings/gmail?calendar=connected",
                                status_code=303)
    return {"connected": True}


@router.post("/api/v1/calendar/oauth/disconnect")
def calendar_oauth_disconnect(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Disconnect this user's Google Calendar: revoke their calendar
    refresh token at Google (best-effort) and clear only their vault
    entry. Stored local events stay visible in Interviews; they can
    be pushed again after reconnecting."""
    token = get_secret(calendar_secret_name(str(user.id)))
    if token:
        try:
            _load_gmail_client().revoke_refresh_token(token)
        except (OSError, RuntimeError):  # revoke is best-effort
            pass
    delete_secret(calendar_secret_name(str(user.id)))
    set_google_calendar_consented(db, str(user.id), False)
    write_audit(db, actor=f"user:{user.id}", action="calendar.disconnected", entity_type="user",
                entity_id=user.id, user_id=user.id, details={})
    db.commit()
    return {"connected": False}

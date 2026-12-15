"""Email endpoints only (Gmail connector, gmail.readonly + gmail.send).

The Gmail implementation lives in ``services/gmail_sync.py`` (design
§8); this router keeps only the endpoint functions plus the router and
request/response models. Gmail consent is per-user — see that module's
docstring. Sending is per-user too: a message goes out only from the
sending user's own Gmail, and only when that user granted the
gmail.send scope when connecting.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import uuid
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.config import settings
from ..core.database import get_db
from ..core.event_bus import publish
from ..core.redaction import redact_dict, redact_text, scrubbing_secret
from ..core.security import get_current_user
from ..core.state_store import get_state_store
from ..core.vault import (
    delete_secret,
    email_secondary_secret_name,
    get_secret,
    gmail_secret_name,
    has_secret,
    set_secret,
)
from ..models.models import (
    Application,
    ApplicationEvent,
    CalendarEvent,
    Email,
    EmailAccount,
    Interview,
    Job,
    Offer,
)
from ..schemas import (
    EmailAccountOut,
    EmailAccountsResponse,
    EmailSyncResult,
    EmailUpdateOut,
    ImapConnectRequest,
    ImapTestOut,
    OutlookConnectOut,
)
from ..services.email_sync import (
    EmailAuthError,
    EmailConnectorError,
    EmailNotConfiguredError,
    ImapConnector,
    ImapSecurityError,
    sync_email_account_record,
    validate_imap_endpoint,
)
from ..services.gmail_sync import (
    GMAIL_SEND_SCOPE,
    _consume_oauth_state,
    _gmail_redirect_uri,
    _google_client_credentials,
    _load_gmail_client,
    _register_oauth_state,
    classify_email,  # noqa: F401  (re-exported: tests import it from here)
    gmail_send_consented,
    handle_interview_invite,
    process_email,
    send_gmail_message,
    set_gmail_send_consented,
)

router = APIRouter(tags=["Email"])

_OUTLOOK_STATE_PREFIX = "oauth:outlook:"
_OUTLOOK_STATE_TTL_SECONDS = 600
_OUTLOOK_SCOPES = "offline_access Mail.Read User.Read"
_OUTLOOK_TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _register_outlook_oauth_state(user_id: str) -> str:
    state = secrets.token_urlsafe(32)
    get_state_store().set(
        f"{_OUTLOOK_STATE_PREFIX}{state}", user_id, ttl_seconds=_OUTLOOK_STATE_TTL_SECONDS
    )
    return state


def _consume_outlook_oauth_state(state: str) -> str | None:
    user_id = get_state_store().consume_once(f"{_OUTLOOK_STATE_PREFIX}{state}")
    return user_id if isinstance(user_id, str) else None


def _outlook_tenant() -> str:
    tenant = (os.environ.get("CIOS_OUTLOOK_TENANT") or settings.outlook_tenant or "common").strip()
    if not tenant or ".." in tenant or not _OUTLOOK_TENANT_RE.fullmatch(tenant):
        raise HTTPException(status_code=400, detail="Invalid Outlook tenant configuration")
    return tenant


def _outlook_client_credentials() -> tuple[str, str]:
    client_id = (os.environ.get("CIOS_OUTLOOK_CLIENT_ID") or settings.outlook_client_id or "").strip()
    client_secret = (
        get_secret("outlook_client_secret")
        or os.environ.get("CIOS_OUTLOOK_CLIENT_SECRET")
        or ""
    ).strip()
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=400,
            detail="Outlook OAuth is not configured — set CIOS_OUTLOOK_CLIENT_ID and CIOS_OUTLOOK_CLIENT_SECRET.",
        )
    return client_id, client_secret


def _outlook_redirect_uri(request: Request) -> str:
    override = os.environ.get("CIOS_OUTLOOK_REDIRECT_URI")
    if override:
        return override
    return str(request.base_url).rstrip("/") + "/api/v1/email/outlook/oauth/callback"


def _extract_imap_password(raw_secret: str | None) -> str:
    if not raw_secret:
        return ""
    try:
        parsed = json.loads(raw_secret)
        if isinstance(parsed, dict) and parsed.get("password"):
            return str(parsed["password"])
    except ValueError:
        pass
    return raw_secret


def _account_to_out(account: EmailAccount) -> EmailAccountOut:
    safe_error = redact_text(account.last_error) if account.last_error else None
    return EmailAccountOut(
        id=str(account.id),
        provider=account.provider,
        email=account.email_address,
        imapHost=account.imap_host,
        imapPort=account.imap_port,
        useSsl=bool(account.use_ssl),
        mailbox=account.mailbox or "INBOX",
        status=account.status,
        enabled=bool(account.enabled),
        isConnected=account.status == "connected",
        needsReconnect=account.status == "reconnect_required",
        lastSynced=account.last_sync_at,
        error=safe_error,
    )


@router.post("/api/v1/email/sync", response_model=EmailSyncResult, status_code=202)
def sync_gmail(
    account_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Manual email sync across Gmail and connected secondary accounts (Outlook/IMAP).

    When ``account_id`` is specified, only that user-owned ``EmailAccount`` is
    synced. Otherwise, runs primary Gmail sync (if connected) plus all enabled,
    non-disconnected secondary ``EmailAccount`` rows for the user.
    """
    uid = str(user.id)
    if account_id is not None:
        account = (
            db.query(EmailAccount)
            .filter(EmailAccount.id == account_id, EmailAccount.user_id == uid)
            .first()
        )
        if not account:
            raise HTTPException(status_code=404, detail="Email account not found")
        acc_res = sync_email_account_record(db, user, account)
        errors: list[str] = []
        accounts_synced = 0
        if acc_res.get("error"):
            errors.append(redact_text(str(acc_res["error"])))
        elif not acc_res.get("skipped"):
            accounts_synced = 1
            publish(
                "email.synced",
                {
                    "user_id": uid,
                    "account_id": str(account.id),
                    "provider": account.provider,
                    "processed": acc_res.get("emailsProcessed", 0),
                    "db": db,
                },
            )
        return EmailSyncResult(
            syncedAt=datetime.now(UTC),
            emailsProcessed=int(acc_res.get("emailsProcessed") or 0),
            updatesProposed=int(acc_res.get("updatesProposed") or 0),
            updatesAwaitingConfirmation=int(acc_res.get("updatesAwaitingConfirmation") or 0),
            accountsSynced=accounts_synced,
            errors=errors,
        )

    has_gmail = has_secret(gmail_secret_name(uid))
    accounts = (
        db.query(EmailAccount)
        .filter(
            EmailAccount.user_id == uid,
            EmailAccount.enabled.is_(True),
            EmailAccount.status != "disconnected",
        )
        .order_by(EmailAccount.created_at.asc(), EmailAccount.id.asc())
        .all()
    )
    if not has_gmail and not accounts:
        raise HTTPException(
            status_code=409,
            detail="Gmail is not connected — connect Gmail first "
                   "(GET /api/v1/email/oauth/connect). No sync ran and no emails were processed.",
        )

    synced_at = datetime.now(UTC)
    emails_processed = 0
    updates_proposed = 0
    updates_awaiting = 0
    cal_created = 0
    cal_unparsed = 0
    accounts_synced = 0
    errors = []

    if has_gmail:
        try:
            client = _load_gmail_client()
            gmail_result = client.sync_gmail_for_user(
                db,
                user,
                process_email=process_email,
                refresh_token=get_secret(gmail_secret_name(uid)),
                on_interview=handle_interview_invite,
            )
            # Publish-only in wave 1 (design §6.2): sync writes no audit row,
            # so no subscriber may invent one.
            publish(
                "email.synced",
                {
                    "user_id": uid,
                    "processed": gmail_result["emailsProcessed"],
                    "db": db,
                },
            )
            synced_at = gmail_result.get("syncedAt") or synced_at
            emails_processed += int(gmail_result.get("emailsProcessed") or 0)
            updates_proposed += int(gmail_result.get("updatesProposed") or 0)
            updates_awaiting += int(gmail_result.get("updatesAwaitingConfirmation") or 0)
            cal_created += int(gmail_result.get("calendarEventsCreated") or 0)
            cal_unparsed += int(gmail_result.get("calendarInvitesUnparsed") or 0)
            accounts_synced += 1
        except RuntimeError as exc:
            if not accounts:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            errors.append(redact_text(str(exc)))
        except ImportError as exc:
            if not accounts:
                raise HTTPException(
                    status_code=502, detail="Gmail sync service could not be loaded"
                ) from exc
            errors.append("Gmail sync service could not be loaded")

    for account in accounts:
        if account.provider == "gmail" and has_gmail:
            continue
        acc_res = sync_email_account_record(db, user, account)
        if acc_res.get("error"):
            errors.append(redact_text(str(acc_res["error"])))
        elif not acc_res.get("skipped"):
            accounts_synced += 1
            emails_processed += int(acc_res.get("emailsProcessed") or 0)
            updates_proposed += int(acc_res.get("updatesProposed") or 0)
            updates_awaiting += int(acc_res.get("updatesAwaitingConfirmation") or 0)
            publish(
                "email.synced",
                {
                    "user_id": uid,
                    "account_id": str(account.id),
                    "provider": account.provider,
                    "processed": acc_res.get("emailsProcessed", 0),
                    "db": db,
                },
            )

    return EmailSyncResult(
        syncedAt=synced_at,
        emailsProcessed=emails_processed,
        updatesProposed=updates_proposed,
        updatesAwaitingConfirmation=updates_awaiting,
        calendarEventsCreated=cal_created,
        calendarInvitesUnparsed=cal_unparsed,
        accountsSynced=accounts_synced,
        errors=errors,
    )


@router.get("/api/v1/email/accounts", response_model=EmailAccountsResponse)
def list_email_accounts(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """List the calling user's connected/configured email accounts (no secrets)."""
    rows = (
        db.query(EmailAccount)
        .filter(EmailAccount.user_id == str(user.id))
        .order_by(EmailAccount.created_at.desc(), EmailAccount.id.asc())
        .all()
    )
    return EmailAccountsResponse(items=[_account_to_out(r) for r in rows])


@router.delete("/api/v1/email/accounts/{account_id}")
def delete_email_account(
    account_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Delete a user-owned EmailAccount and remove its vault credential.

    Synced Email rows remain as historical records with ``account_id`` set to NULL.
    """
    uid = str(user.id)
    account = (
        db.query(EmailAccount)
        .filter(EmailAccount.id == account_id, EmailAccount.user_id == uid)
        .first()
    )
    if not account:
        raise HTTPException(status_code=404, detail="Email account not found")
    provider = account.provider
    email_addr = account.email_address
    secret_key = account.vault_secret_key
    if secret_key:
        delete_secret(secret_key)
    db.query(Email).filter(
        Email.user_id == uid, Email.account_id == str(account.id)
    ).update({"account_id": None}, synchronize_session=False)
    db.delete(account)
    write_audit(
        db,
        actor=f"user:{uid}",
        action="email.account_deleted",
        entity_type="email_account",
        entity_id=account_id,
        user_id=uid,
        details=redact_dict({"provider": provider, "email": email_addr}),
    )
    db.commit()
    return {"deleted": True, "id": account_id}


@router.get("/api/v1/email/outlook/oauth/connect", response_model=OutlookConnectOut)
def outlook_oauth_connect(request: Request, user=Depends(get_current_user)):
    """Return Microsoft v2.0 OAuth authorize URL bound to a single-use StateStore nonce."""
    client_id, _client_secret = _outlook_client_credentials()
    tenant = _outlook_tenant()
    state = _register_outlook_oauth_state(str(user.id))
    params = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": _outlook_redirect_uri(request),
            "response_mode": "query",
            "scope": _OUTLOOK_SCOPES,
            "state": state,
            "prompt": "select_account",
        }
    )
    auth_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?{params}"
    return OutlookConnectOut(authUrl=auth_url)


@router.get("/api/v1/email/outlook/oauth/callback")
def outlook_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    db: Session = Depends(get_db),
):
    """Handle Microsoft OAuth callback, verify single-use state, store tokens in vault."""
    if error:
        msg = redact_text(f"Outlook OAuth failed: {error_description or error}")
        raise HTTPException(status_code=400, detail=msg)
    if not code or not state:
        raise HTTPException(
            status_code=400, detail="Missing OAuth code or state — restart Outlook connect"
        )
    user_id = _consume_outlook_oauth_state(state)
    if not user_id:
        raise HTTPException(
            status_code=400,
            detail="Invalid or expired OAuth state — restart Outlook connect",
        )

    client_id, client_secret = _outlook_client_credentials()
    tenant = _outlook_tenant()
    token_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    redirect_uri = _outlook_redirect_uri(request)

    with ExitStack() as stack:
        stack.enter_context(scrubbing_secret(client_secret))
        stack.enter_context(scrubbing_secret(code))
        try:
            with httpx.Client(timeout=15.0) as http_client:
                token_resp = http_client.post(
                    token_url,
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "code": code,
                        "redirect_uri": redirect_uri,
                        "grant_type": "authorization_code",
                        "scope": _OUTLOOK_SCOPES,
                    },
                )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=redact_text(f"Could not exchange Outlook authorization code: {exc}"),
            ) from exc

        if token_resp.status_code >= 400:
            status_out = 400 if token_resp.status_code < 500 else 502
            raise HTTPException(
                status_code=status_out,
                detail="Could not exchange the Outlook authorization code",
            )
        try:
            token_payload = token_resp.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=502, detail="Outlook token endpoint returned invalid JSON"
            ) from exc

        access_token = str(token_payload.get("access_token") or "")
        refresh_token = str(token_payload.get("refresh_token") or "")
        if not access_token:
            raise HTTPException(
                status_code=502, detail="Outlook token response missing access_token"
            )
        stack.enter_context(scrubbing_secret(access_token))
        if refresh_token:
            stack.enter_context(scrubbing_secret(refresh_token))

        try:
            expires_in = int(token_payload.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires_in = 3600
        expires_at = (datetime.now(UTC) + timedelta(seconds=expires_in)).isoformat()
        token_type = str(token_payload.get("token_type") or "Bearer")

        try:
            with httpx.Client(timeout=15.0) as http_client:
                me_resp = http_client.get(
                    "https://graph.microsoft.com/v1.0/me",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Accept": "application/json",
                    },
                )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=redact_text(f"Could not fetch Outlook profile: {exc}"),
            ) from exc

        if me_resp.status_code >= 400:
            raise HTTPException(
                status_code=502, detail="Could not fetch Outlook user profile"
            )
        try:
            me_data = me_resp.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=502, detail="Outlook profile endpoint returned invalid JSON"
            ) from exc

        email_address = str(
            me_data.get("mail") or me_data.get("userPrincipalName") or ""
        ).strip().lower()
        if not email_address or "@" not in email_address:
            raise HTTPException(
                status_code=502, detail="Outlook profile did not include an email address"
            )

        existing = (
            db.query(EmailAccount)
            .filter(
                EmailAccount.user_id == user_id,
                EmailAccount.provider == "outlook",
                EmailAccount.email_address == email_address,
            )
            .first()
        )
        if existing:
            account_id = str(existing.id)
            secret_key = existing.vault_secret_key or email_secondary_secret_name(
                user_id, account_id
            )
            existing.status = "connected"
            existing.enabled = True
            existing.last_error = None
            existing.vault_secret_key = secret_key
        else:
            account_id = str(uuid.uuid4())
            secret_key = email_secondary_secret_name(user_id, account_id)
            db.add(
                EmailAccount(
                    id=account_id,
                    user_id=user_id,
                    provider="outlook",
                    email_address=email_address,
                    status="connected",
                    enabled=True,
                    vault_secret_key=secret_key,
                )
            )

        set_secret(
            secret_key,
            json.dumps(
                {
                    "access_token": access_token,
                    "refresh_token": refresh_token,
                    "expires_at": expires_at,
                    "token_type": token_type,
                    "tenant": tenant,
                }
            ),
        )
        write_audit(
            db,
            actor=f"user:{user_id}",
            action="email.outlook_connected",
            entity_type="email_account",
            entity_id=account_id,
            user_id=user_id,
            details=redact_dict({"provider": "outlook", "email": email_address}),
        )
        db.commit()

    web_app_url = os.environ.get("CIOS_WEB_APP_URL", "").rstrip("/")
    target = (
        f"{web_app_url}/settings/email?outlook=connected"
        if web_app_url
        else "/settings/email?outlook=connected"
    )
    return RedirectResponse(url=target, status_code=303)


@router.post("/api/v1/email/outlook/disconnect")
def outlook_oauth_disconnect(
    account_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Disconnect one or all Outlook accounts for the calling user and delete vault tokens."""
    uid = str(user.id)
    query = db.query(EmailAccount).filter(
        EmailAccount.user_id == uid, EmailAccount.provider == "outlook"
    )
    if account_id is not None:
        query = query.filter(EmailAccount.id == account_id)
    accounts = query.all()
    if account_id is not None and not accounts:
        raise HTTPException(status_code=404, detail="Outlook account not found")
    for acc in accounts:
        if acc.vault_secret_key:
            delete_secret(acc.vault_secret_key)
        acc.status = "disconnected"
        acc.enabled = False
        acc.last_error = None
    write_audit(
        db,
        actor=f"user:{uid}",
        action="email.outlook_disconnected",
        entity_type="email_account",
        entity_id=account_id or uid,
        user_id=uid,
        details=redact_dict({"count": len(accounts)}),
    )
    db.commit()
    return {"connected": False, "disconnected": len(accounts)}


@router.post("/api/v1/email/imap/connect", response_model=EmailAccountOut)
def connect_imap_account(
    body: ImapConnectRequest,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Validate TLS & SSRF safety, verify IMAP login, and store password in vault only."""
    # Validate endpoint BEFORE any socket or ImapConnector instantiation.
    try:
        normalized_host, valid_port = validate_imap_endpoint(
            body.host, body.port, use_ssl=body.useSsl
        )
    except (ImapSecurityError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    email_addr = (body.email or "").strip().lower()
    if not email_addr or "@" not in email_addr:
        raise HTTPException(status_code=422, detail="A valid email address is required")
    if not body.password:
        raise HTTPException(status_code=422, detail="IMAP password is required")
    mailbox = (body.mailbox or "INBOX").strip() or "INBOX"

    with scrubbing_secret(body.password):
        connector = ImapConnector(
            host=normalized_host,
            port=valid_port,
            username=email_addr,
            password=body.password,
            use_ssl=body.useSsl,
            mailbox=mailbox,
        )
        try:
            connector.health_check()
        except EmailAuthError as exc:
            raw_msg = str(exc)
            detail = (
                "IMAP authentication failed"
                if raw_msg == "IMAP authentication failed"
                else redact_text(f"IMAP authentication failed: {raw_msg}")
            )
            raise HTTPException(status_code=400, detail=detail) from exc
        except (ImapSecurityError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=redact_text(str(exc))) from exc
        except (EmailConnectorError, EmailNotConfiguredError) as exc:
            raise HTTPException(
                status_code=502,
                detail=redact_text(str(exc)) or "IMAP connection failed",
            ) from exc

        uid = str(user.id)
        existing = (
            db.query(EmailAccount)
            .filter(
                EmailAccount.user_id == uid,
                EmailAccount.provider == "imap",
                EmailAccount.email_address == email_addr,
            )
            .first()
        )
        if existing:
            account_id = str(existing.id)
            secret_key = existing.vault_secret_key or email_secondary_secret_name(
                uid, account_id
            )
            existing.imap_host = normalized_host
            existing.imap_port = valid_port
            existing.use_ssl = bool(body.useSsl)
            existing.mailbox = mailbox
            existing.status = "connected"
            existing.enabled = True
            existing.last_error = None
            existing.vault_secret_key = secret_key
            account = existing
        else:
            account_id = str(uuid.uuid4())
            secret_key = email_secondary_secret_name(uid, account_id)
            account = EmailAccount(
                id=account_id,
                user_id=uid,
                provider="imap",
                email_address=email_addr,
                imap_host=normalized_host,
                imap_port=valid_port,
                use_ssl=bool(body.useSsl),
                mailbox=mailbox,
                status="connected",
                enabled=True,
                vault_secret_key=secret_key,
            )
            db.add(account)

        set_secret(secret_key, body.password)
        write_audit(
            db,
            actor=f"user:{uid}",
            action="email.imap_connected",
            entity_type="email_account",
            entity_id=account_id,
            user_id=uid,
            details=redact_dict(
                {
                    "provider": "imap",
                    "email": email_addr,
                    "host": normalized_host,
                    "port": valid_port,
                    "mailbox": mailbox,
                }
            ),
        )
        db.commit()
        db.refresh(account)
        return _account_to_out(account)


@router.post("/api/v1/email/imap/{account_id}/test", response_model=ImapTestOut)
def test_imap_account(
    account_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Re-validate IMAP endpoint and test stored credentials for a user-owned account."""
    uid = str(user.id)
    account = (
        db.query(EmailAccount)
        .filter(
            EmailAccount.id == account_id,
            EmailAccount.user_id == uid,
            EmailAccount.provider == "imap",
        )
        .first()
    )
    if not account:
        raise HTTPException(status_code=404, detail="IMAP account not found")

    try:
        normalized_host, valid_port = validate_imap_endpoint(
            account.imap_host or "",
            account.imap_port or 993,
            use_ssl=bool(account.use_ssl),
        )
    except (ImapSecurityError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    raw_secret = get_secret(account.vault_secret_key) if account.vault_secret_key else None
    password = _extract_imap_password(raw_secret)
    if not password:
        account.status = "reconnect_required"
        account.last_error = "IMAP password missing from vault"
        db.commit()
        return ImapTestOut(ok=False, status="reconnect_required", error=account.last_error)

    with scrubbing_secret(password):
        connector = ImapConnector(
            host=normalized_host,
            port=valid_port,
            username=account.email_address,
            password=password,
            use_ssl=bool(account.use_ssl),
            mailbox=account.mailbox or "INBOX",
            account_id=str(account.id),
        )
        try:
            connector.health_check()
        except EmailAuthError as exc:
            safe_err = redact_text(str(exc))[:500] or "IMAP authentication failed"
            account.status = "reconnect_required"
            account.last_error = safe_err
            write_audit(
                db,
                actor=f"user:{uid}",
                action="email.imap_test_failed",
                entity_type="email_account",
                entity_id=str(account.id),
                user_id=uid,
                details=redact_dict({"status": "reconnect_required", "error": safe_err}),
            )
            db.commit()
            return ImapTestOut(ok=False, status="reconnect_required", error=safe_err)
        except (ImapSecurityError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=redact_text(str(exc))) from exc
        except (EmailConnectorError, EmailNotConfiguredError, Exception) as exc:  # noqa: BLE001
            import logging

            db.rollback()
            safe_err = redact_text(str(exc))[:500] or "IMAP connection failed"
            logging.getLogger(__name__).warning(
                "email.imap_test_error account_id=%s err=%s",
                str(account.id),
                type(exc).__name__,
            )
            account = db.merge(account)
            account.status = "error"
            account.last_error = safe_err
            db.commit()
            return ImapTestOut(ok=False, status="error", error=safe_err)

    account.status = "connected"
    account.last_error = None
    db.commit()
    return ImapTestOut(ok=True, status="connected", error=None)


@router.get("/api/v1/email/status")
def gmail_status(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Honest connection state for the UI: whether THIS user has
    connected Gmail OR any secondary Outlook/IMAP account, whether they
    granted Gmail send access, and the background sync interval."""
    uid = str(user.id)
    gmail_conn = has_secret(gmail_secret_name(uid))
    secondary_conn = (
        db.query(EmailAccount)
        .filter(
            EmailAccount.user_id == uid,
            EmailAccount.enabled.is_(True),
            EmailAccount.status == "connected",
        )
        .first()
        is not None
    )
    return {"connected": gmail_conn or secondary_conn,
            "gmailConnected": gmail_conn,
            "sendEnabled": gmail_send_consented(db, uid),
            "syncIntervalMinutes": settings.email_sync_interval_minutes}


@router.get("/api/v1/email/oauth/connect")
def gmail_oauth_connect(request: Request, user=Depends(get_current_user),
                        format: str | None = None):
    """Start Google OAuth: redirect to Google's consent screen
    (gmail.readonly + gmail.send scopes, offline access so a refresh
    token is issued). The callback stores the refresh token in the
    vault only, under this user's own vault name, and records whether
    the user granted send access. The one-time ``state`` binds the
    redirect to this user (CSRF protection).

    The frontend calls this with ``?format=json`` from an authenticated
    (Bearer) context and opens the returned ``authUrl`` in a new tab —
    a plain browser navigation cannot carry the Bearer token, so the
    JSON form is the real connect path for the UI. A direct browser
    visit (no ``format``) keeps the old behaviour: a 307 redirect
    straight to Google. Either way the user signs in to THEIR OWN
    Google account and consents for that account only."""
    client_id, client_secret = _google_client_credentials()
    client = _load_gmail_client()
    flow = client.build_oauth_flow(client_id, client_secret, _gmail_redirect_uri(request))
    state = _register_oauth_state(str(user.id))
    auth_url, _ = flow.authorization_url(access_type="offline", include_granted_scopes="true",
                                         prompt="consent", state=state)
    if format == "json":
        return {"authUrl": auth_url}
    return RedirectResponse(url=auth_url, status_code=307)


@router.get("/api/v1/email/oauth/callback")
def gmail_oauth_callback(request: Request, code: str | None = None, state: str | None = None,
                         error: str | None = None, db: Session = Depends(get_db)):
    """Google redirects here after consent. Exchanges the code for a
    refresh token and stores it in the vault via vault.set_secret,
    under THIS user's own vault name (``gmail_secret_name``) — the
    token belongs to the Google account that just consented, and to
    the CIOS user the OAuth ``state`` binds it to. The token is NEVER
    logged and NEVER returned in any API response.

    When ``CIOS_WEB_APP_URL`` is set (the web app's origin, e.g.
    http://localhost:5173 in dev), a successful connect redirects the
    browser back to Settings → Gmail so the user lands on a real page
    instead of raw JSON. Without it the JSON ``{"connected": true}``
    response is returned (API/test behaviour)."""
    if error:
        raise HTTPException(status_code=400, detail=f"Google OAuth failed: {error}")
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing OAuth code or state — restart Gmail connect")
    user_id = _consume_oauth_state(state)
    if not user_id:
        raise HTTPException(status_code=400,
                            detail="Invalid or expired OAuth state — restart Gmail connect")
    client_id, client_secret = _google_client_credentials()
    client = _load_gmail_client()
    flow = client.build_oauth_flow(client_id, client_secret, _gmail_redirect_uri(request))
    try:
        refresh_token = client.exchange_code_for_refresh_token(flow, code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, RuntimeError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Could not exchange the Google authorization code") from exc
    set_secret(gmail_secret_name(user_id), refresh_token)
    # Record what Google actually granted, per user: send access is a
    # separate consent. A user who granted read-only access must
    # reconnect and allow sending before anything is sent from their
    # account — the grant is never assumed from the requested scopes.
    # The credentials object may not expose scopes (e.g. a token
    # exchange that did not populate them); that means "not granted",
    # never a crash.
    try:
        granted = set(getattr(flow.credentials, "scopes", None) or [])
    except (AttributeError, TypeError, ValueError):  # no scopes readable means no send grant
        granted = set()
    set_gmail_send_consented(db, user_id, GMAIL_SEND_SCOPE in granted)
    db.commit()
    write_audit(db, actor=f"user:{user_id}", action="email.gmail_connected", entity_type="user",
                entity_id=user_id, user_id=user_id, details={})
    db.commit()
    web_app_url = os.environ.get("CIOS_WEB_APP_URL", "").rstrip("/")
    if web_app_url:
        return RedirectResponse(url=f"{web_app_url}/settings/gmail?gmail=connected", status_code=303)
    return {"connected": True}


@router.post("/api/v1/email/oauth/disconnect")
def gmail_oauth_disconnect(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Disconnect Gmail: revoke THIS user's refresh token at Google
    (best-effort — a failed revoke never blocks disconnect) and delete
    only this user's vault entry. Other users' Gmail connections are
    untouched."""
    token = get_secret(gmail_secret_name(str(user.id)))
    if token:
        try:
            _load_gmail_client().revoke_refresh_token(token)
        except (OSError, RuntimeError):  # revoke is best-effort
            pass
    delete_secret(gmail_secret_name(str(user.id)))
    set_gmail_send_consented(db, str(user.id), False)
    write_audit(db, actor=f"user:{user.id}", action="email.gmail_disconnected", entity_type="user",
                entity_id=user.id, user_id=user.id, details={})
    db.commit()
    return {"connected": False}


class SendEmailIn(BaseModel):
    to: str
    subject: str
    body: str


@router.post("/api/v1/email/send")
def send_email(body: SendEmailIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Send one message from the calling user's own Gmail account.

    Requires that user's own connected Gmail AND their gmail.send
    consent (granted at connect time). Without send consent this is a
    409 telling the user to reconnect and allow sending — never a
    silent failure, never another user's account."""
    to = (body.to or "").strip()
    subject = (body.subject or "").strip()
    text = body.body or ""
    if "@" not in to or not subject or not text.strip():
        raise HTTPException(status_code=422, detail="A recipient, subject and message are required")
    if len(subject) > 500 or len(text) > 100000:
        raise HTTPException(status_code=422, detail="Message is too long")
    if not has_secret(gmail_secret_name(str(user.id))):
        raise HTTPException(status_code=409, detail="Gmail is not connected — connect Gmail first")
    if not gmail_send_consented(db, str(user.id)):
        raise HTTPException(status_code=409, detail=(
            "Gmail sending is not allowed yet — disconnect Gmail and reconnect, "
            "allowing sending when Google asks"))
    try:
        message_id = send_gmail_message(db, str(user.id), to, subject, text)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ImportError as exc:
        raise HTTPException(status_code=502, detail="Gmail send service could not be loaded") from exc
    except (OSError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Gmail send failed: {exc}") from exc
    write_audit(db, actor=f"user:{user.id}", action="email.sent", entity_type="email",
                entity_id=message_id or "gmail-send", user_id=user.id,
                details={"to": to})
    db.commit()
    return {"sent": True, "messageId": message_id}


class ConfirmIn(BaseModel):
    confirm: bool
    applicationId: str | None = None
    status: str | None = None


@router.get("/api/v1/email/updates", response_model=list[EmailUpdateOut])
def list_email_updates(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Pending email updates: Interview/Offer/Rejected proposals that
    need the user's confirmation before the CRM status changes. This is
    the queue the Applications page renders with Confirm / Dismiss —
    without it there is no UI anywhere to confirm an update (QA round 4)."""
    rows = db.query(Email).filter(
        Email.user_id == user.id, Email.confirmed.is_(False),
        Email.dismissed.is_(False),
        Email.status_proposed.is_not(None),
        Email.kind.in_(("interview", "offer", "rejection")),
    ).order_by(Email.received_at.desc()).all()
    out = []
    for em in rows:
        job_title = job_company = None
        if em.application_id:
            app = db.query(Application).filter(Application.id == em.application_id).first()
            if app and app.job_id:
                job = db.query(Job).filter(Job.id == app.job_id).first()
                if job:
                    job_title, job_company = job.title, job.company
        out.append(EmailUpdateOut(id=em.id, provider=em.provider or "gmail", subject=em.subject,
                                  sender=em.sender, kind=em.kind,
                                  statusProposed=em.status_proposed, applicationId=em.application_id,
                                  jobTitle=job_title, jobCompany=job_company, receivedAt=em.received_at))
    return out


@router.post("/api/v1/email/updates/{email_id}/confirm")
def confirm_email_update(email_id: uuid.UUID, body: ConfirmIn, db: Session = Depends(get_db),
                         user=Depends(get_current_user)):
    email = db.query(Email).filter(Email.id == str(email_id), Email.user_id == user.id).first()
    if not email:
        raise HTTPException(status_code=404, detail="Email not found")
    if not body.confirm:
        # Dismissal (QA round 5): terminal. Setting confirmed=False alone
        # changed nothing — the row already had that value and the queue
        # lists confirmed=False rows, so a dismissed update was re-listed
        # forever. dismissed=True removes it from the queue (and from the
        # sync "awaiting confirmation" count) for good.
        if email.dismissed:
            raise HTTPException(status_code=409, detail="Email update already dismissed")
        if email.confirmed:
            raise HTTPException(status_code=409, detail="Email update already confirmed")
        email.dismissed = True
        write_audit(db, actor=f"user:{user.id}", action="email.update_dismissed", entity_type="email",
                    entity_id=email.id, user_id=user.id,
                    details={"kind": email.kind, "subject": email.subject})
        db.commit()
        return {"emailId": email.id, "confirmed": False, "dismissed": True, "status": email.status_proposed}
    if email.dismissed:
        raise HTTPException(status_code=409, detail="Email update was dismissed — it cannot be confirmed")
    if email.confirmed:
        raise HTTPException(status_code=409, detail="Email update already confirmed")
    if not body.applicationId or not body.status:
        raise HTTPException(status_code=422, detail="applicationId and status are required to confirm")
    if body.status == "applied":
        # Email evidence never submits an application: submitting goes
        # only through submit_application (POST /api/v1/applications/{id}/submit).
        raise HTTPException(status_code=422, detail="Email confirmation cannot mark an application applied — use the Submit endpoint")
    app = db.query(Application).filter(Application.id == body.applicationId, Application.user_id == user.id).first()
    if not app:
        raise HTTPException(status_code=404, detail="Application not found")
    old = app.status
    app.status = body.status
    email.confirmed = True
    email.application_id = app.id
    db.add(ApplicationEvent(id=str(uuid.uuid4()), application_id=app.id, user_id=user.id,
                            event_type="email_received", from_status=old, to_status=body.status,
                            actor="email-sync", details={"gmail_id": email.gmail_id, "kind": email.kind, "confirmed": True}))
    write_audit(db, actor=f"user:{user.id}", action="email.update_confirmed", entity_type="application",
                entity_id=app.id, user_id=user.id, details={"from": old, "to": body.status, "email_id": email.id})
    if body.status == "interview":
        interview = (
            db.query(Interview)
            .filter(Interview.user_id == user.id, Interview.application_id == app.id)
            .order_by(Interview.created_at.desc())
            .first()
        )
        if interview is None:
            interview = Interview(id=str(uuid.uuid4()), user_id=user.id, application_id=app.id)
            db.add(interview)
            db.flush()
        real_event = (
            db.query(CalendarEvent)
            .filter(
                CalendarEvent.user_id == user.id,
                (CalendarEvent.source_gmail_id == email.gmail_id)
                | (CalendarEvent.interview_id == interview.id)
                | (CalendarEvent.id == interview.calendar_event_id),
            )
            .first()
        )
        if real_event:
            interview.calendar_event_id = real_event.id
            real_event.interview_id = interview.id
        else:
            db.add(CalendarEvent(id=str(uuid.uuid4()), user_id=user.id, interview_id=interview.id,
                                 provider="local", title=f"Interview — {app.id}"))
    if body.status == "offer":
        db.add(Offer(id=str(uuid.uuid4()), user_id=user.id, application_id=app.id))
    db.commit()
    # Rejection learning lives in the applications plugin, which core may
    # not import (design §2.2 — plugins talk to core, never the reverse).
    # Publish instead: the plugin's subscriber records the pending
    # proposal, and never touches the Profile.
    #
    # Commit BEFORE publish here (the applications plugin publishes before
    # its commit): the subscriber commits its own row, so the email
    # confirmation above must already be durable — otherwise a failing
    # subscriber would roll back a confirmation the user was told succeeded.
    if body.status == "rejected":
        publish("application.status_changed", {"application_id": app.id, "job_id": app.job_id,
                                               "user_id": user.id, "from": old,
                                               "to": body.status, "db": db})
    return {"emailId": email.id, "confirmed": True, "status": body.status}

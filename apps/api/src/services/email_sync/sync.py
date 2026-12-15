"""Account-level email synchronization orchestration (Section 5.1)."""
from __future__ import annotations

import json
import logging
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from ...core.redaction import redact_text, scrubbing_secret
from ...core.vault import get_secret, gmail_secret_name, set_secret
from ...models.models import Email, EmailAccount
from .. import gmail_sync
from .base import (
    AuthToken,
    EmailAuthError,
    EmailConnector,
    EmailConnectorError,
    EmailNotConfiguredError,
)
from .gmail import GmailConnector
from .imap import ImapConnector
from .outlook import OutlookConnector
from .parser import process_raw_email
from .security import ImapSecurityError

log = logging.getLogger(__name__)


def _parse_outlook_secret(raw_secret: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_secret)
        if isinstance(parsed, dict):
            return dict(parsed)
    except ValueError:
        pass
    return {"refresh_token": raw_secret}


def _parse_imap_password(raw_secret: str) -> str:
    try:
        parsed = json.loads(raw_secret)
        if isinstance(parsed, dict) and parsed.get("password"):
            return str(parsed["password"])
    except ValueError:
        pass
    return raw_secret


def _build_connector_for_account(
    account: EmailAccount,
    user_id: str,
    raw_secret: str | None,
) -> EmailConnector:
    provider = (account.provider or "").lower()
    if provider == "outlook":
        if not raw_secret:
            raise EmailNotConfiguredError("Outlook credentials missing from vault")
        token_dict = _parse_outlook_secret(raw_secret)

        def _persist_refreshed(token: AuthToken) -> None:
            merged = dict(token_dict)
            merged["access_token"] = token.access_token
            if token.refresh_token:
                merged["refresh_token"] = token.refresh_token
            if isinstance(token.expires_at, datetime):
                merged["expires_at"] = token.expires_at.astimezone(UTC).isoformat()
            elif token.expires_at is not None:
                merged["expires_at"] = token.expires_at
            merged["token_type"] = token.token_type
            set_secret(account.vault_secret_key, json.dumps(merged))

        return OutlookConnector(token_data=token_dict, on_token_refresh=_persist_refreshed)

    if provider == "imap":
        if not raw_secret:
            raise EmailNotConfiguredError("IMAP password missing from vault")
        password = _parse_imap_password(raw_secret)
        return ImapConnector(
            host=account.imap_host or "",
            port=account.imap_port or 993,
            username=account.email_address,
            password=password,
            use_ssl=bool(account.use_ssl),
            mailbox=account.mailbox or "INBOX",
            account_id=str(account.id),
        )

    if provider == "gmail":
        token = raw_secret or get_secret(gmail_secret_name(str(user_id)))
        return GmailConnector(refresh_token=token, account_id=str(account.id))

    raise EmailConnectorError(f"Unsupported email provider: {account.provider}")


def sync_email_account_record(
    db: Session,
    user: Any,
    account: EmailAccount,
    *,
    connector: EmailConnector | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Sync one ``EmailAccount`` record with savepoint isolation and redacted error tracking."""
    if not account.enabled or account.status == "disconnected":
        return {
            "accountId": str(account.id),
            "provider": account.provider,
            "emailsProcessed": 0,
            "emailsCreated": 0,
            "updatesProposed": 0,
            "updatesAwaitingConfirmation": 0,
            "status": account.status,
            "skipped": True,
            "error": None,
        }

    user_id = str(user.id)
    raw_secret = get_secret(account.vault_secret_key) if account.vault_secret_key else None

    with ExitStack() as stack:
        if raw_secret:
            stack.enter_context(scrubbing_secret(raw_secret))
            if account.provider == "outlook":
                parsed_tok = _parse_outlook_secret(raw_secret)
                for key in ("access_token", "refresh_token", "client_secret"):
                    val = parsed_tok.get(key)
                    if isinstance(val, str) and val:
                        stack.enter_context(scrubbing_secret(val))
            elif account.provider == "imap":
                pw = _parse_imap_password(raw_secret)
                if pw:
                    stack.enter_context(scrubbing_secret(pw))

        interview_invites: list[tuple[Email, str]] = []
        processed = created_count = proposed = awaiting = 0
        try:
            active_connector = (
                connector
                if connector is not None
                else _build_connector_for_account(account, user_id, raw_secret)
            )
            raw_emails, next_watermark = active_connector.fetch_since(
                account.last_sync_at,
                watermark=account.watermark,
                limit=limit,
            )
            with db.begin_nested():
                for raw_email in raw_emails:
                    email_row, created, _updated = process_raw_email(
                        db,
                        user,
                        raw_email,
                        provider=account.provider,
                        account_id=str(account.id),
                        commit=False,
                        defer_interview=True,
                    )
                    if email_row is not None:
                        processed += 1
                        if email_row.status_proposed:
                            proposed += 1
                            if (
                                email_row.kind in ("interview", "offer", "rejection")
                                and not email_row.dismissed
                                and not email_row.confirmed
                            ):
                                awaiting += 1
                    if created:
                        created_count += 1
                        if (
                            email_row is not None
                            and email_row.kind == "interview"
                            and raw_email.body_text
                        ):
                            interview_invites.append((email_row, raw_email.body_text))

                account.last_sync_at = datetime.now(UTC)
                account.status = "connected"
                account.last_error = None
                if next_watermark:
                    account.watermark = str(next_watermark)[:255]
            db.commit()

            for email_row, body_text in interview_invites:
                gmail_sync.handle_interview_invite(db, user, email_row, body_text)

            return {
                "accountId": str(account.id),
                "provider": account.provider,
                "emailsProcessed": processed,
                "emailsCreated": created_count,
                "updatesProposed": proposed,
                "updatesAwaitingConfirmation": awaiting,
                "status": "connected",
                "error": None,
            }
        except EmailAuthError as exc:
            safe_err = redact_text(str(exc))[:500] or "Authentication failed"
            account.status = "reconnect_required"
            account.last_error = safe_err
            db.commit()
            log.warning(
                "email_account_auth_failed account_id=%s provider=%s",
                str(account.id),
                account.provider,
            )
            return {
                "accountId": str(account.id),
                "provider": account.provider,
                "emailsProcessed": 0,
                "emailsCreated": 0,
                "updatesProposed": 0,
                "updatesAwaitingConfirmation": 0,
                "status": "reconnect_required",
                "error": safe_err,
            }
        except (EmailConnectorError, ImapSecurityError, Exception) as exc:  # noqa: BLE001 — isolate per-account failure
            db.rollback()
            safe_err = redact_text(str(exc))[:500] or type(exc).__name__
            account = db.merge(account)
            account.status = "error"
            account.last_error = safe_err
            db.commit()
            log.warning(
                "email_account_sync_failed account_id=%s provider=%s error_type=%s",
                str(account.id),
                account.provider,
                type(exc).__name__,
            )
            return {
                "accountId": str(account.id),
                "provider": account.provider,
                "emailsProcessed": 0,
                "emailsCreated": 0,
                "updatesProposed": 0,
                "updatesAwaitingConfirmation": 0,
                "status": "error",
                "error": safe_err,
            }

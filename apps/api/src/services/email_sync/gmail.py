"""Gmail connector implementing the unified EmailConnector interface (Section 5.1)."""
from __future__ import annotations

import email.utils
from datetime import UTC, datetime
from typing import Any

from ...core.redaction import redact_text, scrubbing_secret
from ...core.vault import get_secret, gmail_secret_name
from ..gmail_sync import _load_gmail_client
from .base import (
    EmailAuthError,
    EmailConnector,
    EmailConnectorError,
    EmailNotConfiguredError,
    RawEmail,
)


def _parse_gmail_received_at(full_msg: dict[str, Any], headers: dict[str, str]) -> datetime | None:
    internal_ms = full_msg.get("internalDate")
    if internal_ms is not None:
        try:
            return datetime.fromtimestamp(int(internal_ms) / 1000.0, tz=UTC)
        except (TypeError, ValueError, OSError):
            pass
    date_hdr = headers.get("date")
    if date_hdr:
        try:
            parsed = email.utils.parsedate_to_datetime(date_hdr)
            if parsed is not None:
                return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        except (TypeError, ValueError):
            pass
    return None


def _is_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        marker in msg
        for marker in ("invalid_grant", "unauthorized", "401", "403", "invalid_credentials")
    )


class GmailConnector(EmailConnector):
    """Read-only Gmail connector backed by ``services/email-sync/src/gmail_client.py``."""

    provider_name = "gmail"

    def __init__(
        self,
        *,
        refresh_token: str | None = None,
        user_id: str | None = None,
        service: Any = None,
        account_id: str | None = None,
    ) -> None:
        if refresh_token is None and user_id is not None:
            refresh_token = get_secret(gmail_secret_name(str(user_id)))
        self._refresh_token = refresh_token or ""
        self._service = service
        self._account_id = account_id

    def _get_client_and_service(self) -> tuple[Any, Any]:
        try:
            client = _load_gmail_client()
        except ImportError as exc:
            raise EmailConnectorError("Gmail client module could not be loaded") from exc

        if self._service is not None:
            return client, self._service
        if not self._refresh_token:
            raise EmailNotConfiguredError("Gmail is not connected — missing refresh token")

        with scrubbing_secret(self._refresh_token):
            try:
                service = client.get_gmail_service(refresh_token=self._refresh_token)
                return client, service
            except RuntimeError as exc:
                safe = redact_text(str(exc))
                if _is_auth_error(exc):
                    raise EmailAuthError(f"Gmail authentication failed: {safe}") from None
                raise EmailNotConfiguredError(safe) from None
            except Exception as exc:  # noqa: BLE001 — normalize client failures
                safe = redact_text(str(exc))
                if _is_auth_error(exc):
                    raise EmailAuthError(f"Gmail authentication failed: {safe}") from None
                raise EmailConnectorError(f"Gmail client initialization failed: {safe}") from None

    def health_check(self) -> None:
        _client, service = self._get_client_and_service()
        with scrubbing_secret(self._refresh_token):
            try:
                service.users().messages().list(userId="me", maxResults=1).execute()
            except Exception as exc:  # noqa: BLE001 — normalize API failure
                safe = redact_text(str(exc))
                if _is_auth_error(exc):
                    raise EmailAuthError(f"Gmail authentication failed: {safe}") from None
                raise EmailConnectorError(f"Gmail health check failed: {safe}") from None

    def fetch_since(
        self,
        since: datetime | None,
        watermark: str | None = None,
        limit: int = 50,
    ) -> tuple[list[RawEmail], str | None]:
        client, service = self._get_client_and_service()
        max_results = max(1, min(int(limit), 200))
        with scrubbing_secret(self._refresh_token):
            try:
                messages_api = service.users().messages()
                if since is not None:
                    ts = int(since.timestamp())
                    try:
                        listing = messages_api.list(
                            userId="me", maxResults=max_results, q=f"after:{ts}"
                        ).execute()
                    except TypeError:
                        listing = messages_api.list(
                            userId="me", maxResults=max_results
                        ).execute()
                else:
                    listing = messages_api.list(
                        userId="me", maxResults=max_results
                    ).execute()
                raw_items = listing.get("messages", [])[:max_results]
                emails: list[RawEmail] = []
                extract_fn = getattr(client, "extract_text_body", None)
                for item in raw_items:
                    msg_id = str(item.get("id") or "").strip()
                    if not msg_id:
                        continue
                    full = messages_api.get(userId="me", id=msg_id, format="full").execute()
                    headers = {
                        str(h.get("name", "")).lower(): str(h.get("value", ""))
                        for h in (full.get("payload") or {}).get("headers", [])
                    }
                    body_text = (
                        extract_fn(full)
                        if callable(extract_fn)
                        else str(full.get("snippet") or "")
                    )
                    emails.append(
                        RawEmail(
                            external_id=msg_id,
                            provider="gmail",
                            subject=headers.get("subject", ""),
                            sender=headers.get("from", ""),
                            received_at=_parse_gmail_received_at(full, headers),
                            body_text=(body_text or "")[:10000],
                            mailbox="INBOX",
                            uid=None,
                        )
                    )
            except (EmailConnectorError, EmailAuthError, EmailNotConfiguredError):
                raise
            except Exception as exc:  # noqa: BLE001 — normalize Gmail API failure
                safe = redact_text(str(exc))
                if _is_auth_error(exc):
                    raise EmailAuthError(f"Gmail authentication failed: {safe}") from None
                raise EmailConnectorError(f"Gmail fetch failed: {safe}") from None

        next_watermark = emails[0].external_id if emails else watermark
        return emails, next_watermark

"""Read-only Microsoft Outlook (Graph API) connector (Section 5.1)."""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from ...core.config import settings
from ...core.redaction import redact_text, scrubbing_secret
from ...core.vault import get_secret
from .base import (
    AuthToken,
    EmailAuthError,
    EmailConnector,
    EmailConnectorError,
    EmailNotConfiguredError,
    RawEmail,
)
from .parser import strip_html_text

GRAPH_MESSAGES_URL = "https://graph.microsoft.com/v1.0/me/messages"
TOKEN_URL_TEMPLATE = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
OUTLOOK_SCOPES = "Mail.Read offline_access"
_TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SELECT_FIELDS = "id,subject,from,receivedDateTime,bodyPreview,body"


def _iso_utc_filter(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    dt = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_datetime(value: str | None) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _coerce_expires_at(value: datetime | float | str | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        return datetime.fromtimestamp(float(value), tz=UTC)
    if isinstance(value, str):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except ValueError:
            return _parse_iso_datetime(value)
    return None


class OutlookConnector(EmailConnector):
    """Read-only Outlook connector backed by Microsoft Graph ``/v1.0/me/messages``."""

    provider_name = "outlook"

    def __init__(
        self,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        expires_at: datetime | float | str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        tenant: str | None = None,
        token_data: dict[str, Any] | AuthToken | None = None,
        http_client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        on_token_refresh: Callable[[AuthToken], None] | None = None,
        timeout: float = 15.0,
    ) -> None:
        raw_dict: dict[str, Any] = {}
        if isinstance(token_data, AuthToken):
            raw_dict = {
                "access_token": token_data.access_token,
                "refresh_token": token_data.refresh_token,
                "expires_at": token_data.expires_at,
                "token_type": token_data.token_type,
            }
        elif isinstance(token_data, dict):
            raw_dict = dict(token_data)

        self.access_token: str = str(
            access_token if access_token is not None else raw_dict.get("access_token") or ""
        )
        self.refresh_token: str = str(
            refresh_token if refresh_token is not None else raw_dict.get("refresh_token") or ""
        )
        raw_exp = (
            expires_at
            if expires_at is not None
            else (raw_dict.get("expires_at") if raw_dict.get("expires_at") is not None else raw_dict.get("expiry"))
        )
        self.expires_at: datetime | None = _coerce_expires_at(raw_exp)
        self.token_type: str = str(raw_dict.get("token_type") or "Bearer")

        self.client_id: str = (
            client_id
            or str(raw_dict.get("client_id") or "")
            or os.environ.get("CIOS_OUTLOOK_CLIENT_ID", "")
            or settings.outlook_client_id
        )
        self.client_secret: str = (
            client_secret
            if client_secret is not None
            else str(raw_dict.get("client_secret") or "")
            or (get_secret("outlook_client_secret") or "")
            or os.environ.get("CIOS_OUTLOOK_CLIENT_SECRET", "")
        )
        chosen_tenant = (
            tenant
            or str(raw_dict.get("tenant") or raw_dict.get("tenant_id") or "")
            or settings.outlook_tenant
            or "common"
        ).strip()
        if not chosen_tenant or ".." in chosen_tenant or not _TENANT_RE.fullmatch(chosen_tenant):
            raise EmailNotConfiguredError("Invalid Outlook tenant configuration")
        self.tenant = chosen_tenant

        self._http_client = http_client
        self._transport = transport
        self._on_token_refresh = on_token_refresh
        self._timeout = timeout

    @contextmanager
    def _scrub_secrets(self) -> Iterator[None]:
        with ExitStack() as stack:
            for secret in (self.access_token, self.refresh_token, self.client_secret):
                if secret:
                    stack.enter_context(scrubbing_secret(secret))
            yield

    @contextmanager
    def _client_ctx(self) -> Iterator[httpx.Client]:
        if self._http_client is not None:
            yield self._http_client
            return
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            yield client

    def _token_needs_refresh(self) -> bool:
        if not self.access_token:
            return bool(self.refresh_token)
        if self.expires_at is None:
            return False
        return self.expires_at <= (datetime.now(UTC) + timedelta(seconds=30))

    def refresh_access_token(self) -> AuthToken:
        """Refresh the Microsoft OAuth access token via ``/oauth2/v2.0/token``."""
        if not self.refresh_token:
            raise EmailAuthError("Outlook refresh token is missing")
        if not self.client_id:
            raise EmailNotConfiguredError("Outlook client_id is not configured")

        token_url = TOKEN_URL_TEMPLATE.format(tenant=self.tenant)
        form_data: dict[str, str] = {
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "refresh_token": self.refresh_token,
            "scope": OUTLOOK_SCOPES,
        }
        if self.client_secret:
            form_data["client_secret"] = self.client_secret

        with self._scrub_secrets():
            try:
                with self._client_ctx() as client:
                    resp = client.post(token_url, data=form_data)
            except httpx.HTTPError as exc:
                safe = redact_text(str(exc))
                raise EmailConnectorError(f"Outlook token refresh request failed: {safe}") from None

            if resp.status_code in (400, 401, 403):
                raise EmailAuthError(
                    f"Outlook token refresh rejected ({resp.status_code})"
                )
            if resp.status_code >= 400:
                raise EmailConnectorError(
                    f"Outlook token refresh failed ({resp.status_code})"
                )
            try:
                payload = resp.json()
            except ValueError as exc:
                raise EmailConnectorError("Outlook token endpoint returned invalid JSON") from exc

            new_access = str(payload.get("access_token") or "")
            if not new_access:
                raise EmailAuthError("Outlook token refresh returned no access token")
            new_refresh = str(payload.get("refresh_token") or self.refresh_token)
            try:
                expires_in = int(payload.get("expires_in") or 3600)
            except (TypeError, ValueError):
                expires_in = 3600
            new_expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)

        self.access_token = new_access
        self.refresh_token = new_refresh
        self.expires_at = new_expires_at
        self.token_type = str(payload.get("token_type") or "Bearer")
        token = AuthToken(
            access_token=self.access_token,
            refresh_token=self.refresh_token,
            expires_at=self.expires_at,
            token_type=self.token_type,
        )
        if self._on_token_refresh is not None:
            self._on_token_refresh(token)
        return token

    def _get_messages_page(self, params: dict[str, str | int]) -> dict[str, Any]:
        if not self.access_token and not self.refresh_token:
            raise EmailNotConfiguredError("Outlook account has no OAuth credentials")

        if self._token_needs_refresh() and self.refresh_token:
            self.refresh_access_token()

        with self._scrub_secrets():
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json",
            }
            try:
                with self._client_ctx() as client:
                    resp = client.get(GRAPH_MESSAGES_URL, headers=headers, params=params)
                    if resp.status_code == 401 and self.refresh_token:
                        self.refresh_access_token()
                        headers["Authorization"] = f"Bearer {self.access_token}"
                        resp = client.get(GRAPH_MESSAGES_URL, headers=headers, params=params)
            except (EmailAuthError, EmailNotConfiguredError, EmailConnectorError):
                raise
            except httpx.HTTPError as exc:
                safe = redact_text(str(exc))
                raise EmailConnectorError(f"Outlook Graph request failed: {safe}") from None

            if resp.status_code in (401, 403):
                raise EmailAuthError(f"Outlook authentication failed ({resp.status_code})")
            if resp.status_code >= 400:
                safe_body = redact_text((resp.text or "")[:200])
                raise EmailConnectorError(
                    f"Outlook Graph API error ({resp.status_code}): {safe_body}"
                )
            try:
                data = resp.json()
            except ValueError as exc:
                raise EmailConnectorError("Outlook Graph API returned invalid JSON") from exc
            if not isinstance(data, dict):
                raise EmailConnectorError("Outlook Graph API returned unexpected payload")
            return data

    def health_check(self) -> None:
        self._get_messages_page({"$top": 1, "$select": "id"})

    def fetch_since(
        self,
        since: datetime | None,
        watermark: str | None = None,
        limit: int = 50,
    ) -> tuple[list[RawEmail], str | None]:
        top = max(1, min(int(limit), 200))
        params: dict[str, str | int] = {
            "$top": top,
            "$orderby": "receivedDateTime desc",
            "$select": _SELECT_FIELDS,
        }
        since_filter = _iso_utc_filter(since) or _iso_utc_filter(watermark)
        if since_filter:
            params["$filter"] = f"receivedDateTime ge {since_filter}"

        data = self._get_messages_page(params)
        raw_items = data.get("value") or []
        emails: list[RawEmail] = []
        newest_ts: datetime | None = None

        for msg in raw_items:
            if not isinstance(msg, dict):
                continue
            msg_id = str(msg.get("id") or "").strip()
            if not msg_id:
                continue
            from_obj = ((msg.get("from") or {}).get("emailAddress") or {})
            addr = str(from_obj.get("address") or "").strip()
            name = str(from_obj.get("name") or "").strip()
            sender = f"{name} <{addr}>" if (name and addr) else (addr or name)

            body_obj = msg.get("body") or {}
            content_type = str(body_obj.get("contentType") or "").lower()
            raw_content = str(body_obj.get("content") or "")
            if raw_content:
                body_text = (
                    strip_html_text(raw_content)
                    if content_type == "html" or "<html" in raw_content.lower() or "<body" in raw_content.lower()
                    else raw_content.strip()
                )
            else:
                body_text = str(msg.get("bodyPreview") or "").strip()

            received_at = _parse_iso_datetime(msg.get("receivedDateTime"))
            if received_at is not None and (newest_ts is None or received_at > newest_ts):
                newest_ts = received_at

            emails.append(
                RawEmail(
                    external_id=msg_id,
                    provider="outlook",
                    subject=str(msg.get("subject") or ""),
                    sender=sender,
                    received_at=received_at,
                    body_text=body_text[:10000],
                    mailbox="INBOX",
                    uid=None,
                )
            )

        next_watermark = (
            newest_ts.strftime("%Y-%m-%dT%H:%M:%SZ") if newest_ts is not None else watermark
        )
        return emails, next_watermark

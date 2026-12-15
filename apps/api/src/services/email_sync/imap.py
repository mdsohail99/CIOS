"""Read-only IMAP4-over-SSL connector with SSRF and secret-redaction guards (Section 5.1)."""
from __future__ import annotations

import email
import email.utils
import imaplib
import ssl
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from email.header import decode_header
from typing import Any

from ...core.redaction import redact_text, scrubbing_secret
from .base import (
    EmailAuthError,
    EmailConnector,
    EmailConnectorError,
    EmailNotConfiguredError,
    RawEmail,
)
from .parser import strip_html_text
from .security import validate_imap_endpoint

DEFAULT_IMAP_PORT = 993
MAX_BODY_CHARS = 10000
_IMAP_MONTHS = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    try:
        parts = decode_header(value)
    except (TypeError, ValueError):
        return str(value)
    out: list[str] = []
    for part, charset in parts:
        if isinstance(part, bytes):
            decoded = None
            for candidate in (charset, "utf-8"):
                if not candidate:
                    continue
                try:
                    decoded = part.decode(candidate)
                    break
                except (LookupError, UnicodeDecodeError):
                    continue
            out.append(decoded if decoded is not None else part.decode("utf-8", errors="replace"))
        else:
            out.append(part)
    return "".join(out)


def _extract_imap_body(msg: email.message.Message) -> str:
    text_part = ""
    html_part = ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        disp = (part.get("Content-Disposition") or "").lower()
        if disp.startswith("attachment"):
            continue
        payload: Any = None
        with suppress(Exception):
            payload = part.get_payload(decode=True)
        if not isinstance(payload, (bytes, bytearray)):
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            decoded = bytes(payload).decode(charset, errors="replace")
        except LookupError:
            decoded = bytes(payload).decode("utf-8", errors="replace")
        if ctype == "text/plain" and not text_part:
            text_part = decoded.strip()
        elif ctype == "text/html" and not html_part:
            html_part = strip_html_text(decoded)
    return (text_part or html_part)[:MAX_BODY_CHARS]


def _parse_floor_uid(watermark: str | None) -> int:
    if not watermark:
        return 0
    tail = str(watermark).strip().rsplit(":", 1)[-1]
    try:
        uid = int(tail)
        return max(0, uid)
    except ValueError:
        return 0


def _parse_date_header(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _format_imap_since(since: datetime) -> str:
    dt = since.replace(tzinfo=UTC) if since.tzinfo is None else since.astimezone(UTC)
    return f"{dt.day:02d}-{_IMAP_MONTHS[dt.month]}-{dt.year}"


class ImapConnector(EmailConnector):
    """Read-only IMAP4_SSL connector enforcing TLS, SSRF checks, and secret scrubbing."""

    provider_name = "imap"

    def __init__(
        self,
        *,
        host: str,
        port: int = DEFAULT_IMAP_PORT,
        username: str,
        password: str,
        use_ssl: bool = True,
        mailbox: str = "INBOX",
        account_id: str | None = None,
        timeout: float = 15.0,
        client_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        self.host = (host or "").strip()
        self.port = port
        self.username = (username or "").strip()
        self.password = password or ""
        self.use_ssl = use_ssl
        self.mailbox = (mailbox or "INBOX").strip() or "INBOX"
        self.account_id = account_id
        self.timeout = timeout
        self._client_factory = client_factory

    def _validate_before_connect(self) -> tuple[str, int]:
        normalized_host, valid_port = validate_imap_endpoint(
            self.host,
            self.port,
            use_ssl=self.use_ssl,
            allow_private_for_tests=(self._client_factory is not None),
        )
        if not self.username or not self.password:
            raise EmailNotConfiguredError("IMAP username and password are required")
        return normalized_host, valid_port

    def _connect(self) -> tuple[Any, str]:
        normalized_host, valid_port = self._validate_before_connect()
        with scrubbing_secret(self.password):
            try:
                if self._client_factory is not None:
                    conn = self._client_factory(normalized_host, valid_port)
                else:
                    conn = imaplib.IMAP4_SSL(
                        normalized_host,
                        valid_port,
                        ssl_context=ssl.create_default_context(),
                        timeout=self.timeout,
                    )
            except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
                safe = redact_text(str(exc))
                raise EmailConnectorError(
                    f"IMAP connection failed for {normalized_host}:{valid_port}: {safe}"
                ) from None

            try:
                conn.login(self.username, self.password)
            except imaplib.IMAP4.error:
                self._close(conn)
                raise EmailAuthError("IMAP authentication failed") from None
            except (OSError, ssl.SSLError) as exc:
                self._close(conn)
                safe = redact_text(str(exc))
                raise EmailConnectorError(f"IMAP login failed: {safe}") from None
        return conn, normalized_host

    @staticmethod
    def _close(conn: Any) -> None:
        for step in ("close", "logout"):
            with suppress(Exception):
                getattr(conn, step)()

    def health_check(self) -> None:
        conn, _host = self._connect()
        with scrubbing_secret(self.password):
            try:
                status, _ = conn.select(self.mailbox, readonly=True)
                if status != "OK":
                    raise EmailConnectorError(f"IMAP SELECT {self.mailbox} failed ({status})")
            except EmailConnectorError:
                raise
            except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
                safe = redact_text(str(exc))
                raise EmailConnectorError(f"IMAP health check failed: {safe}") from None
            finally:
                self._close(conn)

    def fetch_since(
        self,
        since: datetime | None,
        watermark: str | None = None,
        limit: int = 50,
    ) -> tuple[list[RawEmail], str | None]:
        conn, normalized_host = self._connect()
        max_fetch = max(1, min(int(limit), 200))
        floor_uid = _parse_floor_uid(watermark)
        emails: list[RawEmail] = []
        max_uid = floor_uid

        with scrubbing_secret(self.password):
            try:
                status, _ = conn.select(self.mailbox, readonly=True)
                if status != "OK":
                    raise EmailConnectorError(f"IMAP SELECT {self.mailbox} failed ({status})")

                if floor_uid > 0:
                    search_res = conn.uid("search", None, f"UID {floor_uid + 1}:*")
                elif since is not None:
                    search_res = conn.uid("search", None, "SINCE", _format_imap_since(since))
                else:
                    search_res = conn.uid("search", None, "ALL")

                status, data = search_res
                if status != "OK":
                    raise EmailConnectorError(f"IMAP UID SEARCH failed ({status})")

                raw_uids = data[0] if data and data[0] else b""
                uid_tokens = (
                    raw_uids.decode("ascii", errors="ignore").split()
                    if isinstance(raw_uids, (bytes, bytearray))
                    else str(raw_uids).split()
                )
                uids = sorted(int(tok) for tok in uid_tokens if tok.isdigit())
                if floor_uid > 0:
                    uids = [u for u in uids if u > floor_uid]
                uids = uids[:max_fetch]

                id_scope = self.account_id or normalized_host
                for uid in uids:
                    f_status, parts = conn.uid("fetch", str(uid), "(RFC822)")
                    if f_status != "OK" or not parts:
                        continue
                    raw_bytes: bytes | None = None
                    for part in parts:
                        if isinstance(part, tuple) and len(part) > 1 and isinstance(part[1], (bytes, bytearray)):
                            raw_bytes = bytes(part[1])
                            break
                    if raw_bytes is None:
                        continue
                    parsed = self._parse_rfc822(raw_bytes, uid, id_scope)
                    if parsed is not None:
                        emails.append(parsed)
                    max_uid = max(max_uid, uid)
            except (EmailConnectorError, EmailAuthError, EmailNotConfiguredError):
                raise
            except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
                safe = redact_text(str(exc))
                raise EmailConnectorError(f"IMAP fetch failed: {safe}") from None
            finally:
                self._close(conn)

        next_watermark = str(max_uid) if max_uid > 0 else watermark
        return emails, next_watermark

    def _parse_rfc822(self, raw_bytes: bytes, uid: int, id_scope: str) -> RawEmail | None:
        try:
            msg = email.message_from_bytes(raw_bytes)
        except Exception as exc:  # noqa: BLE001 — log and skip unparseable message
            import logging

            logging.getLogger(__name__).warning(
                "imap.rfc822_parse_failed scope=%s uid=%s err=%s",
                id_scope,
                uid,
                type(exc).__name__,
            )
            return None

        sender_name, sender_addr = "", ""
        try:
            sender_name, sender_addr = email.utils.parseaddr(msg.get("From") or "")
        except Exception:  # noqa: BLE001
            sender_addr = msg.get("From") or ""
        sender_name = _decode_mime_header(sender_name)
        sender = f"{sender_name} <{sender_addr}>" if (sender_name and sender_addr) else (sender_addr or sender_name)

        return RawEmail(
            external_id=f"imap:{id_scope}:{uid}",
            provider="imap",
            subject=_decode_mime_header(msg.get("Subject")),
            sender=sender,
            received_at=_parse_date_header(msg.get("Date")),
            body_text=_extract_imap_body(msg),
            mailbox=self.mailbox,
            uid=uid,
        )

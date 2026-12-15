"""Unified email sync package (Gmail, Outlook Graph, IMAP4_SSL) — Section 5.1."""
from __future__ import annotations

from .base import (
    AuthToken,
    EmailAuthError,
    EmailConnector,
    EmailConnectorError,
    EmailNotConfiguredError,
    ParsedEmail,
    RawEmail,
)
from .gmail import GmailConnector
from .imap import ImapConnector
from .outlook import OutlookConnector
from .parser import EmailParser, process_raw_email
from .security import ImapSecurityError, validate_imap_endpoint
from .sync import sync_email_account_record

__all__ = [
    "AuthToken",
    "EmailAuthError",
    "EmailConnector",
    "EmailConnectorError",
    "EmailNotConfiguredError",
    "EmailParser",
    "GmailConnector",
    "ImapConnector",
    "ImapSecurityError",
    "OutlookConnector",
    "ParsedEmail",
    "RawEmail",
    "process_raw_email",
    "sync_email_account_record",
    "validate_imap_endpoint",
]

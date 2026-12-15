"""Unified email connector abstractions and domain types (Section 5.1)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime


class EmailConnectorError(Exception):
    """Base domain error for email connectors."""


class EmailAuthError(EmailConnectorError):
    """Raised when provider authentication/authorization fails (401/403 or rejected login)."""


class EmailNotConfiguredError(EmailConnectorError):
    """Raised when required provider credentials or configuration are missing."""


@dataclass
class AuthToken:
    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | float | None = None
    token_type: str = "Bearer"


@dataclass
class RawEmail:
    external_id: str
    provider: str
    subject: str
    sender: str
    received_at: datetime | None
    body_text: str
    mailbox: str = "INBOX"
    uid: int | None = None


@dataclass
class ParsedEmail:
    kind: str
    confidence: float
    status_proposed: str | None = None
    company_guess: str | None = None
    role_guess: str | None = None


class EmailConnector(ABC):
    """Read-only email provider connector interface."""

    provider_name: str = ""

    @abstractmethod
    def fetch_since(
        self,
        since: datetime | None,
        watermark: str | None = None,
        limit: int = 50,
    ) -> tuple[list[RawEmail], str | None]:
        """Fetch messages since ``since`` or ``watermark`` and return ``(emails, next_watermark)``."""
        ...

    @abstractmethod
    def health_check(self) -> None:
        """Verify connector credentials and mailbox reachability; raise on failure."""
        ...

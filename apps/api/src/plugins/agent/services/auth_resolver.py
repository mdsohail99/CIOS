"""Hardened Authentication Strategy Resolver for BrowserSubAgent.

Ported from CIOS V2 (`ai/auth_resolver.py`) with V3 security hardening:
- Blocker states (CAPTCHA_REQUIRED, MFA_REQUIRED, ACCOUNT_SELECTION, AUTH_FAILED,
  or "captcha"/"mfa" in auth_methods) are checked FIRST and ALWAYS yield
  HUMAN_TAKEOVER — SSO NEVER bypasses CAPTCHA or MFA.
- Zero raw passwords or secrets are logged or placed in AuthResolution payloads.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class AuthStrategy(str, Enum):
    EXISTING_SESSION = "EXISTING_SESSION"
    GOOGLE_SSO = "GOOGLE_SSO"
    LINKEDIN_SSO = "LINKEDIN_SSO"
    STORED_CREDENTIAL = "STORED_CREDENTIAL"
    HUMAN_TAKEOVER = "HUMAN_TAKEOVER"
    ACCOUNT_CREATION = "ACCOUNT_CREATION"


@dataclass
class CandidateAuthPolicy:
    google_sso_authorized: bool = False
    linkedin_sso_authorized: bool = False
    stored_credentials: dict[str, str] = field(default_factory=dict)
    allow_account_creation: bool = True

    def has_email(self) -> bool:
        return bool(str(self.stored_credentials.get("email") or "").strip())

    def has_password(self) -> bool:
        return bool(str(self.stored_credentials.get("password") or "").strip())


@dataclass
class BrowserState:
    existing_session: bool = False
    account_exists: bool = False


@dataclass
class AuthResolution:
    strategy: AuthStrategy
    reason: str


_BLOCKER_AUTH_STATES = frozenset(
    {"CAPTCHA_REQUIRED", "MFA_REQUIRED", "ACCOUNT_SELECTION", "AUTH_FAILED"}
)
_BLOCKER_METHODS = frozenset({"captcha", "mfa"})


class AuthenticationResolver:
    """Decide safe authentication strategy on AUTH_WALL pages (fail-closed to HUMAN_TAKEOVER)."""

    def resolve(
        self,
        orientation: Any,
        policy: CandidateAuthPolicy | None = None,
        browser_state: BrowserState | None = None,
    ) -> AuthResolution:
        policy = policy or CandidateAuthPolicy()
        browser_state = browser_state or BrowserState()

        auth_state = str(getattr(orientation, "auth_state", "NOT_APPLICABLE") or "NOT_APPLICABLE")
        auth_methods = {str(m).strip().lower() for m in (getattr(orientation, "auth_methods", None) or [])}
        page_type = str(getattr(orientation, "page_type", "UNKNOWN") or "UNKNOWN")

        # Hardened V3 rule: explicit blockers win BEFORE any session/SSO path.
        if auth_state in _BLOCKER_AUTH_STATES or (auth_methods & _BLOCKER_METHODS):
            return AuthResolution(
                AuthStrategy.HUMAN_TAKEOVER,
                "authentication blocker requires direct user interaction in Browser Viewport",
            )

        if auth_state == "AUTHENTICATED" or browser_state.existing_session:
            return AuthResolution(
                AuthStrategy.EXISTING_SESSION,
                "authenticated session is available",
            )

        if page_type != "AUTH_WALL":
            return AuthResolution(
                AuthStrategy.EXISTING_SESSION,
                "page does not require authentication",
            )

        if "google_oauth" in auth_methods and policy.google_sso_authorized:
            return AuthResolution(
                AuthStrategy.GOOGLE_SSO,
                "provider offers Google SSO and candidate authorized it",
            )

        if "linkedin_oauth" in auth_methods and policy.linkedin_sso_authorized:
            return AuthResolution(
                AuthStrategy.LINKEDIN_SSO,
                "provider offers LinkedIn SSO and candidate authorized it",
            )

        if (
            policy.allow_account_creation
            and not browser_state.account_exists
            and "signup" in auth_methods
            and policy.has_email()
        ):
            return AuthResolution(
                AuthStrategy.ACCOUNT_CREATION,
                "provider offers sign-up and candidate email is available",
            )

        if "email_password" in auth_methods and policy.has_email() and policy.has_password():
            return AuthResolution(
                AuthStrategy.STORED_CREDENTIAL,
                "stored account credentials configured in vault",
            )

        return AuthResolution(
            AuthStrategy.HUMAN_TAKEOVER,
            "no automatable authentication method is available on this page",
        )

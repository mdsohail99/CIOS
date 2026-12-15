"""Unit tests for hardened AuthenticationResolver."""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from src.plugins.agent.services.auth_resolver import (
    AuthenticationResolver,
    AuthStrategy,
    BrowserState,
    CandidateAuthPolicy,
)


@dataclass
class _Orientation:
    page_type: str = "AUTH_WALL"
    auth_state: str = "LOGIN_REQUIRED"
    auth_methods: list[str] = field(default_factory=list)


def test_auth_resolver_existing_session_and_non_auth_wall():
    resolver = AuthenticationResolver()
    res_auth = resolver.resolve(
        _Orientation(page_type="AUTH_WALL", auth_state="AUTHENTICATED"),
    )
    assert res_auth.strategy == AuthStrategy.EXISTING_SESSION

    res_state = resolver.resolve(
        _Orientation(page_type="AUTH_WALL", auth_state="LOGIN_REQUIRED"),
        browser_state=BrowserState(existing_session=True),
    )
    assert res_state.strategy == AuthStrategy.EXISTING_SESSION

    res_form = resolver.resolve(
        _Orientation(page_type="FORM_STEP", auth_state="NOT_APPLICABLE"),
    )
    assert res_form.strategy == AuthStrategy.EXISTING_SESSION


def test_auth_resolver_sso_account_creation_and_stored_credentials():
    resolver = AuthenticationResolver()

    google = resolver.resolve(
        _Orientation(auth_methods=["google_oauth", "email_password"]),
        policy=CandidateAuthPolicy(google_sso_authorized=True),
    )
    assert google.strategy == AuthStrategy.GOOGLE_SSO

    linkedin = resolver.resolve(
        _Orientation(auth_methods=["linkedin_oauth"]),
        policy=CandidateAuthPolicy(linkedin_sso_authorized=True),
    )
    assert linkedin.strategy == AuthStrategy.LINKEDIN_SSO

    signup = resolver.resolve(
        _Orientation(auth_methods=["signup"]),
        policy=CandidateAuthPolicy(
            allow_account_creation=True,
            stored_credentials={"email": "ada@example.com"},
        ),
        browser_state=BrowserState(account_exists=False),
    )
    assert signup.strategy == AuthStrategy.ACCOUNT_CREATION

    secret_pw = "super-secret-password-999"
    stored = resolver.resolve(
        _Orientation(auth_methods=["email_password"]),
        policy=CandidateAuthPolicy(
            stored_credentials={"email": "ada@example.com", "password": secret_pw}
        ),
    )
    assert stored.strategy == AuthStrategy.STORED_CREDENTIAL
    assert secret_pw not in stored.reason


@pytest.mark.parametrize(
    ("auth_state", "auth_methods"),
    [
        ("CAPTCHA_REQUIRED", ["google_oauth", "captcha"]),
        ("MFA_REQUIRED", ["google_oauth", "mfa"]),
        ("ACCOUNT_SELECTION", ["google_oauth"]),
        ("AUTH_FAILED", ["linkedin_oauth"]),
        ("LOGIN_REQUIRED", ["google_oauth", "captcha"]),
        ("LOGIN_REQUIRED", ["linkedin_oauth", "mfa"]),
    ],
)
def test_auth_resolver_blockers_always_beat_sso_and_existing_session(
    auth_state, auth_methods
):
    resolver = AuthenticationResolver()
    res = resolver.resolve(
        _Orientation(
            page_type="AUTH_WALL",
            auth_state=auth_state,
            auth_methods=auth_methods,
        ),
        policy=CandidateAuthPolicy(
            google_sso_authorized=True,
            linkedin_sso_authorized=True,
            stored_credentials={"email": "ada@example.com", "password": "pw"},
        ),
        browser_state=BrowserState(existing_session=True),
    )
    assert res.strategy == AuthStrategy.HUMAN_TAKEOVER
    assert "Browser Viewport" in res.reason

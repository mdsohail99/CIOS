"""Unit tests for Section 5.1 secondary email security, vault, config, and redaction."""
from __future__ import annotations

import socket

import pytest
from pydantic import ValidationError

from src.core.config import Settings
from src.core.redaction import redact_dict, redact_text, scrubbing_secret
from src.core.vault import email_secondary_secret_name
from src.routers.data import _matches_user_secret
from src.services.email_sync.security import ImapSecurityError, validate_imap_endpoint

_BASE_SECRETS = {"install_token": "x" * 16, "jwt_secret": "y" * 16}


# --- Vault naming & deletion matching -------------------------------------


def test_email_secondary_secret_name_format_and_user_match():
    uid = "123e4567-e89b-12d3-a456-426614174000"
    acc = "acc-work-imap"
    name = email_secondary_secret_name(uid, acc)
    assert name == f"email_secondary_{uid}_{acc}"
    assert _matches_user_secret(name, uid)
    assert not _matches_user_secret(name, "00000000-0000-0000-0000-000000000000")


@pytest.mark.parametrize(
    ("uid", "acc"),
    [
        ("", "acc1"),
        ("   ", "acc1"),
        ("u1", ""),
        ("u1", "   "),
        ("u..1", "acc1"),
        ("u1", "../etc"),
        ("u 1", "acc1"),
        ("u1", "acc 1"),
        ("u1\t", "acc1"),
        ("u1/sub", "acc1"),
        ("u1", "acc\\1"),
    ],
)
def test_email_secondary_secret_name_rejects_invalid_segments(uid: str, acc: str):
    with pytest.raises(ValueError):
        email_secondary_secret_name(uid, acc)


# --- Config Outlook OAuth settings ----------------------------------------


def test_config_outlook_defaults_and_tenant_validation():
    cfg = Settings(**_BASE_SECRETS)
    assert cfg.outlook_client_id == ""
    assert cfg.outlook_tenant == "common"

    tenant_cfg = Settings(
        **_BASE_SECRETS,
        outlook_client_id="app-client-id-123",
        outlook_tenant="contoso.onmicrosoft.com",
    )
    assert tenant_cfg.outlook_client_id == "app-client-id-123"
    assert tenant_cfg.outlook_tenant == "contoso.onmicrosoft.com"

    for bad in ("", "   ", "common/admin", "common?x=1", "../evil", "bad..tenant", "has space"):
        with pytest.raises(ValidationError):
            Settings(**_BASE_SECRETS, outlook_tenant=bad)


# --- IMAP TLS & SSRF validation -------------------------------------------


@pytest.mark.parametrize(
    ("host", "port", "use_ssl"),
    [
        ("imap.example.com", 143, True),
        ("imap.example.com", 993, False),
        ("imap.example.com", 143, False),
        ("imap.example.com", 0, True),
        ("imap.example.com", 65536, True),
        ("", 993, True),
        ("   ", 993, True),
        ("imap.example.com ", 993, True),
        ("imap://imap.example.com", 993, True),
        ("imap.example.com:993", 993, True),
        ("imap.example.com/inbox", 993, True),
    ],
)
def test_validate_imap_endpoint_rejects_plaintext_and_bad_syntax(
    host: str, port: int, use_ssl: bool
):
    with pytest.raises(ImapSecurityError):
        validate_imap_endpoint(host, port, use_ssl=use_ssl)


@pytest.mark.parametrize(
    "bad_host",
    [
        "127.0.0.1",
        "::1",
        "[::1]",
        "localhost",
        "localhost.",
        "mail.local",
        "metadata.internal",
        "169.254.169.254",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.10",
        "100.64.0.1",
        "100.100.100.200",
        "0.0.0.0",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
    ],
)
def test_validate_imap_endpoint_rejects_ssrf_targets(bad_host: str):
    with pytest.raises(ImapSecurityError):
        validate_imap_endpoint(bad_host, 993, use_ssl=True)


def test_validate_imap_endpoint_rejects_dns_resolving_to_private_ip(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ImapSecurityError):
        validate_imap_endpoint("evil.example", 993, use_ssl=True)


def test_validate_imap_endpoint_fails_closed_on_dns_error(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ImapSecurityError):
        validate_imap_endpoint("nonexistent.example", 993, use_ssl=True)


def test_validate_imap_endpoint_allows_public_host(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    host, port = validate_imap_endpoint("imap.example.com", 993, use_ssl=True)
    assert host == "imap.example.com"
    assert port == 993


# --- Redaction for IMAP / Outlook secrets ---------------------------------


def test_redaction_scrubs_imap_login_oauth_json_form_and_canary():
    canary_pw = "imap-app-canary-9876-zyxw"
    imap_wire = f"A001 LOGIN alice@example.com {canary_pw}\r\n"
    scrubbed_wire = redact_text(imap_wire)
    assert canary_pw not in scrubbed_wire
    assert "A001 LOGIN alice@example.com [REDACTED:password]" in scrubbed_wire

    oauth_json = (
        '{"token_type":"Bearer","access_token":"eyJ-outlook-access-canary",'
        '"refresh_token":"0.AX-outlook-refresh-canary","client_secret":"cs-canary-123"}'
    )
    scrubbed_json = redact_text(oauth_json)
    assert "eyJ-outlook-access-canary" not in scrubbed_json
    assert "0.AX-outlook-refresh-canary" not in scrubbed_json
    assert "cs-canary-123" not in scrubbed_json

    form_body = (
        "grant_type=refresh_token&client_secret=form-cs-canary"
        "&refresh_token=form-rt-canary&access_token=form-at-canary"
        "&app_password=form-ap-canary"
    )
    scrubbed_form = redact_text(form_body)
    for canary in ("form-cs-canary", "form-rt-canary", "form-at-canary", "form-ap-canary"):
        assert canary not in scrubbed_form

    payload = {
        "status": "ok",
        "code": "SYNC_OK",
        "app_password": canary_pw,
        "imap_password": "imap-pw-canary",
        "outlook_token": "tok-canary",
        "client_secret": "cs-canary",
        "nested": {"msg": f"raw command: LOGIN bob@example.com {canary_pw}"},
    }
    redacted_payload = redact_dict(payload)
    assert redacted_payload["code"] == "SYNC_OK"
    assert redacted_payload["app_password"] == "[REDACTED:app_password]"
    assert redacted_payload["imap_password"] == "[REDACTED:imap_password]"
    assert redacted_payload["outlook_token"] == "[REDACTED:outlook_token]"
    assert redacted_payload["client_secret"] == "[REDACTED:client_secret]"
    assert canary_pw not in redacted_payload["nested"]["msg"]

    with scrubbing_secret(canary_pw):
        assert canary_pw not in redact_text(f"socket failed using {canary_pw}")
        assert "[REDACTED:secret]" in redact_text(f"socket failed using {canary_pw}")

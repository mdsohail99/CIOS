"""Unit tests for Section 5.1 Email Router, Schemas, Data Portability, and Security Probes."""
from __future__ import annotations

import imaplib
import json
import socket
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from _helpers import HEADERS

from src.core.security import create_access_token
from src.core.state_store import reset_state_store
from src.core.vault import email_secondary_secret_name, get_secret, has_secret, set_secret
from src.models.models import AuditLog, Email, EmailAccount, User
from src.services.email_sync.base import EmailAuthError

_CANARY_PW = "CANARY_IMAP_SECRET_9911"


@pytest.fixture(autouse=True)
def _reset_ephemeral_state():
    reset_state_store()
    yield
    reset_state_store()


class _FakeImapServer:
    """In-memory fake IMAP4_SSL server for end-to-end router tests."""

    def __init__(self, messages: dict[int, bytes] | None = None, *, fail_login: bool = False) -> None:
        self.messages = messages or {}
        self.fail_login = fail_login
        self.selected: list[tuple[str, bool]] = []

    def login(self, username: str, password: str):
        if self.fail_login:
            raise imaplib.IMAP4.error(f"LOGIN failed for {username} using {password}")
        return ("OK", [b"Logged in"])

    def select(self, mailbox: str = "INBOX", readonly: bool = False):
        self.selected.append((mailbox, readonly))
        return ("OK", [str(len(self.messages)).encode("ascii")])

    def uid(self, command: str, *args):
        if command == "search":
            tokens = " ".join(str(u) for u in sorted(self.messages)).encode("ascii")
            return ("OK", [tokens])
        if command == "fetch":
            uid = int(args[0])
            return ("OK", [(b"1 (RFC822)", self.messages[uid])])
        raise AssertionError(f"Unexpected IMAP command: {command}")

    def close(self):
        return ("OK", [b"Closed"])

    def logout(self):
        return ("BYE", [b"Logout"])


def _mock_public_dns(monkeypatch, ip: str = "93.184.216.34") -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))],
    )


# --- Probe 1: IMAP SSRF & plaintext rejection BEFORE any socket ------------


@pytest.mark.parametrize(
    ("host", "port", "use_ssl"),
    [
        ("imap.example.com", 143, True),
        ("imap.example.com", 993, False),
        ("imap.example.com", 143, False),
        ("127.0.0.1", 993, True),
        ("::1", 993, True),
        ("localhost", 993, True),
        ("169.254.169.254", 993, True),
        ("10.0.0.1", 993, True),
    ],
)
def test_probe1_imap_connect_rejects_ssrf_and_plaintext_without_socket(
    client, db, user, monkeypatch, host: str, port: int, use_ssl: bool
):
    connector_called = False

    def _forbidden_connect(*args, **kwargs):
        raise AssertionError("Outbound IMAP socket/connection must never be opened")

    def _forbidden_imap(*args, **kwargs):
        nonlocal connector_called
        connector_called = True
        raise AssertionError("ImapConnector must never be instantiated for invalid/SSRF IMAP endpoint")

    monkeypatch.setattr(socket, "create_connection", _forbidden_connect)
    monkeypatch.setattr(imaplib, "IMAP4", _forbidden_connect)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", _forbidden_connect)
    monkeypatch.setattr("src.routers.email.ImapConnector", _forbidden_imap)

    resp = client.post(
        "/api/v1/email/imap/connect",
        headers=HEADERS,
        json={
            "email": "user@example.com",
            "host": host,
            "port": port,
            "useSsl": use_ssl,
            "mailbox": "INBOX",
            "password": "app-password-123",
        },
    )
    assert resp.status_code == 422, resp.text
    assert connector_called is False
    assert db.query(EmailAccount).count() == 0


# --- Probe 2: Canary password zero-leak guarantee --------------------------


def test_probe2_canary_imap_password_never_leaks_across_surfaces(client, db, user, monkeypatch):
    _mock_public_dns(monkeypatch)

    # 1) Failed auth during connect must scrub canary from HTTP response & persist nothing.
    def _failing_connect_health(self):
        raise EmailAuthError(f"IMAP LOGIN alice@example.com {_CANARY_PW} failed")

    monkeypatch.setattr("src.routers.email.ImapConnector.health_check", _failing_connect_health)
    bad_resp = client.post(
        "/api/v1/email/imap/connect",
        headers=HEADERS,
        json={
            "email": "alice@example.com",
            "host": "imap.example.com",
            "port": 993,
            "useSsl": True,
            "mailbox": "INBOX",
            "password": _CANARY_PW,
        },
    )
    assert bad_resp.status_code == 400, bad_resp.text
    assert _CANARY_PW not in bad_resp.text
    assert db.query(EmailAccount).count() == 0

    # 2) Successful connect stores password in vault only; never exposed on list/export/audit.
    monkeypatch.setattr("src.routers.email.ImapConnector.health_check", lambda self: None)
    ok_resp = client.post(
        "/api/v1/email/imap/connect",
        headers=HEADERS,
        json={
            "email": "alice@example.com",
            "host": "imap.example.com",
            "port": 993,
            "useSsl": True,
            "mailbox": "INBOX",
            "password": _CANARY_PW,
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    acc_body = ok_resp.json()
    acc_id = acc_body["id"]
    assert _CANARY_PW not in ok_resp.text
    assert "vault_secret_key" not in acc_body
    assert "password" not in acc_body

    # 3) Subsequent test fails auth with canary embedded in underlying error -> scrubbed everywhere.
    monkeypatch.setattr("src.routers.email.ImapConnector.health_check", _failing_connect_health)
    test_resp = client.post(f"/api/v1/email/imap/{acc_id}/test", headers=HEADERS)
    assert test_resp.status_code == 200, test_resp.text
    test_body = test_resp.json()
    assert test_body["ok"] is False
    assert test_body["status"] == "reconnect_required"
    assert _CANARY_PW not in test_resp.text

    db.expire_all()
    acc_row = db.query(EmailAccount).filter(EmailAccount.id == acc_id).one()
    assert acc_row.last_error is not None
    assert _CANARY_PW not in acc_row.last_error

    list_resp = client.get("/api/v1/email/accounts", headers=HEADERS)
    assert list_resp.status_code == 200
    assert _CANARY_PW not in list_resp.text
    assert "vault_secret_key" not in list_resp.text

    export_resp = client.get("/api/v1/data/export", headers=HEADERS)
    assert export_resp.status_code == 200, export_resp.text
    assert _CANARY_PW not in export_resp.text
    export_json = export_resp.json()
    assert len(export_json["emailAccounts"]) == 1
    assert "vault_secret_key" not in export_json["emailAccounts"][0]

    audits = db.query(AuditLog).filter(AuditLog.user_id == user.id).all()
    assert len(audits) >= 1
    for entry in audits:
        assert _CANARY_PW not in json.dumps(entry.details or {})


# --- Outlook OAuth flow & single-use StateStore ----------------------------


def test_outlook_oauth_connect_callback_replay_and_disconnect(client, db, user, monkeypatch):
    monkeypatch.delenv("CIOS_OUTLOOK_CLIENT_ID", raising=False)
    monkeypatch.delenv("CIOS_OUTLOOK_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("CIOS_SECRET_OUTLOOK_CLIENT_SECRET", raising=False)
    monkeypatch.setattr("src.routers.email.settings.outlook_client_id", "")

    unconfigured = client.get("/api/v1/email/outlook/oauth/connect", headers=HEADERS)
    assert unconfigured.status_code == 400
    assert "CIOS_OUTLOOK_CLIENT_ID" in unconfigured.json()["message"]

    monkeypatch.setenv("CIOS_OUTLOOK_CLIENT_ID", "outlook-client-123")
    monkeypatch.setenv("CIOS_OUTLOOK_CLIENT_SECRET", "outlook-secret-xyz")
    monkeypatch.setenv("CIOS_OUTLOOK_TENANT", "common")

    conn_resp = client.get("/api/v1/email/outlook/oauth/connect", headers=HEADERS)
    assert conn_resp.status_code == 200, conn_resp.text
    auth_url = conn_resp.json()["authUrl"]
    parsed = urlparse(auth_url)
    assert parsed.netloc == "login.microsoftonline.com"
    assert "/common/oauth2/v2.0/authorize" in parsed.path
    qs = parse_qs(parsed.query)
    assert qs["response_type"] == ["code"]
    assert qs["client_id"] == ["outlook-client-123"]
    assert "offline_access" in qs["scope"][0]
    assert "Mail.Read" in qs["scope"][0]
    assert "User.Read" in qs["scope"][0]
    state = qs["state"][0]

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/v2.0/token"):
            body = request.content.decode("utf-8")
            assert "code=auth-code-999" in body
            return httpx.Response(
                200,
                json={
                    "token_type": "Bearer",
                    "access_token": "outlook-access-canary-1",
                    "refresh_token": "outlook-refresh-canary-1",
                    "expires_in": 3600,
                },
            )
        if request.url.path == "/v1.0/me":
            assert request.headers["Authorization"] == "Bearer outlook-access-canary-1"
            return httpx.Response(
                200,
                json={"mail": "Jane.Doe@outlook.example", "userPrincipalName": "jane@outlook.example"},
            )
        raise AssertionError(f"Unexpected URL: {request.url}")

    transport = httpx.MockTransport(_mock_handler)
    orig_client = httpx.Client

    def _fake_httpx_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_httpx_client)

    cb_resp = client.get(
        f"/api/v1/email/outlook/oauth/callback?code=auth-code-999&state={state}",
        follow_redirects=False,
    )
    assert cb_resp.status_code == 303, cb_resp.text
    assert cb_resp.headers["location"].endswith("/settings/email?outlook=connected")
    assert "outlook-access-canary-1" not in cb_resp.text
    assert "outlook-refresh-canary-1" not in cb_resp.text

    # Single-use StateStore: replaying the exact same state must fail with 400.
    replay_resp = client.get(
        f"/api/v1/email/outlook/oauth/callback?code=auth-code-999&state={state}",
        follow_redirects=False,
    )
    assert replay_resp.status_code == 400

    acc = (
        db.query(EmailAccount)
        .filter(EmailAccount.user_id == str(user.id), EmailAccount.provider == "outlook")
        .one()
    )
    assert acc.email_address == "jane.doe@outlook.example"
    assert acc.status == "connected"
    st_connected = client.get("/api/v1/email/status", headers=HEADERS).json()
    assert st_connected["connected"] is True
    assert st_connected["gmailConnected"] is False
    assert acc.vault_secret_key == email_secondary_secret_name(str(user.id), str(acc.id))
    stored_secret = get_secret(acc.vault_secret_key)
    assert stored_secret is not None
    assert json.loads(stored_secret)["refresh_token"] == "outlook-refresh-canary-1"

    disc_resp = client.post("/api/v1/email/outlook/disconnect", headers=HEADERS)
    assert disc_resp.status_code == 200, disc_resp.text
    assert disc_resp.json() == {"connected": False, "disconnected": 1}
    db.expire_all()
    db.refresh(acc)
    assert acc.status == "disconnected"
    assert acc.enabled is False
    assert not has_secret(acc.vault_secret_key)


# --- Full IMAP lifecycle: connect -> list -> test -> sync -> updates -> delete ---


def test_imap_full_lifecycle_sync_updates_and_delete_preserves_emails(client, db, user, monkeypatch):
    _mock_public_dns(monkeypatch)
    msg_bytes = (
        b"From: Acme Recruiting <talent@acme.example>\r\n"
        b"Subject: Interview invitation - Backend Engineer\r\n"
        b"Date: Tue, 02 Dec 2026 11:30:00 +0000\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"We would like to invite you to interview next week."
    )
    fake_imap = _FakeImapServer({42: msg_bytes})
    monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda *args, **kwargs: fake_imap)

    conn_resp = client.post(
        "/api/v1/email/imap/connect",
        headers=HEADERS,
        json={
            "email": "worker@imap.example",
            "host": "imap.example.com",
            "port": 993,
            "useSsl": True,
            "mailbox": "INBOX",
            "password": "imap-valid-password-1",
        },
    )
    assert conn_resp.status_code == 200, conn_resp.text
    acc = conn_resp.json()
    acc_id = acc["id"]
    assert acc["provider"] == "imap"
    assert acc["isConnected"] is True
    assert acc["needsReconnect"] is False

    list_resp = client.get("/api/v1/email/accounts", headers=HEADERS)
    assert list_resp.status_code == 200
    assert [item["id"] for item in list_resp.json()["items"]] == [acc_id]

    test_resp = client.post(f"/api/v1/email/imap/{acc_id}/test", headers=HEADERS)
    assert test_resp.status_code == 200
    assert test_resp.json() == {"ok": True, "status": "connected", "error": None}

    sync_resp = client.post(f"/api/v1/email/sync?account_id={acc_id}", headers=HEADERS)
    assert sync_resp.status_code == 202, sync_resp.text
    sync_body = sync_resp.json()
    assert sync_body["accountsSynced"] == 1
    assert sync_body["emailsProcessed"] == 1
    assert sync_body["updatesProposed"] == 1
    assert sync_body["updatesAwaitingConfirmation"] == 1
    assert sync_body["errors"] == []

    # General sync (without account_id) also aggregates enabled accounts & dedupes cleanly.
    all_sync = client.post("/api/v1/email/sync", headers=HEADERS)
    assert all_sync.status_code == 202, all_sync.text
    assert all_sync.json()["accountsSynced"] == 1

    updates_resp = client.get("/api/v1/email/updates", headers=HEADERS)
    assert updates_resp.status_code == 200, updates_resp.text
    updates = updates_resp.json()
    assert len(updates) == 1
    assert updates[0]["provider"] == "imap"
    assert updates[0]["kind"] == "interview"

    secret_key = email_secondary_secret_name(str(user.id), acc_id)
    assert has_secret(secret_key)

    del_resp = client.delete(f"/api/v1/email/accounts/{acc_id}", headers=HEADERS)
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json() == {"deleted": True, "id": acc_id}

    db.expire_all()
    assert db.query(EmailAccount).filter(EmailAccount.id == acc_id).count() == 0
    assert not has_secret(secret_key)

    # Kept Email rows survive with account_id set to NULL.
    kept_email = db.query(Email).filter(Email.user_id == str(user.id)).one()
    assert kept_email.provider == "imap"
    assert kept_email.account_id is None


# --- Multi-user IDOR & POST /api/v1/data/delete ----------------------------


def test_multi_user_idor_and_data_delete_cleans_email_accounts_and_vault(client, db, user):
    other = User(
        id=str(uuid.uuid4()),
        email="other-sec@cios.local",
        name="Other Sec User",
        auth_provider="local",
    )
    db.add(other)
    db.commit()
    other_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other.id))}"}

    own_acc_id = str(uuid.uuid4())
    own_secret_key = email_secondary_secret_name(str(user.id), own_acc_id)
    db.add(
        EmailAccount(
            id=own_acc_id,
            user_id=str(user.id),
            provider="imap",
            email_address="mine@example.com",
            imap_host="imap.example.com",
            imap_port=993,
            use_ssl=True,
            mailbox="INBOX",
            status="connected",
            enabled=True,
            vault_secret_key=own_secret_key,
        )
    )
    set_secret(own_secret_key, "my-secret-pw")

    other_acc_id = str(uuid.uuid4())
    other_secret_key = email_secondary_secret_name(str(other.id), other_acc_id)
    db.add(
        EmailAccount(
            id=other_acc_id,
            user_id=str(other.id),
            provider="imap",
            email_address="other@example.com",
            imap_host="imap.example.com",
            imap_port=993,
            use_ssl=True,
            mailbox="INBOX",
            status="connected",
            enabled=True,
            vault_secret_key=other_secret_key,
        )
    )
    set_secret(other_secret_key, "other-secret-pw")
    db.commit()

    # User A cannot list, test, sync, disconnect, or delete User B's account.
    listed = client.get("/api/v1/email/accounts", headers=HEADERS).json()["items"]
    assert [item["id"] for item in listed] == [own_acc_id]

    assert client.post(f"/api/v1/email/imap/{other_acc_id}/test", headers=HEADERS).status_code == 404
    assert client.post(f"/api/v1/email/sync?account_id={other_acc_id}", headers=HEADERS).status_code == 404
    assert (
        client.post(f"/api/v1/email/outlook/disconnect?account_id={other_acc_id}", headers=HEADERS).status_code
        == 404
    )
    assert client.delete(f"/api/v1/email/accounts/{other_acc_id}", headers=HEADERS).status_code == 404

    # Data delete removes User A's EmailAccount + email_secondary_* vault secret, leaving User B intact.
    del_all = client.post("/api/v1/data/delete", json={"confirm": True}, headers=HEADERS)
    assert del_all.status_code == 200, del_all.text
    assert del_all.json()["deleted"]["emailAccounts"] == 1
    assert not has_secret(own_secret_key)

    db.expire_all()
    assert db.query(EmailAccount).filter(EmailAccount.user_id == str(user.id)).count() == 0
    assert db.query(EmailAccount).filter(EmailAccount.id == other_acc_id).count() == 1
    assert get_secret(other_secret_key) == "other-secret-pw"

    # Other user can still list their own account unaffected.
    other_list = client.get("/api/v1/email/accounts", headers=other_headers)
    assert other_list.status_code == 200
    assert [item["id"] for item in other_list.json()["items"]] == [other_acc_id]

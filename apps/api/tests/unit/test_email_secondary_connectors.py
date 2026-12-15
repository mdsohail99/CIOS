"""Unit tests for Section 5.1 unified email_sync connectors, parser, and scheduler lease."""
from __future__ import annotations

import ast
import imaplib
import json
import logging
import socket
import threading
import traceback
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from _helpers import TestingSession, make_job
from sqlalchemy import delete

from src.core.state_store import InMemoryStateStore
from src.core.vault import email_secondary_secret_name, set_secret
from src.models.models import Application, Email, EmailAccount
from src.services.email_scheduler import EMAIL_SYNC_LEASE_NAME, run_scheduled_gmail_sync
from src.services.email_sync import (
    EmailAuthError,
    EmailConnectorError,
    EmailNotConfiguredError,
    EmailParser,
    GmailConnector,
    ImapConnector,
    ImapSecurityError,
    OutlookConnector,
    RawEmail,
    process_raw_email,
    sync_email_account_record,
)

EMAIL_SYNC_DIR = Path(__file__).resolve().parents[2] / "src" / "services" / "email_sync"


@pytest.fixture(autouse=True)
def _clean_email_accounts(db):
    db.execute(delete(EmailAccount))
    db.commit()
    yield
    db.execute(delete(EmailAccount))
    db.commit()


# --- OutlookConnector ------------------------------------------------------


def test_outlook_connector_fetch_and_html_extraction():
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        assert request.headers["Authorization"] == "Bearer access-tok-1"
        assert request.url.path == "/v1.0/me/messages"
        assert "$top" in request.url.params
        assert request.url.params["$orderby"] == "receivedDateTime desc"
        assert "bodyPreview" in request.url.params["$select"]
        assert "receivedDateTime ge 2026-12-01T00:00:00Z" in request.url.params["$filter"]
        return httpx.Response(
            200,
            json={
                "value": [
                    {
                        "id": "AAMk-1",
                        "subject": "Thank you for applying — Backend Engineer",
                        "from": {
                            "emailAddress": {
                                "name": "Acme Recruiting",
                                "address": "talent@acme.example",
                            }
                        },
                        "receivedDateTime": "2026-12-02T10:15:00Z",
                        "bodyPreview": "Preview text",
                        "body": {
                            "contentType": "html",
                            "content": "<html><body><p>We received your application.</p><script>bad()</script></body></html>",
                        },
                    },
                    {
                        "id": "AAMk-2",
                        "subject": "Follow up",
                        "from": {"emailAddress": {"address": "hr@beta.example"}},
                        "receivedDateTime": "2026-12-02T09:00:00Z",
                        "bodyPreview": "Could you please provide availability?",
                        "body": {"contentType": "text", "content": ""},
                    },
                ]
            },
        )

    connector = OutlookConnector(
        access_token="access-tok-1",
        refresh_token="refresh-tok-1",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        client_id="client-123",
        transport=httpx.MockTransport(handler),
    )
    emails, next_wm = connector.fetch_since(
        since=datetime(2026, 12, 1, 0, 0, tzinfo=UTC), limit=20
    )

    assert len(seen_requests) == 1
    assert len(emails) == 2
    assert emails[0].external_id == "AAMk-1"
    assert emails[0].provider == "outlook"
    assert emails[0].sender == "Acme Recruiting <talent@acme.example>"
    assert "We received your application." in emails[0].body_text
    assert "<script>" not in emails[0].body_text
    assert "bad()" not in emails[0].body_text
    assert emails[1].body_text == "Could you please provide availability?"
    assert next_wm == "2026-12-02T10:15:00Z"


def test_outlook_connector_token_refresh_and_401_to_auth_error():
    refreshed_tokens: list[str] = []
    calls: list[str] = []

    def refresh_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/oauth2/v2.0/token"):
            body = request.content.decode("utf-8")
            assert "grant_type=refresh_token" in body
            assert "Mail.Read" in body
            assert "offline_access" in body
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh-access-999",
                    "refresh_token": "fresh-refresh-999",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                },
            )
        assert request.headers["Authorization"] == "Bearer fresh-access-999"
        return httpx.Response(200, json={"value": []})

    connector = OutlookConnector(
        access_token="stale-access",
        refresh_token="CANARY_REFRESH_SECRET",
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
        client_id="client-123",
        transport=httpx.MockTransport(refresh_handler),
        on_token_refresh=lambda tok: refreshed_tokens.append(tok.access_token),
    )
    emails, _ = connector.fetch_since(since=None)
    assert emails == []
    assert refreshed_tokens == ["fresh-access-999"]
    assert calls == ["/common/oauth2/v2.0/token", "/v1.0/me/messages"]

    # 401 on both Graph and refresh must raise EmailAuthError without leaking token.
    def auth_fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_token"})

    failing = OutlookConnector(
        access_token="CANARY_OUTLOOK_ACCESS_XYZ",
        refresh_token="CANARY_OUTLOOK_REFRESH_XYZ",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        client_id="client-123",
        transport=httpx.MockTransport(auth_fail_handler),
    )
    with pytest.raises(EmailAuthError) as exc_info:
        failing.fetch_since(since=None)
    assert "CANARY_OUTLOOK_ACCESS_XYZ" not in str(exc_info.value)
    assert "CANARY_OUTLOOK_REFRESH_XYZ" not in str(exc_info.value)


def test_outlook_connector_missing_credentials_and_network_error():
    unconfigured = OutlookConnector(client_id="client-123")
    with pytest.raises(EmailNotConfiguredError):
        unconfigured.fetch_since(since=None)

    def net_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection reset", request=request)

    net_conn = OutlookConnector(
        access_token="tok-1",
        client_id="client-123",
        transport=httpx.MockTransport(net_fail),
    )
    with pytest.raises(EmailConnectorError):
        net_conn.health_check()


# --- ImapConnector ---------------------------------------------------------


class _FakeImapClient:
    def __init__(
        self,
        messages: dict[int, bytes] | None = None,
        *,
        fail_login_with: str | None = None,
    ) -> None:
        self.messages = messages or {}
        self.fail_login_with = fail_login_with
        self.select_calls: list[tuple[str, bool]] = []
        self.closed = False

    def login(self, user: str, password: str):
        if self.fail_login_with is not None:
            raise imaplib.IMAP4.error(self.fail_login_with)
        return ("OK", [b"Logged in"])

    def select(self, mailbox: str = "INBOX", readonly: bool = False):
        self.select_calls.append((mailbox, readonly))
        return ("OK", [str(len(self.messages)).encode("ascii")])

    def uid(self, command: str, *args):
        if command == "search":
            uid_list = " ".join(str(u) for u in sorted(self.messages)).encode("ascii")
            return ("OK", [uid_list])
        if command == "fetch":
            uid = int(args[0])
            raw = self.messages[uid]
            return ("OK", [(b"1 (RFC822)", raw)])
        raise AssertionError(f"Unexpected IMAP command: {command}")

    def close(self):
        self.closed = True

    def logout(self):
        return ("BYE", [b"Logout"])


def test_imap_connector_readonly_select_and_watermark():
    msg_10 = (
        b"From: old@example.com\r\n"
        b"Subject: Old mail\r\n"
        b"Date: Mon, 01 Dec 2026 08:00:00 +0000\r\n\r\n"
        b"Already processed"
    )
    msg_11 = (
        b"From: Acme Hiring <hiring@acme.example>\r\n"
        b"Subject: Interview invitation - Software Engineer\r\n"
        b"Date: Tue, 02 Dec 2026 11:30:00 +0000\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"We invite you to interview on December 10, 2026 at 10:00 AM UTC."
    )
    fake = _FakeImapClient({10: msg_10, 11: msg_11})
    connector = ImapConnector(
        host="imap.example.com",
        port=993,
        username="user@example.com",
        password="app-password-123",
        use_ssl=True,
        mailbox="INBOX",
        account_id="acc-imap-1",
        client_factory=lambda _h, _p: fake,
    )

    emails, next_wm = connector.fetch_since(since=None, watermark="10", limit=50)
    assert fake.select_calls == [("INBOX", True)]
    assert fake.closed is True
    assert len(emails) == 1
    assert emails[0].external_id == "imap:acc-imap-1:11"
    assert emails[0].uid == 11
    assert emails[0].provider == "imap"
    assert "invite you to interview" in emails[0].body_text
    assert next_wm == "11"


def test_imap_connector_canary_password_never_leaks_on_auth_failure(caplog):
    canary = "CANARY_PASS_999"
    fake = _FakeImapClient(
        fail_login_with=f"NO [AUTHENTICATIONFAILED] LOGIN alice {canary} failed"
    )
    connector = ImapConnector(
        host="imap.example.com",
        port=993,
        username="alice@example.com",
        password=canary,
        use_ssl=True,
        client_factory=lambda _h, _p: fake,
    )

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(EmailAuthError) as exc_info:
            connector.health_check()
        tb_text = traceback.format_exc()

    assert canary not in str(exc_info.value)
    assert canary not in tb_text
    assert canary not in caplog.text
    assert exc_info.value.args[0] == "IMAP authentication failed"


def test_imap_connector_rejects_port_143_and_loopback_before_socket(monkeypatch):
    socket_called = False

    def fail_if_socket(*_args, **_kwargs):
        nonlocal socket_called
        socket_called = True
        raise AssertionError("socket/IMAP4_SSL must not be called on invalid endpoint")

    monkeypatch.setattr(imaplib, "IMAP4_SSL", fail_if_socket)
    monkeypatch.setattr(socket, "getaddrinfo", fail_if_socket)

    bad_port = ImapConnector(
        host="imap.example.com",
        port=143,
        username="alice@example.com",
        password="secret",
        use_ssl=True,
    )
    with pytest.raises(ImapSecurityError):
        bad_port.fetch_since(since=None)
    assert socket_called is False

    bad_ssl = ImapConnector(
        host="imap.example.com",
        port=993,
        username="alice@example.com",
        password="secret",
        use_ssl=False,
    )
    with pytest.raises(ImapSecurityError):
        bad_ssl.health_check()
    assert socket_called is False

    bad_ssrf = ImapConnector(
        host="127.0.0.1",
        port=993,
        username="alice@example.com",
        password="secret",
        use_ssl=True,
    )
    with pytest.raises(ImapSecurityError):
        bad_ssrf.fetch_since(since=None)
    assert socket_called is False


# --- process_raw_email & monotonic status ----------------------------------


def test_process_raw_email_dedup_and_monotonic_status_update(db, user):
    job = make_job(db, title="Software Engineer", company="Acme Pty Ltd")
    app_row = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status="applied",
        mode="review",
    )
    db.add(app_row)
    db.commit()

    # Gmail raw id preserved + Outlook/IMAP prefixed + deduped cleanly.
    gmail_raw = RawEmail(
        external_id="gmail-msg-1",
        provider="gmail",
        subject="Thank you for applying — Software Engineer",
        sender="talent@acme.example",
        received_at=datetime.now(UTC),
        body_text="We received your application at Acme Pty Ltd.",
    )
    row1, created1, updated1 = process_raw_email(db, user, gmail_raw, provider="gmail")
    assert row1 is not None
    assert row1.gmail_id == "gmail-msg-1"
    assert row1.provider == "gmail"
    assert row1.application_id == app_row.id
    assert created1 is True
    assert updated1 is True
    db.refresh(app_row)
    assert app_row.status == "acknowledged"

    # Re-processing same gmail_id dedupes.
    row1_dup, created1_dup, updated1_dup = process_raw_email(
        db, user, gmail_raw, provider="gmail"
    )
    assert row1_dup is not None and row1_dup.id == row1.id
    assert created1_dup is False
    assert updated1_dup is False

    # Outlook interview email sets proposal but never auto-applies interview without confirmation.
    outlook_raw = RawEmail(
        external_id="AAMk-outlook-9",
        provider="outlook",
        subject="Interview invitation — Software Engineer",
        sender="recruiting@acme.example",
        received_at=datetime.now(UTC),
        body_text="Invite you to interview next week.",
    )
    row2, created2, updated2 = process_raw_email(
        db, user, outlook_raw, provider="outlook", account_id=None
    )
    assert row2 is not None
    assert row2.gmail_id == "outlook:AAMk-outlook-9"
    assert row2.provider == "outlook"
    assert row2.status_proposed == "interview"
    assert created2 is True
    assert updated2 is False
    db.refresh(app_row)
    assert app_row.status == "acknowledged"

    # Advance application to interview, then ensure an IMAP acknowledgement never downgrades it.
    app_row.status = "interview"
    db.commit()
    imap_raw = RawEmail(
        external_id="77",
        provider="imap",
        subject="Thank you for applying",
        sender="talent@acme.example",
        received_at=datetime.now(UTC),
        body_text="Application received.",
        uid=77,
    )
    row3, created3, updated3 = process_raw_email(
        db, user, imap_raw, provider="imap", account_id="acc-99"
    )
    assert row3 is not None
    assert row3.gmail_id == "imap:acc-99:77"
    assert row3.provider == "imap"
    assert row3.account_id == "acc-99"
    assert created3 is True
    assert updated3 is False
    db.refresh(app_row)
    assert app_row.status == "interview"


# --- sync_email_account_record & scheduler leader lease --------------------


def test_sync_email_account_record_isolates_auth_error_with_redaction(db, user):
    canary = "CANARY_IMAP_SECRET_777"
    acc_bad = EmailAccount(
        id=str(uuid.uuid4()),
        user_id=user.id,
        provider="imap",
        email_address="bad@example.com",
        imap_host="imap.example.com",
        imap_port=993,
        use_ssl=True,
        mailbox="INBOX",
        status="connected",
        enabled=True,
        vault_secret_key=email_secondary_secret_name(str(user.id), "acc-bad"),
    )
    acc_good = EmailAccount(
        id=str(uuid.uuid4()),
        user_id=user.id,
        provider="outlook",
        email_address="good@example.com",
        status="connected",
        enabled=True,
        vault_secret_key=email_secondary_secret_name(str(user.id), "acc-good"),
    )
    db.add_all([acc_bad, acc_good])
    db.commit()

    set_secret(acc_bad.vault_secret_key, canary)

    class _BadConnector:
        def fetch_since(self, since, watermark=None, limit=50):
            raise EmailAuthError(f"IMAP login failed with {canary}")

    class _GoodConnector:
        def fetch_since(self, since, watermark=None, limit=50):
            return (
                [
                    RawEmail(
                        external_id="out-1",
                        provider="outlook",
                        subject="Shortlisted for role",
                        sender="jobs@acme.example",
                        received_at=datetime.now(UTC),
                        body_text="You have been shortlisted.",
                    )
                ],
                "2026-12-03T00:00:00Z",
            )

    res_bad = sync_email_account_record(db, user, acc_bad, connector=_BadConnector())
    assert res_bad["status"] == "reconnect_required"
    assert res_bad["error"] is not None
    assert canary not in res_bad["error"]
    db.refresh(acc_bad)
    assert acc_bad.status == "reconnect_required"
    assert acc_bad.last_error is not None and canary not in acc_bad.last_error

    res_good = sync_email_account_record(db, user, acc_good, connector=_GoodConnector())
    assert res_good["status"] == "connected"
    assert res_good["emailsProcessed"] == 1
    db.refresh(acc_good)
    assert acc_good.watermark == "2026-12-03T00:00:00Z"
    assert acc_good.last_sync_at is not None
    assert db.query(Email).filter(Email.account_id == acc_good.id).count() == 1


def test_scheduler_leader_lease_blocks_concurrent_replica(db, user):
    store = InMemoryStateStore()
    assert store.acquire_lease(EMAIL_SYNC_LEASE_NAME, "other-replica", 60.0) is True

    skipped_result = run_scheduled_gmail_sync(
        session_factory=TestingSession,
        state_store=store,
        owner_id="replica-2",
    )
    assert skipped_result == {"leased": False, "usersSynced": 0, "usersSkipped": 0}

    store.release_lease(EMAIL_SYNC_LEASE_NAME, "other-replica")

    # Now verify lease is acquired during run and released cleanly afterwards.
    entered = threading.Event()
    release_run = threading.Event()

    acc = EmailAccount(
        id=str(uuid.uuid4()),
        user_id=user.id,
        provider="outlook",
        email_address="user@outlook.example",
        status="connected",
        enabled=True,
        vault_secret_key=email_secondary_secret_name(str(user.id), "acc-lease"),
    )
    db.add(acc)
    db.commit()
    set_secret(
        acc.vault_secret_key,
        json.dumps({"access_token": "tok-lease", "refresh_token": "ref-lease"}),
    )

    from src.services import email_sync as email_sync_pkg

    orig_sync = email_sync_pkg.sync_email_account_record

    def slow_sync(s_db, s_user, s_acc, **kwargs):
        entered.set()
        release_run.wait(timeout=5.0)
        return {
            "accountId": str(s_acc.id),
            "provider": s_acc.provider,
            "emailsProcessed": 0,
            "error": None,
        }

    email_sync_pkg.sync_email_account_record = slow_sync
    results: list[dict] = []
    try:
        t1 = threading.Thread(
            target=lambda: results.append(
                run_scheduled_gmail_sync(
                    session_factory=TestingSession,
                    state_store=store,
                    owner_id="replica-1",
                )
            )
        )
        t1.start()
        assert entered.wait(timeout=5.0)
        concurrent = run_scheduled_gmail_sync(
            session_factory=TestingSession,
            state_store=store,
            owner_id="replica-2",
        )
        assert concurrent == {"leased": False, "usersSynced": 0, "usersSkipped": 0}
        release_run.set()
        t1.join(timeout=5.0)
    finally:
        email_sync_pkg.sync_email_account_record = orig_sync

    assert results == [{"usersSynced": 1, "usersSkipped": 0}]
    # Lease must be released so a subsequent replica can acquire it.
    assert store.acquire_lease(EMAIL_SYNC_LEASE_NAME, "replica-3", 60.0) is True
    store.release_lease(EMAIL_SYNC_LEASE_NAME, "replica-3")


# --- Static checks (ADR-012) -----------------------------------------------


def test_email_sync_package_contains_zero_mock_email_generators():
    forbidden_name_tokens = ("mock_email", "fake_email", "demo_email", "sample_emails", "dummy_email")
    for py_file in sorted(EMAIL_SYNC_DIR.glob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                lower = node.name.lower()
                assert not any(tok in lower for tok in forbidden_name_tokens), (
                    f"Forbidden mock generator {node.name} in {py_file.name}"
                )
            elif isinstance(node, ast.Name):
                lower = node.id.lower()
                assert not any(tok in lower for tok in forbidden_name_tokens), (
                    f"Forbidden mock reference {node.id} in {py_file.name}"
                )


def test_email_parser_delegates_to_gmail_sync_classify():
    parser = EmailParser()
    raw = RawEmail(
        external_id="m1",
        provider="imap",
        subject="Job offer — Senior Engineer",
        sender="hr@acme.example",
        received_at=datetime.now(UTC),
        body_text="We are pleased to offer you the position.",
    )
    parsed = parser.parse(raw)
    assert parsed.kind == "offer"
    assert parsed.status_proposed == "offer"
    assert parsed.company_guess == "Acme"


def test_gmail_connector_fetches_with_injected_service():
    class _Call:
        def __init__(self, payload):
            self._payload = payload

        def execute(self):
            return self._payload

    class _FakeService:
        def users(self):
            return self

        def messages(self):
            return self

        def list(self, userId=None, maxResults=None):
            return _Call({"messages": [{"id": "g-1"}]})

        def get(self, userId=None, id=None, format=None):
            return _Call(
                {
                    "id": id,
                    "snippet": "Application received",
                    "payload": {
                        "headers": [
                            {"name": "Subject", "value": "Thank you for applying"},
                            {"name": "From", "value": "jobs@acme.example"},
                        ]
                    },
                }
            )

    connector = GmailConnector(service=_FakeService())
    connector.health_check()
    emails, wm = connector.fetch_since(since=datetime.now(UTC), limit=10)
    assert len(emails) == 1
    assert emails[0].external_id == "g-1"
    assert emails[0].provider == "gmail"
    assert wm == "g-1"


def test_outlook_connector_reads_env_client_secret_during_refresh(monkeypatch):
    seen_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/v2.0/token"):
            seen_bodies.append(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={"access_token": "env-access-1", "refresh_token": "env-ref-1", "expires_in": 3600},
            )
        return httpx.Response(200, json={"value": []})

    monkeypatch.delenv("CIOS_SECRET_OUTLOOK_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("CIOS_OUTLOOK_CLIENT_ID", "env-cid-51")
    monkeypatch.setenv("CIOS_OUTLOOK_CLIENT_SECRET", "env-csec-51")

    connector = OutlookConnector(
        access_token="expired",
        refresh_token="ref-env-51",
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
        transport=httpx.MockTransport(handler),
    )
    assert connector.client_id == "env-cid-51"
    assert connector.client_secret == "env-csec-51"
    connector.fetch_since(since=None)
    assert len(seen_bodies) == 1
    assert "client_id=env-cid-51" in seen_bodies[0]
    assert "client_secret=env-csec-51" in seen_bodies[0]

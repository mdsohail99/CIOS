"""Channels plugin (Section 4.3) unit & security tests.

Verifies:
1. Empty allowed_telegram_user_id / allowed_whatsapp_jid fails closed
   (not_configured, zero HTTP calls, all inbound updates dropped).
2. Unauthorized sender ID / JID is rejected, drops cleanly, and writes
   channels.unauthorized_sender audit row.
3. Single-use StateStore CAS approval nonce succeeds ONCE under concurrent
   double-tap (`asyncio.gather` + per-app lock) and rejects replays
   (`already_consumed`), calling core verified `submit_application`.
4. Telegram bot URL tokens (`/bot<id>:<secret>/getUpdates`) are scrubbed in
   all logs, HTTP responses, and error details.
5. Media paths escaping canonical `ArtifactStorage` root or exceeding 16 MB
   raise `ValueError` in `WhatsAppGateway.send_media` & `TelegramTransport`
   and return HTTP 422 from `/api/v1/channels/whatsapp/send-media`.
6. `StateStore` leader lease prevents two Telegram pollers from running
   simultaneously (`409 Conflict` cloud protection).
7. Disabling `channels` returns `403` on every `/api/v1/channels/*` route
   and re-enabling restores access.
8. Account deletion (`POST /api/v1/data/delete`) erases per-user channel
   vault secrets (`telegram`, `whatsapp`, `meta_cloud`) cleanly.
9. WhatsApp QR pairing publishes `channels.whatsapp_pair_requested` and opens
   a Browser Viewport session (`https://web.whatsapp.com`) with ZERO `nod`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import uuid
from pathlib import Path

import httpx
import pytest
from _helpers import HEADERS, make_job

from src.core.config import settings as app_settings
from src.core.event_bus import reset as reset_event_bus
from src.core.plugins import get_registry
from src.core.redaction import redact_text
from src.core.state_store import InMemoryStateStore
from src.core.storage import get_artifact_storage, reset_artifact_storage
from src.core.subscribers import register_all_subscribers
from src.core.vault import channel_secret_name, delete_secret, get_secret, set_secret
from src.models.models import Application, AuditLog
from src.plugins.agent import browser_store
from src.plugins.channels.services import cards as card_store
from src.plugins.channels.services.dispatcher import ChannelDispatcher, ChannelPoller
from src.plugins.channels.services.telegram import (
    TelegramTransport,
    acquire_poller_lease,
    release_poller_lease,
)
from src.plugins.channels.services.whatsapp_gateway import (
    MAX_MEDIA_BYTES,
    MetaCloudWhatsAppAdapter,
    PlaywrightWhatsAppAdapter,
    get_whatsapp_gateway,
)


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(app_settings, "vault_backend", "dpapi")
    reset_artifact_storage()
    yield tmp_path
    reset_artifact_storage()


def _make_pending_app(db, user, *, status: str = "ready-to-submit") -> Application:
    job = make_job(db, title="Platform Engineer", company="Nordic Systems")
    app = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status=status,
        mode="review",
    )
    db.add(app)
    db.commit()
    return app


def test_empty_allowlists_fail_closed_zero_network_calls(db, user, isolated_env):
    called = False

    def _fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"ok": True, "result": []})

    tg = TelegramTransport(
        token="123456:SECRETTOKEN999",
        allowed_user_id="",
        http_transport=httpx.MockTransport(_fail_if_called),
    )
    assert tg.configured is False
    assert tg.state == "not_configured"
    assert tg.is_allowed("123456") is False

    poll_res = asyncio.run(tg.poll())
    assert poll_res["ok"] is False and poll_res["reason"] == "not_configured"
    assert called is False

    wa = PlaywrightWhatsAppAdapter(allowed_whatsapp_jid="", user_id=str(user.id))
    assert wa.configured is False
    assert wa.state == "not_configured"
    assert wa.is_allowed("15550001111@s.whatsapp.net") is False
    wa_poll = asyncio.run(wa.poll_updates())
    assert wa_poll["ok"] is False and wa_poll["reason"] == "not_configured"

    # Spoofed inbound update / message when allowlists are unset drops safely.
    app = _make_pending_app(db, user)
    store = InMemoryStateStore()
    dispatcher = ChannelDispatcher(store=store)
    card = card_store.create_card(
        app.id,
        user_id=str(user.id),
        company="Nordic Systems",
        role="Platform Engineer",
        status=app.status,
        store=store,
    )
    tg_drop = asyncio.run(
        dispatcher.process_telegram_update(
            db,
            user,
            {"update_id": 1, "callback_query": {"id": "q1", "from": {"id": 999999}, "data": f"ap:{card['nonce']}"}},
        )
    )
    assert tg_drop == {"ok": False, "reason": "not_configured", "dropped": True}

    wa_drop = asyncio.run(
        dispatcher.process_whatsapp_message(
            db,
            user,
            {"from": "15550001111@s.whatsapp.net", "text": f"AP {card['short_code']}"},
        )
    )
    assert wa_drop == {"ok": False, "reason": "not_configured", "dropped": True}
    db.refresh(app)
    assert app.status == "ready-to-submit"


def test_unauthorized_sender_rejected_and_audit_logged(db, user, isolated_env):
    app = _make_pending_app(db, user)
    set_secret(channel_secret_name(str(user.id), "telegram"), "111222:VALIDTOKEN12345")
    get_registry().set_plugin_config(
        db,
        str(user.id),
        "channels",
        {"allowed_telegram_user_id": "424242", "allowed_whatsapp_jid": "15551112222@s.whatsapp.net"},
        updated_by=f"user:{user.id}",
    )
    db.commit()

    store = InMemoryStateStore()
    dispatcher = ChannelDispatcher(store=store)
    card = card_store.create_card(
        app.id,
        user_id=str(user.id),
        company="Nordic Systems",
        role="Platform Engineer",
        status=app.status,
        store=store,
    )

    tg_res = asyncio.run(
        dispatcher.process_telegram_update(
            db,
            user,
            {
                "update_id": 2,
                "callback_query": {"id": "q2", "from": {"id": 999999}, "data": f"ap:{card['nonce']}"},
            },
        )
    )
    assert tg_res == {"ok": False, "reason": "unauthorized_sender", "dropped": True}

    wa_res = asyncio.run(
        dispatcher.process_whatsapp_message(
            db,
            user,
            {"from": "15559998888@s.whatsapp.net", "text": f"AP {card['short_code']}"},
        )
    )
    assert wa_res == {"ok": False, "reason": "unauthorized_sender", "dropped": True}

    db.refresh(app)
    assert app.status == "ready-to-submit"
    audits = db.query(AuditLog).filter(AuditLog.action == "channels.unauthorized_sender").all()
    assert len(audits) == 2


def test_concurrent_double_tap_cas_succeeds_once_and_rejects_replay(db, user, isolated_env):
    from src.core import channel_bridge

    app = _make_pending_app(db, user)
    app.mode = "auto"
    db.commit()
    set_secret(channel_secret_name(str(user.id), "telegram"), "111222:VALIDTOKEN12345")
    get_registry().set_plugin_config(
        db,
        str(user.id),
        "channels",
        {"allowed_telegram_user_id": "424242"},
        updated_by=f"user:{user.id}",
    )
    db.commit()

    channel_bridge.register_live_session_resolver(lambda _aid, _uid: object())
    channel_bridge.register_validated_submit_runner(
        lambda _sess: (True, {"confirmed": True, "verified": True, "reference_number": "TG-99"}, None)
    )

    store = InMemoryStateStore()
    dispatcher = ChannelDispatcher(store=store)
    card = card_store.create_card(
        app.id,
        user_id=str(user.id),
        company="Nordic Systems",
        role="Platform Engineer",
        status=app.status,
        store=store,
    )

    async def _hammer():
        return await asyncio.gather(
            *[
                dispatcher.handle_tap(
                    db,
                    user,
                    f"ap:{card['nonce']}",
                    sender_id="424242",
                    channel="telegram",
                )
                for _ in range(5)
            ]
        )

    try:
        outcomes = asyncio.run(_hammer())
        winners = [o for o in outcomes if o.get("ok") is True]
        losers = [o for o in outcomes if o.get("ok") is False]
        assert len(winners) == 1
        assert winners[0]["action"] == "approved"
        assert winners[0]["status"] == "applied"
        assert len(losers) == 4
        assert all(o.get("reason") == card_store.ALREADY_CONSUMED for o in losers)

        db.refresh(app)
        assert app.status == "applied"
        assert app.applied_at is not None

        # Replay via HTTP /tap must also refuse.
        from src.plugins.channels.router import _build_status  # noqa: F401
        replay = asyncio.run(
            dispatcher.handle_tap(
                db, user, f"ap:{card['nonce']}", sender_id="424242", channel="telegram"
            )
        )
        assert replay["ok"] is False and replay["reason"] == card_store.ALREADY_CONSUMED
    finally:
        channel_bridge.reset()


def test_reject_tap_consumes_card_without_submitting(db, user, isolated_env):
    app = _make_pending_app(db, user)
    store = InMemoryStateStore()
    dispatcher = ChannelDispatcher(store=store)
    card = card_store.create_card(
        app.id,
        user_id=str(user.id),
        company="Nordic Systems",
        role="Platform Engineer",
        status=app.status,
        store=store,
    )
    res = asyncio.run(dispatcher.handle_tap(db, user, f"rj:{card['nonce']}", channel="telegram"))
    assert res["ok"] is True and res["action"] == "rejected"
    db.refresh(app)
    assert app.status == "ready-to-submit"
    replay = asyncio.run(dispatcher.handle_tap(db, user, f"ap:{card['nonce']}", channel="telegram"))
    assert replay["ok"] is False and replay["reason"] == card_store.ALREADY_CONSUMED


def test_telegram_url_token_redacted_in_errors_logs_and_api_responses(
    client, db, user, isolated_env, caplog, monkeypatch
):
    secret = "123456:SECRETTOKEN999"
    url = f"https://api.telegram.org/bot{secret}/getUpdates"
    assert secret not in redact_text(url)

    def _boom_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed reaching {request.url}", request=request)

    tg = TelegramTransport(
        token=secret,
        allowed_user_id="424242",
        http_transport=httpx.MockTransport(_boom_transport),
    )
    caplog.set_level(logging.WARNING)
    poll_res = asyncio.run(tg.poll())
    assert poll_res["ok"] is False
    assert secret not in json.dumps(poll_res)
    assert secret not in caplog.text

    # Test HTTP API /telegram/config & /telegram/test never expose secret.
    cfg_resp = client.post(
        "/api/v1/channels/telegram/config",
        json={"allowedUserId": "424242", "chatId": "424242", "botToken": secret},
        headers=HEADERS,
    )
    assert cfg_resp.status_code == 200
    assert secret not in cfg_resp.text
    assert cfg_resp.json()["telegram"]["hasToken"] is True

    class _LeakyTransport(TelegramTransport):
        def __init__(self, **kw):
            super().__init__(
                token=secret,
                allowed_user_id="424242",
                chat_id="424242",
                http_transport=httpx.MockTransport(
                    lambda req: httpx.Response(
                        401,
                        json={"ok": False, "description": f"Unauthorized for {req.url}"},
                    )
                ),
            )

    monkeypatch.setattr(
        ChannelDispatcher,
        "build_telegram_transport",
        lambda self, _db, _uid: _LeakyTransport(),
    )
    test_resp = client.post("/api/v1/channels/telegram/test", headers=HEADERS)
    assert test_resp.status_code == 200
    assert test_resp.json()["ok"] is False
    assert secret not in test_resp.text
    assert secret not in caplog.text


def test_telegram_config_rejects_malformed_values_before_save(client, db, user, isolated_env):
    """Malformed Telegram config returns 422 and never saves partial updates."""
    for payload in (
        {"allowedUserId": "not-a-number"},
        {"allowedUserId": "0"},
        {"chatId": "abc"},
        {"chatId": "@a"},
        {"botToken": "not-a-token"},
        {"botToken": "12345:short"},
    ):
        r = client.post("/api/v1/channels/telegram/config", json=payload, headers=HEADERS)
        assert r.status_code == 422, (payload, r.text)

    # Mixed valid + invalid payload must not persist the valid field either.
    mixed = client.post(
        "/api/v1/channels/telegram/config",
        json={"allowedUserId": "424242", "chatId": "abc"},
        headers=HEADERS,
    )
    assert mixed.status_code == 422
    status = client.get("/api/v1/channels/status", headers=HEADERS).json()
    assert status["telegram"]["configured"] is False
    assert status["telegram"]["allowedUserId"] is None

    good = client.post(
        "/api/v1/channels/telegram/config",
        json={"allowedUserId": "424242", "chatId": "@mychannel", "botToken": "111222:VALIDTOKEN12345"},
        headers=HEADERS,
    )
    assert good.status_code == 200, good.text
    assert "VALIDTOKEN12345" not in good.text


def test_telegram_httpx_info_logs_redact_url_token(caplog):
    secret = "123456:SECRETTOKEN999"

    def _ok_transport(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": []})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    tg = TelegramTransport(
        token=secret,
        allowed_user_id="424242",
        chat_id="424242",
        http_transport=httpx.MockTransport(_ok_transport),
    )

    caplog.set_level(logging.INFO)
    caplog.set_level(logging.INFO, logger="httpx")

    poll_res = asyncio.run(tg.poll())
    send_res = asyncio.run(tg.send("424242", "Approval card check"))

    assert poll_res["ok"] is True
    assert send_res["ok"] is True
    assert secret not in caplog.text
    assert "[REDACTED:token]" in caplog.text


def test_media_root_escape_and_over_16mb_rejected(client, db, user, isolated_env):
    wa = PlaywrightWhatsAppAdapter(allowed_whatsapp_jid="15550001111@s.whatsapp.net", user_id=str(user.id))
    meta = MetaCloudWhatsAppAdapter(
        access_token="meta-tok", phone_number_id="123", allowed_whatsapp_jid="15550001111"
    )
    tg = TelegramTransport(token="123:ABC", allowed_user_id="424242")

    root = get_artifact_storage().root
    outside = isolated_env / "outside_secret.pdf"
    outside.write_bytes(b"%PDF-1.4\nsecret")
    escape_rel = root / ".." / "outside_secret.pdf"

    for bad_path in (
        escape_rel,
        outside,
        Path("../../../Windows/win.ini"),
        str(root / ".." / ".." / "Windows" / "win.ini"),
    ):
        with pytest.raises(ValueError):
            asyncio.run(wa.send_media("15550001111", bad_path))
        with pytest.raises(ValueError):
            asyncio.run(meta.send_media("15550001111", bad_path))
        with pytest.raises(ValueError):
            asyncio.run(tg.send_document("424242", bad_path))

    # Over 16 MB file inside canonical root MUST be rejected cleanly.
    big_file = root / "users" / str(user.id) / "too_big.pdf"
    big_file.parent.mkdir(parents=True, exist_ok=True)
    with open(big_file, "wb") as fh:
        fh.seek(MAX_MEDIA_BYTES + 1024)
        fh.write(b"\x00")

    with pytest.raises(ValueError, match="too_large|file_too_large"):
        asyncio.run(wa.send_media("15550001111", big_file))
    with pytest.raises(ValueError, match="too_large|file_too_large"):
        asyncio.run(tg.send_document("424242", big_file))

    # HTTP route maps ValueError -> 422
    client.post(
        "/api/v1/channels/whatsapp/config",
        json={"adapter": "playwright", "allowedJid": "15550001111@s.whatsapp.net"},
        headers=HEADERS,
    )
    r_outside = client.post(
        "/api/v1/channels/whatsapp/send-media",
        json={"filePath": str(outside)},
        headers=HEADERS,
    )
    assert r_outside.status_code == 422

    r_big = client.post(
        "/api/v1/channels/whatsapp/send-media",
        json={"filePath": str(big_file)},
        headers=HEADERS,
    )
    assert r_big.status_code == 422

    # Cross-user IDOR guard: User A MUST NOT exfiltrate User B's file inside ArtifactStorage.
    other_user_file = root / "users" / "other-victim-uid" / "documents" / "resume" / "r1" / "export.pdf"
    other_user_file.parent.mkdir(parents=True, exist_ok=True)
    other_user_file.write_bytes(b"%PDF-1.4\nvictim-resume")

    r_cross = client.post(
        "/api/v1/channels/whatsapp/send-media",
        json={"filePath": str(other_user_file)},
        headers=HEADERS,
    )
    assert r_cross.status_code == 422
    assert "path_outside_allowed_roots" in r_cross.text

    tg_scoped = TelegramTransport(token="1:t", allowed_user_id="42", user_id=str(user.id))
    with pytest.raises(ValueError, match="path_outside_allowed_roots"):
        asyncio.run(tg_scoped.send_document("42", other_user_file))


def test_statestore_leader_lease_prevents_concurrent_pollers(db, user, isolated_env):
    store = InMemoryStateStore()
    assert acquire_poller_lease("replica-a", store=store, ttl_seconds=30.0) is True
    assert acquire_poller_lease("replica-b", store=store, ttl_seconds=30.0) is False

    poller_a = ChannelPoller(owner_id="replica-a", store=store)
    poller_b = ChannelPoller(owner_id="replica-b", store=store)
    res_a = asyncio.run(poller_a.poll_once(db, user_id=str(user.id)))
    assert res_a["ok"] is True
    res_b = asyncio.run(poller_b.poll_once(db, user_id=str(user.id)))
    assert res_b == {"ok": False, "reason": "lease_held", "polled": 0}

    assert release_poller_lease("replica-a", store=store) is True
    assert acquire_poller_lease("replica-b", store=store, ttl_seconds=30.0) is True


def test_manual_telegram_poll_releases_lease_persists_offset_and_blocks_unknown_resubmit(
    client, db, user, isolated_env, monkeypatch
):
    seen_offsets: list[int | None] = []

    class _FakeTg(TelegramTransport):
        def __init__(self):
            super().__init__(token="1:tok", allowed_user_id="42", chat_id="42", user_id=str(user.id))

        async def poll(self, offset=None, **kw):
            seen_offsets.append(offset)
            return {"ok": True, "updates": [{"update_id": 100}] if offset is None else []}

    monkeypatch.setattr(ChannelDispatcher, "build_telegram_transport", lambda self, _db, _uid: _FakeTg())

    # Two consecutive manual /telegram/poll calls succeed (no 35s lease leak) & advance offset via StateStore
    r1 = client.post("/api/v1/channels/telegram/poll", headers=HEADERS).json()
    r2 = client.post("/api/v1/channels/telegram/poll", headers=HEADERS).json()
    assert r1["ok"] is True and r2["ok"] is True
    assert seen_offsets == [None, 101]

    # /channels/tap with senderId=None refuses when channel is unconfigured
    monkeypatch.undo()
    unconf = client.post("/api/v1/channels/tap", json={"data": "ap:abc", "channel": "whatsapp"}, headers=HEADERS).json()
    assert unconf["ok"] is False and unconf["reason"] == "not_configured"

    # submission-unknown is refused by channel tap (no duplicate resubmit)
    app = _make_pending_app(db, user)
    app.status = "submission-unknown"
    db.commit()
    store = InMemoryStateStore()
    disp = ChannelDispatcher(store=store)
    card = card_store.create_card(app.id, user_id=str(user.id), company="Co", role="Eng", status=app.status, store=store)
    tap_res = asyncio.run(disp.handle_tap(db, user, f"ap:{card['nonce']}"))
    assert tap_res["ok"] is False and tap_res["reason"] == "not_pending_submit"


def test_disabling_channels_returns_403_on_all_routes(client, db, user, isolated_env):
    app = _make_pending_app(db, user)
    client.post("/api/v1/plugins/channels/toggle", json={"enabled": False}, headers=HEADERS)
    try:
        routes = [
            ("GET", "/api/v1/channels/status", None),
            ("POST", "/api/v1/channels/telegram/config", {"allowedUserId": "1"}),
            ("DELETE", "/api/v1/channels/telegram/token", None),
            ("POST", "/api/v1/channels/telegram/test", None),
            ("POST", "/api/v1/channels/telegram/poll", None),
            ("POST", "/api/v1/channels/propose", {"applicationId": app.id}),
            ("POST", "/api/v1/channels/tap", {"data": "ap:missing"}),
            ("POST", "/api/v1/channels/whatsapp/config", {"allowedJid": "1"}),
            ("POST", "/api/v1/channels/whatsapp/pair", None),
            ("GET", "/api/v1/channels/whatsapp/pairing", None),
            ("POST", "/api/v1/channels/whatsapp/disconnect", None),
            ("POST", "/api/v1/channels/whatsapp/send-media", {"filePath": "x.pdf"}),
        ]
        for method, path, payload in routes:
            resp = client.request(method, path, json=payload, headers=HEADERS)
            assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}"
            assert resp.json()["code"] == "FORBIDDEN"
    finally:
        client.post("/api/v1/plugins/channels/toggle", json={"enabled": True}, headers=HEADERS)

    assert client.get("/api/v1/channels/status", headers=HEADERS).status_code == 200


def test_account_deletion_erases_channel_vault_secrets(client, db, isolated_env):
    r_a = client.post(
        "/auth/register",
        json={"email": "chan-del-a@example.com", "password": "Password12345", "name": "Chan A"},
    )
    assert r_a.status_code == 201
    tok_a = r_a.json()["accessToken"]
    uid_a = r_a.json()["user"]["id"]
    client.cookies.clear()

    r_b = client.post(
        "/auth/register",
        json={"email": "chan-del-b@example.com", "password": "Password12345", "name": "Chan B"},
    )
    assert r_b.status_code == 201
    uid_b = r_b.json()["user"]["id"]
    client.cookies.clear()

    for ch in ("telegram", "whatsapp", "meta_cloud"):
        set_secret(channel_secret_name(uid_a, ch), f"sec-a-{ch}")
        set_secret(channel_secret_name(uid_b, ch), f"sec-b-{ch}")

    try:
        del_resp = client.post(
            "/api/v1/data/delete",
            json={"confirm": True},
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert del_resp.status_code == 200
        for ch in ("telegram", "whatsapp", "meta_cloud"):
            assert get_secret(channel_secret_name(uid_a, ch)) is None
            assert get_secret(channel_secret_name(uid_b, ch)) == f"sec-b-{ch}"
    finally:
        for uid in (uid_a, uid_b):
            for ch in ("telegram", "whatsapp", "meta_cloud"):
                delete_secret(channel_secret_name(uid, ch))


def test_whatsapp_qr_pair_opens_browser_viewport_and_zero_nod(client, db, user, isolated_env, monkeypatch):
    # Prevent live Playwright launch on headless test runner while verifying session registration
    monkeypatch.setenv("CIOS_LIVE_BROWSER", "0")
    reset_event_bus()
    register_all_subscribers(get_registry())
    try:
        cfg = client.post(
            "/api/v1/channels/whatsapp/config",
            json={"adapter": "playwright", "allowedJid": "15550001111@s.whatsapp.net"},
            headers=HEADERS,
        )
        assert cfg.status_code == 200
        assert cfg.json()["whatsapp"]["adapter"] == "playwright"

        pair = client.post("/api/v1/channels/whatsapp/pair", headers=HEADERS)
        assert pair.status_code == 200, pair.text
        data = pair.json()
        assert data["state"] == "pairing"
        assert data["adapter"] == "playwright"
        assert data["browserRunId"]

        session = browser_store.get(data["browserRunId"])
        assert session is not None
        assert session.user_id == user.id
        assert session.current_url == "https://web.whatsapp.com"
        assert "WhatsApp" in session.job_title
        browser_store.close_session(session.run_id)
    finally:
        reset_event_bus()

    # Clean swap to Meta Cloud gateway
    meta_gw = get_whatsapp_gateway("meta_cloud", access_token="m-tok", phone_number_id="123", allowed_whatsapp_jid="1555")
    assert meta_gw.adapter_name == "meta_cloud" and meta_gw.configured is True

    # Zero `nod` references anywhere in channels plugin source tree
    channels_dir = pathlib.Path(__file__).resolve().parents[2] / "src" / "plugins" / "channels"
    for py_file in channels_dir.rglob("*.py"):
        assert "nod" not in py_file.read_text(encoding="utf-8").lower(), py_file


def test_telegram_and_whatsapp_route_freeform_messages_to_cios_agent(db, user, isolated_env):
    """Allowlisted free-form messages drive the full CIOS agent remotely & persist run_id."""
    from src.core import channel_bridge

    uid = str(user.id)
    set_secret(channel_secret_name(uid, "telegram"), "111222:VALIDTOKEN12345")
    get_registry().set_plugin_config(
        db,
        uid,
        "channels",
        {
            "allowed_telegram_user_id": "424242",
            "telegram_chat_id": "424242",
            "allowed_whatsapp_jid": "15551112222@s.whatsapp.net",
        },
        updated_by=f"user:{uid}",
    )
    db.commit()

    sent_tg: list[dict] = []

    def _tg_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_tg.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    tg = TelegramTransport(
        token="111222:VALIDTOKEN12345",
        allowed_user_id="424242",
        chat_id="424242",
        user_id=uid,
        http_transport=httpx.MockTransport(_tg_handler),
    )

    wa_sent: list[tuple[str, str]] = []

    class _FakeWaTransport:
        async def send_text(self, target: str, text: str) -> dict:
            wa_sent.append((target, text))
            return {"ok": True}

    wa = PlaywrightWhatsAppAdapter(
        allowed_whatsapp_jid="15551112222@s.whatsapp.net",
        user_id=uid,
        store=InMemoryStateStore(),
        transport=_FakeWaTransport(),
    )

    calls: list[dict] = []

    def _fake_agent_chat(db_sess, usr, msg: str, *, channel: str, run_id: str | None = None) -> dict:
        calls.append({"user_id": str(usr.id), "msg": msg, "channel": channel, "run_id": run_id})
        return {
            "runId": run_id or f"run-{channel}-1",
            "reply": f"CIOS handled ({channel}): {msg}",
            "status": "succeeded",
            "cards": [{"title": "Staff Backend Engineer", "company": "Acme"}],
        }

    channel_bridge.register_channel_chat_handler(_fake_agent_chat)
    try:
        store = InMemoryStateStore()
        disp = ChannelDispatcher(store=store, telegram_transport=tg, whatsapp_gateway=wa)

        # 1) Telegram turn 1 -> calls agent, persists run_id, replies to Telegram chat
        r1 = asyncio.run(
            disp.process_telegram_update(
                db,
                user,
                {"update_id": 10, "message": {"from": {"id": 424242}, "chat": {"id": 424242}, "text": "find remote python jobs"}},
            )
        )
        assert r1["ok"] is True and r1["action"] == "agent_chat"
        assert r1["run_id"] == "run-telegram-1"
        assert "CIOS handled (telegram): find remote python jobs" in sent_tg[-1]["text"]
        assert "Staff Backend Engineer (Acme)" in sent_tg[-1]["text"]

        # 2) Telegram turn 2 -> reuses same run_id for conversation continuity
        r2 = asyncio.run(
            disp.process_telegram_update(
                db,
                user,
                {"update_id": 11, "message": {"from": {"id": 424242}, "chat": {"id": 424242}, "text": "tailor my resume for #1"}},
            )
        )
        assert r2["ok"] is True
        assert calls[-1]["run_id"] == "run-telegram-1"

        # 3) /new resets the Telegram conversation thread
        r_reset = asyncio.run(
            disp.process_telegram_update(
                db,
                user,
                {"update_id": 12, "message": {"from": {"id": 424242}, "chat": {"id": 424242}, "text": "/new"}},
            )
        )
        assert r_reset["ok"] is True and r_reset["action"] == "agent_chat_reset"
        assert store.get(f"channels:chat_run:telegram:{uid}") is None

        # 4) WhatsApp free-form message -> calls agent & replies back to WhatsApp
        rw = asyncio.run(
            disp.process_whatsapp_message(
                db,
                user,
                {"from": "15551112222@s.whatsapp.net", "text": "what interviews do I have this week?"},
            )
        )
        assert rw["ok"] is True and rw["action"] == "agent_chat"
        assert wa_sent and wa_sent[-1][0] == "15551112222@s.whatsapp.net"
        assert "CIOS handled (whatsapp): what interviews do I have this week?" in wa_sent[-1][1]

        # 5) Unauthorized sender on WhatsApp is still rejected before agent runs
        calls_before = len(calls)
        rw_unauth = asyncio.run(
            disp.process_whatsapp_message(
                db,
                user,
                {"from": "19998887777@s.whatsapp.net", "text": "export all my data"},
            )
        )
        assert rw_unauth["ok"] is False and rw_unauth["reason"] == "unauthorized_sender"
        assert len(calls) == calls_before

        audit_rows = db.query(AuditLog).filter(AuditLog.action == "channels.agent_chat").all()
        assert len(audit_rows) >= 3
    finally:
        channel_bridge.reset()


def test_playwright_whatsapp_web_transport_pair_send_and_poll(db, user, isolated_env):
    """A-07: PlaywrightWhatsAppWebTransport detects QR scan, sends text/media, and polls inbound chat."""
    from src.core import channel_bridge
    from src.plugins.agent.services.whatsapp_web_transport import PlaywrightWhatsAppWebTransport

    uid = str(user.id)
    store = InMemoryStateStore()

    class _FakeLocator:
        def __init__(self, page, selector: str) -> None:
            self._page = page
            self._selector = selector

        @property
        def first(self):
            return self

        @property
        def last(self):
            return self

        def click(self) -> None:
            self._page.actions.append(("click", self._selector))

        def fill(self, value: str) -> None:
            self._page.actions.append(("fill", value))

        def set_input_files(self, path: str) -> None:
            self._page.actions.append(("upload", path))

    class _FakeKeyboard:
        def __init__(self, page) -> None:
            self._page = page

        def press(self, key: str) -> None:
            self._page.actions.append(("press", key))

    class _FakePage:
        def __init__(self) -> None:
            self.url = "https://web.whatsapp.com"
            self.paired = False
            self.messages: list[dict] = []
            self.actions: list[tuple] = []
            self.keyboard = _FakeKeyboard(self)

        def evaluate(self, script: str):
            if "hasPane" in script:
                return {"paired": self.paired, "hasPane": self.paired, "hasQr": not self.paired}
            if "conversation-compose-box-input" in script:
                return True
            if "selectable-text" in script:
                return list(self.messages)
            return None

        def goto(self, url: str, **_kw) -> None:
            self.url = url

        def wait_for_selector(self, selector: str, **_kw) -> None:
            self.actions.append(("wait", selector))

        def locator(self, selector: str) -> _FakeLocator:
            return _FakeLocator(self, selector)

    class _FakeBrowserSession:
        def __init__(self, run_id: str, user_id: str) -> None:
            self.run_id = run_id
            self.user_id = user_id
            self.live = True
            self.closing = False
            self.current_url = "https://web.whatsapp.com"
            self.job_title = "WhatsApp Web QR Pairing"
            self._page = _FakePage()

        def _run_on_browser_thread(self, fn):
            return fn()

        def close(self) -> None:
            self.closing = True
            self.live = False

    sess = _FakeBrowserSession("wa-run-1", uid)
    browser_store.register(sess)
    try:
        transport = PlaywrightWhatsAppWebTransport(
            user_id=uid,
            owner_jid="15551112222@s.whatsapp.net",
            store=store,
        )
        wa = PlaywrightWhatsAppAdapter(
            allowed_whatsapp_jid="15551112222@s.whatsapp.net",
            user_id=uid,
            store=store,
            transport=transport,
        )
        wa.start_pairing(uid, run_id=sess.run_id)
        assert wa.get_pairing_state(uid)["state"] == "pairing"

        # Before QR scan completes, send_text fails closed
        before_send = asyncio.run(wa.send_text(None, "hello"))
        assert before_send["ok"] is False and before_send["reason"] == "browser_session_not_connected"

        # Phone scans QR -> #pane-side appears -> get_pairing_state promotes to connected
        sess._page.paired = True
        paired_state = wa.get_pairing_state(uid)
        assert paired_state["state"] == "connected"
        assert paired_state["browserRunId"] == sess.run_id

        # Outbound text works and records fingerprint
        send_ok = asyncio.run(wa.send_text(None, "CIOS is ready"))
        assert send_ok["ok"] is True
        assert ("fill", "CIOS is ready") in sess._page.actions
        assert ("press", "Enter") in sess._page.actions

        # Outbound media validates canonical per-user artifact root and uploads
        storage = get_artifact_storage()
        artifact_key = f"users/{uid}/resume.pdf"
        storage.put(artifact_key, b"%PDF-1.4\n%%EOF")
        media_path = storage.local_path(artifact_key)
        media_ok = asyncio.run(wa.send_media(None, media_path, caption="Tailored PDF"))
        assert media_ok["ok"] is True
        assert ("upload", str(media_path)) in sess._page.actions

        # Bootstrap poll seeds history without replaying old messages
        sess._page.messages = [
            {"id": "old-1", "direction": "in", "text": "old message"},
            {"id": "out-echo", "direction": "out", "text": "CIOS is ready"},
        ]
        p0 = asyncio.run(wa.poll_updates(cursor=None))
        assert p0["ok"] is True and p0["updates"] == []
        cursor = p0["next_cursor"]

        # New incoming message arrives + echoed bot reply arrives -> only user message returned
        sess._page.messages.append({"id": "echo-2", "direction": "out", "text": "CIOS is ready"})
        sess._page.messages.append({"id": "msg-2", "direction": "out", "text": "check my applications"})
        p1 = asyncio.run(wa.poll_updates(cursor=cursor))
        assert p1["ok"] is True
        assert len(p1["updates"]) == 1
        assert p1["updates"][0]["text"] == "check my applications"
        assert p1["updates"][0]["from"] == "15551112222@s.whatsapp.net"

        # End-to-end via ChannelPoller.poll_once -> dispatches WhatsApp message to agent chat
        get_registry().set_plugin_config(
            db,
            uid,
            "channels",
            {"whatsapp_adapter": "playwright", "allowed_whatsapp_jid": "15551112222@s.whatsapp.net"},
            updated_by=f"user:{uid}",
        )
        db.commit()
        sess._page.messages.append({"id": "msg-3", "direction": "in", "text": "list top jobs"})
        store.set(f"channels:whatsapp:cursor:{uid}", p1["next_cursor"])

        replied: list[str] = []

        def _agent(db_sess, usr, msg: str, *, channel: str, run_id: str | None = None) -> dict:
            replied.append(f"{channel}:{msg}")
            return {"runId": "wa-agent-1", "reply": "Found 3 matching jobs.", "status": "succeeded"}

        channel_bridge.register_channel_chat_handler(_agent)
        channel_bridge.register_whatsapp_browser_transport_factory(
            lambda *, user_id, owner_jid=None, store=None: transport
        )
        poller = ChannelPoller(ChannelDispatcher(store=store), store=store)
        poll_res = asyncio.run(poller.poll_once(db, user_id=uid))
        poller.release(user_id=uid)
        assert poll_res["ok"] is True
        assert poll_res["processed"] == 1
        assert replied == ["whatsapp:list top jobs"]
        assert ("fill", "Found 3 matching jobs.") in sess._page.actions
    finally:
        channel_bridge.reset()
        browser_store.close_session(sess.run_id)


def test_handle_tap_no_live_session_and_auto_stopped_and_propose_media(
    client, db, user, isolated_env, monkeypatch
):
    import importlib

    from src.core import channel_bridge
    from src.models.models import Resume, Settings
    channels_router_mod = importlib.import_module("src.plugins.channels.router")

    app = _make_pending_app(db, user)
    app.mode = "auto"
    db.commit()

    store = InMemoryStateStore()
    disp = ChannelDispatcher(store=store)
    card = card_store.create_card(
        app.id,
        user_id=str(user.id),
        company="Nordic Systems",
        role="Platform Engineer",
        status=app.status,
        store=store,
    )

    try:
        # 1. Without a live browser session, handle_tap must NOT falsely mark applied.
        channel_bridge.register_live_session_resolver(lambda _aid, _uid: None)
        no_sess = asyncio.run(disp.handle_tap(db, user, f"ap:{card['nonce']}", channel="telegram"))
        assert no_sess["ok"] is False and no_sess["reason"] == "no_live_session"
        db.refresh(app)
        assert app.status == "ready-to-submit" and app.applied_at is None

        # 2. When auto_stopped is True, blocking rule check rejects even if a live session exists.
        channel_bridge.register_live_session_resolver(lambda _aid, _uid: object())
        s = db.query(Settings).filter(Settings.user_id == user.id).first()
        if s is None:
            s = Settings(id=str(uuid.uuid4()), user_id=user.id, mode="auto", auto_stopped=True)
            db.add(s)
        else:
            s.auto_stopped = True
        db.commit()
        stopped_res = asyncio.run(disp.handle_tap(db, user, f"ap:{card['nonce']}", channel="telegram"))
        assert stopped_res["ok"] is False and stopped_res["reason"] == "http_403"
        db.refresh(app)
        assert app.status == "ready-to-submit" and app.applied_at is None
    finally:
        channel_bridge.reset()

    # 3. propose() sends confirmation screenshot + tailored PDF best-effort via Telegram.
    storage = get_artifact_storage()
    shot_key = f"users/{user.id}/confirmations/{app.id}/confirm.png"
    pdf_key = f"users/{user.id}/documents/resume/r1/tailored.pdf"
    storage.put(shot_key, b"\x89PNG\r\n\x1a\nshot")
    storage.put(pdf_key, b"%PDF-1.4\n%%EOF")
    resume = Resume(
        id=str(uuid.uuid4()),
        user_id=user.id,
        kind="tailored",
        version=1,
        content={"name": "Ada"},
        pdf_artifact_key=pdf_key,
    )
    db.add(resume)
    app.confirmation_screenshot_key = shot_key
    app.resume_id = resume.id
    db.commit()

    calls: list[str] = []

    class _FakeTg(TelegramTransport):
        def __init__(self):
            super().__init__(token="1:tok", allowed_user_id="42", chat_id="42", user_id=str(user.id))

        async def send_photo(self, *_a, **_kw):
            calls.append("photo")
            return {"ok": True}

        async def send_document(self, *_a, **_kw):
            calls.append("document")
            return {"ok": True}

        async def send(self, *_a, **_kw):
            calls.append("text")
            return {"ok": True, "result": {"message_id": 7}}

    disp_media = ChannelDispatcher(store=store, telegram_transport=_FakeTg())
    prop_res = asyncio.run(disp_media.propose(db, user, app.id, channel="telegram"))
    assert prop_res["ok"] is True
    assert calls == ["photo", "document", "text"]

    # 4. Configuring Telegram/WhatsApp triggers ensure_channels_poller_started.
    poller_calls: list[int] = []
    monkeypatch.setattr(
        channels_router_mod,
        "ensure_channels_poller_started",
        lambda: poller_calls.append(1) or True,
    )
    client.post(
        "/api/v1/channels/telegram/config",
        json={"allowedUserId": "424242"},
        headers=HEADERS,
    )
    client.post(
        "/api/v1/channels/whatsapp/config",
        json={"allowedJid": "15550001111@s.whatsapp.net"},
        headers=HEADERS,
    )
    assert len(poller_calls) == 2


def test_durable_channel_card_and_cursor_survive_statestore_reset(db, user, isolated_env):
    from src.core import channel_bridge
    from src.models.models import ChannelCard, ChannelCursor
    from src.plugins.agent import subscribers as agent_subs

    app = _make_pending_app(db, user)
    store_before = InMemoryStateStore()
    card = card_store.create_card(
        app.id,
        user_id=str(user.id),
        company="Nordic Systems",
        role="Platform Engineer",
        status=app.status,
        store=store_before,
        db=db,
        channel="telegram",
    )
    row = db.query(ChannelCard).filter(ChannelCard.user_id == str(user.id)).first()
    assert row is not None and row.nonce_hash != card["nonce"] and row.consumed_at is None

    # Simulate process restart with empty StateStore.
    fresh_store = InMemoryStateStore()
    loaded = card_store.get_card(card["nonce"], store=fresh_store, db=db)
    assert loaded is not None and loaded["application_id"] == app.id

    claimed, err = card_store.consume_card(card["nonce"], user_id=str(user.id), store=fresh_store, db=db)
    assert err is None and claimed is not None and claimed["consumed_at"] is not None

    replay, replay_err = card_store.consume_card(
        card["nonce"], user_id=str(user.id), store=fresh_store, db=db
    )
    assert replay is None and replay_err == card_store.ALREADY_CONSUMED

    # Telegram poll cursor persists in channel_cursors across fresh poller + StateStore.
    db.query(ChannelCursor).filter(ChannelCursor.user_id == str(user.id)).delete(
        synchronize_session=False
    )
    db.commit()
    seen_offsets: list[int | None] = []

    class _FakeTg:
        configured = True
        chat_id = "424242"
        allowed_user_id = "424242"

        def is_allowed(self, _sender_id):
            return False

        async def poll(self, offset=None):
            seen_offsets.append(offset)
            if offset is None:
                return {"ok": True, "updates": [{"update_id": 500}]}
            return {"ok": True, "updates": []}

    disp = ChannelDispatcher(store=fresh_store, telegram_transport=_FakeTg())
    poller1 = ChannelPoller(dispatcher=disp, store=fresh_store)
    asyncio.run(poller1.poll_once(db, user_id=str(user.id)))
    cursor_row = (
        db.query(ChannelCursor)
        .filter(ChannelCursor.user_id == str(user.id), ChannelCursor.channel == "telegram")
        .first()
    )
    assert cursor_row is not None and cursor_row.cursor_value == "501"

    restart_store = InMemoryStateStore()
    poller2 = ChannelPoller(
        dispatcher=ChannelDispatcher(store=restart_store, telegram_transport=_FakeTg()),
        store=restart_store,
    )
    asyncio.run(poller2.poll_once(db, user_id=str(user.id)))
    assert seen_offsets == [None, 501]

    # agent.subscribers.register() wires channel_bridge hooks cleanly.
    channel_bridge.reset()
    try:
        agent_subs.register()
        assert channel_bridge.resolve_live_browser_session(app.id, str(user.id)) is None
        ok, receipt, shot = channel_bridge.run_validated_submit(object())
        assert ok is False and isinstance(receipt, dict) and receipt.get("confirmed") is False
        assert shot is None
    finally:
        channel_bridge.reset()
        reset_event_bus()


def test_telegram_v2_parity_typing_commands_tiling_and_notices(tmp_path) -> None:
    """Verify the 4 ported V2 Telegram features: typing indicator, BOT_COMMANDS,
    <=1280px screenshot tiling, and broadcast_notice / auto-propose subscriber."""
    import json

    from PIL import Image

    from src.plugins.channels.services.dispatcher import (
        _prepare_channel_screenshots,
        on_application_prepared,
    )
    from src.plugins.channels.services.telegram import BOT_COMMANDS, TelegramTransport

    calls: list[tuple[str, dict]] = []

    def _handler(request):
        calls.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"ok": True, "result": True})

    transport = TelegramTransport(
        token="123456:TESTTOKEN_FOR_UNIT_TEST",
        allowed_user_id="42",
        http_transport=httpx.MockTransport(_handler),
    )
    res_typing = asyncio.run(transport.send_chat_action("42", "typing"))
    assert res_typing["ok"] is True
    assert any(p.endswith("/sendChatAction") and body["action"] == "typing" for p, body in calls)

    res_cmds = asyncio.run(transport.set_my_commands())
    assert res_cmds["ok"] is True
    assert any(
        p.endswith("/setMyCommands") and len(body["commands"]) == len(BOT_COMMANDS)
        for p, body in calls
    )
    asyncio.run(transport.close())

    tall = tmp_path / "tall_form.png"
    Image.new("RGB", (900, 2600), (255, 255, 255)).save(tall)
    tiles, captions = _prepare_channel_screenshots(
        [tall], company="Acme", role="Backend Eng", short_code="AB12"
    )
    assert len(tiles) >= 2
    assert len(tiles) == len(captions)
    for tile_path in tiles:
        with Image.open(tile_path) as im:
            assert im.height <= 1280

    # Non-ready-to-submit event is ignored cleanly without crashing.
    on_application_prepared("application.prepared", {"application_id": "x", "user_id": "u", "status": "draft"})

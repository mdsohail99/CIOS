"""Unit tests for CIOS Mobile Access (Option B: embedded tsnet + 60s QR quick-pair)."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from _helpers import HEADERS
from fastapi.testclient import TestClient

from src.core.config import settings as app_settings
from src.core.security import ACCESS_COOKIE, REFRESH_COOKIE
from src.core.state_store import InMemoryStateStore, get_state_store, reset_state_store
from src.core.tailnet import find_system_tailscale, get_tailnet_manager
from src.main import app
from src.models.models import AuditLog


class _FakeTailnetProcess:
    """Minimal Popen-compatible double emitting stdout JSON events."""

    def __init__(self, events: list[dict], *, stay_alive: bool = True) -> None:
        lines = "".join(json.dumps(ev) + "\n" for ev in events)
        self.stdout = io.StringIO(lines)
        self.stderr = io.StringIO("")
        self.stdin = None
        self._stay_alive = stay_alive
        self._terminated = False
        self._returncode: int | None = None
        self._done = threading.Event()
        if not stay_alive:
            self._returncode = 0
            self._done.set()

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self._terminated = True
        self._returncode = 0
        self._done.set()

    def kill(self) -> None:
        self._terminated = True
        self._returncode = -9
        self._done.set()

    def wait(self, timeout: float | None = None) -> int:
        self._done.wait(timeout=timeout)
        return 0 if self._returncode is None else self._returncode


@pytest.fixture(autouse=True)
def _reset_rate_limits_and_store(monkeypatch):
    old_rl = app_settings.rate_limit_enabled
    app_settings.rate_limit_enabled = False
    monkeypatch.setattr("src.core.tailnet.find_system_tailscale", lambda: None)
    reset_state_store()
    yield
    reset_state_store()
    app_settings.rate_limit_enabled = old_rl


def _make_fake_binary(tmp_path, monkeypatch):
    fake_bin = tmp_path / "cios-tailnet"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("CIOS_TAILNET_BIN", str(fake_bin))
    monkeypatch.setenv("CIOS_TAILNET_STATE_DIR", str(tmp_path / "tailnet-state"))
    return fake_bin


def _connect_mock_tailnet(
    client: TestClient,
    tmp_path,
    monkeypatch,
    *,
    tailnet_url: str = "https://cios.example.ts.net",
    hostname: str = "cios",
) -> _FakeTailnetProcess:
    _make_fake_binary(tmp_path, monkeypatch)
    mgr = get_tailnet_manager()
    fake_proc = _FakeTailnetProcess(
        [
            {"event": "needs_auth", "authUrl": "https://login.tailscale.com/a/test123"},
            {"event": "connected", "tailnetUrl": tailnet_url},
        ],
        stay_alive=True,
    )

    def _fake_spawn(binary, target, host, state_dir):
        assert target.startswith("http://127.0.0.1:")
        assert host == hostname
        return fake_proc

    monkeypatch.setattr(mgr, "_spawn_process", _fake_spawn)

    resp = client.post(
        "/api/v1/mobile-access/enable",
        json={"hostname": hostname},
        headers=HEADERS,
    )
    assert resp.status_code == 200, resp.text

    # Wait briefly for the reader thread to consume the mock stdout events.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if mgr.get_active_tailnet_host() is not None:
            break
        time.sleep(0.01)

    assert mgr.is_connected(), f"Expected connected state, got {mgr.status()}"
    return fake_proc


def _register_user(client: TestClient, email: str = "mobile@example.com") -> tuple[str, str]:
    reg = client.post(
        "/auth/register",
        json={"email": email, "password": "Password12345", "name": "Mobile User"},
    )
    assert reg.status_code == 201, reg.text
    data = reg.json()
    client.cookies.clear()
    return data["user"]["id"], data["accessToken"]


# --- Status, Enable, Disable & Audit Logs ---------------------------------


def test_status_requires_authentication(client):
    assert client.get("/api/v1/mobile-access/status").status_code == 401


def test_status_unavailable_when_binary_missing(client, monkeypatch):
    monkeypatch.setenv("CIOS_TAILNET_BIN", "")
    r = client.get("/api/v1/mobile-access/status", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "enabled": False,
        "state": "unavailable",
        "transport": "none",
        "binaryAvailable": False,
        "systemTailscaleAvailable": False,
        "tailnetUrl": None,
        "authUrl": None,
        "hostname": "cios",
        "error": None,
    }


def test_status_disabled_when_binary_available(client, tmp_path, monkeypatch):
    _make_fake_binary(tmp_path, monkeypatch)
    r = client.get("/api/v1/mobile-access/status", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "enabled": False,
        "state": "disabled",
        "transport": "embedded",
        "binaryAvailable": True,
        "systemTailscaleAvailable": False,
        "tailnetUrl": None,
        "authUrl": None,
        "hostname": "cios",
        "error": None,
    }


def test_enable_disable_lifecycle_and_audit_logs(client, db, tmp_path, monkeypatch):
    fake_proc = _connect_mock_tailnet(
        client,
        tmp_path,
        monkeypatch,
        tailnet_url="https://cios-home.example.ts.net",
        hostname="cios-home",
    )

    st = client.get("/api/v1/mobile-access/status", headers=HEADERS)
    assert st.status_code == 200, st.text
    assert st.json() == {
        "enabled": True,
        "state": "connected",
        "transport": "embedded",
        "binaryAvailable": True,
        "systemTailscaleAvailable": False,
        "tailnetUrl": "https://cios-home.example.ts.net",
        "authUrl": None,
        "hostname": "cios-home",
        "error": None,
    }

    dis = client.post("/api/v1/mobile-access/disable", headers=HEADERS)
    assert dis.status_code == 200, dis.text
    assert dis.json()["enabled"] is False
    assert dis.json()["state"] == "disabled"
    assert dis.json()["tailnetUrl"] is None
    assert fake_proc._terminated is True

    actions = [
        row.action
        for row in db.query(AuditLog).order_by(AuditLog.seq.asc()).all()
    ]
    assert "mobile_access.enabled" in actions
    assert "mobile_access.disabled" in actions


def test_enable_rejects_invalid_hostname(client, tmp_path, monkeypatch):
    _make_fake_binary(tmp_path, monkeypatch)
    r = client.post(
        "/api/v1/mobile-access/enable",
        json={"hostname": "bad host!"},
        headers=HEADERS,
    )
    assert r.status_code == 422


# --- 60-Second QR Pair Token & Single-Use Exchange ------------------------


def test_pair_token_and_exchange_single_use_cookie_and_audit(client, db, tmp_path, monkeypatch):
    user_id, bearer = _register_user(client)
    _connect_mock_tailnet(client, tmp_path, monkeypatch)

    r_tok = client.post(
        "/api/v1/mobile-access/pair-token",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    assert r_tok.status_code == 200, r_tok.text
    tok_body = r_tok.json()
    assert tok_body["expiresInSeconds"] == 60
    assert tok_body["expiresAt"].endswith("Z")

    pair_url = tok_body["pairUrl"]
    assert pair_url.startswith("https://cios.example.ts.net/login?pair=")
    # Must NEVER leak install token or JWT in pairUrl
    assert app_settings.install_token not in pair_url
    assert "eyJ" not in pair_url

    raw_token = parse_qs(urlparse(pair_url).query)["pair"][0]
    assert len(raw_token) >= 32

    # StateStore must store ONLY SHA-256 hash key, never the raw token
    store = get_state_store()
    assert isinstance(store, InMemoryStateStore)
    expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    assert f"mobile_pair:{expected_hash}" in store._values
    assert all(raw_token not in k for k in store._values)

    # Simulate phone exchanging pair token over HTTPS Tailnet reverse proxy
    phone = TestClient(app)
    r_ex = phone.post(
        "/api/v1/mobile-access/pair-exchange",
        json={"token": raw_token},
        headers={
            "Host": "cios.example.ts.net",
            "Origin": "https://cios.example.ts.net",
            "X-Forwarded-Proto": "https",
            "X-CIOS-Tailnet-Proxy": "1",
        },
    )
    assert r_ex.status_code == 200, r_ex.text
    ex_body = r_ex.json()
    assert ex_body["accessToken"]
    assert ex_body["refreshToken"]
    assert ex_body["tokenType"] == "Bearer"
    assert ex_body["expiresInSeconds"] == app_settings.jwt_expires_seconds
    assert ex_body["user"]["id"] == user_id
    assert ex_body["user"]["email"] == "mobile@example.com"
    assert "onboardingComplete" in ex_body
    assert "missingProfileFields" in ex_body

    # HttpOnly, SameSite=Lax, Secure cookies set for HTTPS proxied exchange
    set_cookies = r_ex.headers.get_list("set-cookie")
    access_sc = next((c for c in set_cookies if c.startswith(f"{ACCESS_COOKIE}=")), "")
    refresh_sc = next((c for c in set_cookies if c.startswith(f"{REFRESH_COOKIE}=")), "")
    assert access_sc and refresh_sc
    for sc in (access_sc, refresh_sc):
        lower = sc.lower()
        assert "httponly" in lower
        assert "samesite=lax" in lower
        assert "secure" in lower

    # Minted session works for authenticated requests over Tailnet
    r_me = phone.get(
        "/auth/me",
        headers={
            "Host": "cios.example.ts.net",
            "Authorization": f"Bearer {ex_body['accessToken']}",
            "X-CIOS-Tailnet-Proxy": "1",
        },
    )
    assert r_me.status_code == 200, r_me.text
    assert r_me.json()["id"] == user_id

    # Audit log recorded mobile_access.pair_exchanged
    actions = [row.action for row in db.query(AuditLog).all()]
    assert "mobile_access.pair_exchanged" in actions

    # Replay of the same token MUST fail with 401 PAIR_TOKEN_INVALID_OR_EXPIRED
    r_replay = phone.post(
        "/api/v1/mobile-access/pair-exchange",
        json={"token": raw_token},
        headers={
            "Host": "cios.example.ts.net",
            "Origin": "https://cios.example.ts.net",
            "X-CIOS-Tailnet-Proxy": "1",
        },
    )
    assert r_replay.status_code == 401, r_replay.text
    assert r_replay.json()["code"] == "PAIR_TOKEN_INVALID_OR_EXPIRED"


def test_pair_token_expired_after_60_seconds_rejected(client, tmp_path, monkeypatch):
    _user_id, bearer = _register_user(client, email="exp@example.com")
    _connect_mock_tailnet(client, tmp_path, monkeypatch)

    fake_now = [1000.0]
    store = InMemoryStateStore(clock=lambda: fake_now[0])
    monkeypatch.setattr("src.routers.mobile_access.get_state_store", lambda: store)
    monkeypatch.setattr("src.core.tailnet.get_state_store", lambda: store)

    r_tok = client.post(
        "/api/v1/mobile-access/pair-token",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    assert r_tok.status_code == 200, r_tok.text
    raw_token = parse_qs(urlparse(r_tok.json()["pairUrl"]).query)["pair"][0]

    # Advance past the strict 60-second TTL
    fake_now[0] += 61.0

    r_ex = client.post(
        "/api/v1/mobile-access/pair-exchange",
        json={"token": raw_token},
    )
    assert r_ex.status_code == 401, r_ex.text
    assert r_ex.json()["code"] == "PAIR_TOKEN_INVALID_OR_EXPIRED"


def test_disabled_mobile_access_rejects_pair_token_and_revokes_pending_exchange(
    client, tmp_path, monkeypatch
):
    _user_id, bearer = _register_user(client, email="disabled-pair@example.com")

    # Not connected -> 409 on pair-token
    r_409 = client.post(
        "/api/v1/mobile-access/pair-token",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    assert r_409.status_code == 409, r_409.text

    # Connect, mint a pair token, then disable immediately -> pending token is revoked
    _connect_mock_tailnet(client, tmp_path, monkeypatch)
    r_tok = client.post(
        "/api/v1/mobile-access/pair-token",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    assert r_tok.status_code == 200, r_tok.text
    raw_token = parse_qs(urlparse(r_tok.json()["pairUrl"]).query)["pair"][0]

    r_dis = client.post("/api/v1/mobile-access/disable", headers=HEADERS)
    assert r_dis.status_code == 200, r_dis.text

    r_ex = client.post(
        "/api/v1/mobile-access/pair-exchange",
        json={"token": raw_token},
    )
    assert r_ex.status_code == 401, r_ex.text
    assert r_ex.json()["code"] == "PAIR_TOKEN_INVALID_OR_EXPIRED"


def test_pair_exchange_is_rate_limited(client, tmp_path, monkeypatch):
    _connect_mock_tailnet(client, tmp_path, monkeypatch)
    app_settings.rate_limit_enabled = True
    statuses = [
        client.post(
            "/api/v1/mobile-access/pair-exchange",
            json={"token": f"bogus-{i}"},
        ).status_code
        for i in range(11)
    ]
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429


# --- Dynamic Host & Origin Allowlist (ZERO Wildcards) ---------------------


def test_dynamic_host_cors_and_csrf_allow_only_active_tailnet_while_connected(
    client, tmp_path, monkeypatch
):
    _user_id, _bearer = _register_user(client, email="origin@example.com")

    # Before enabling: any *.ts.net host is rejected with 400
    assert client.get("/health", headers={"Host": "cios.example.ts.net"}).status_code == 400

    _connect_mock_tailnet(
        client,
        tmp_path,
        monkeypatch,
        tailnet_url="https://cios.example.ts.net",
    )

    # Active Tailnet Host is allowed; any other *.ts.net Host is still rejected
    assert client.get("/health", headers={"Host": "cios.example.ts.net"}).status_code == 200
    assert client.get("/health", headers={"Host": "other.example.ts.net"}).status_code == 400

    # Active Tailnet Origin gets CORS header; other *.ts.net Origin does NOT
    r_cors_ok = client.get(
        "/health",
        headers={
            "Host": "cios.example.ts.net",
            "Origin": "https://cios.example.ts.net",
        },
    )
    assert r_cors_ok.status_code == 200
    assert r_cors_ok.headers.get("access-control-allow-origin") == "https://cios.example.ts.net"

    r_cors_other = client.get(
        "/health",
        headers={
            "Host": "cios.example.ts.net",
            "Origin": "https://other.example.ts.net",
        },
    )
    assert r_cors_other.headers.get("access-control-allow-origin") is None

    # Preflight OPTIONS: active allowed (200), other *.ts.net rejected (400)
    r_pre_ok = client.options(
        "/api/v1/mobile-access/pair-exchange",
        headers={
            "Host": "cios.example.ts.net",
            "Origin": "https://cios.example.ts.net",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert r_pre_ok.status_code == 200
    assert r_pre_ok.headers.get("access-control-allow-origin") == "https://cios.example.ts.net"

    r_pre_bad = client.options(
        "/api/v1/mobile-access/pair-exchange",
        headers={
            "Host": "cios.example.ts.net",
            "Origin": "https://evil.example.ts.net",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert r_pre_bad.status_code == 400

    # CSRF check on cookie-authenticated mutation: active HTTPS origin passes,
    # other *.ts.net origin and HTTP downgrade are rejected with 403
    login = client.post(
        "/auth/login",
        json={"email": "origin@example.com", "password": "Password12345"},
    )
    assert login.status_code == 200

    r_csrf_ok = client.patch(
        "/auth/me",
        json={"name": "Tailnet User"},
        headers={
            "Host": "cios.example.ts.net",
            "Origin": "https://cios.example.ts.net",
        },
    )
    assert r_csrf_ok.status_code == 200, r_csrf_ok.text
    assert r_csrf_ok.json()["name"] == "Tailnet User"

    for bad_origin in ("https://other.example.ts.net", "http://cios.example.ts.net"):
        r_csrf_bad = client.patch(
            "/auth/me",
            json={"name": "Blocked"},
            headers={"Host": "cios.example.ts.net", "Origin": bad_origin},
        )
        assert r_csrf_bad.status_code == 403, r_csrf_bad.text
        assert r_csrf_bad.json()["code"] == "CSRF_ORIGIN_REJECTED"

    # Disable Mobile Access -> previously active host & origin immediately blocked!
    client.cookies.clear()
    assert client.post("/api/v1/mobile-access/disable", headers=HEADERS).status_code == 200
    assert client.get("/health", headers={"Host": "cios.example.ts.net"}).status_code == 400
    r_after_cors = client.get("/health", headers={"Origin": "https://cios.example.ts.net"})
    assert r_after_cors.headers.get("access-control-allow-origin") is None


# --- Tailnet Proxy Blocks Install-Token Bypass ----------------------------


def test_tailnet_proxy_header_and_non_loopback_host_block_install_token_bypass(
    client, tmp_path, monkeypatch
):
    _user_id, bearer = _register_user(client, email="no-bypass@example.com")
    _connect_mock_tailnet(client, tmp_path, monkeypatch)

    # 1. X-CIOS-Tailnet-Proxy: 1 MUST block install-token auth even on loopback Host
    r_proxy = client.get(
        "/auth/me",
        headers={**HEADERS, "X-CIOS-Tailnet-Proxy": "1"},
    )
    assert r_proxy.status_code == 401, r_proxy.text

    # 2. Non-loopback Tailnet Host MUST block install-token auth even without proxy header
    r_host = client.get(
        "/auth/me",
        headers={**HEADERS, "Host": "cios.example.ts.net"},
    )
    assert r_host.status_code == 401, r_host.text

    # 3. Real user JWT over Tailnet proxy succeeds cleanly
    r_jwt = client.get(
        "/auth/me",
        headers={
            "Host": "cios.example.ts.net",
            "X-CIOS-Tailnet-Proxy": "1",
            "Authorization": f"Bearer {bearer}",
        },
    )
    assert r_jwt.status_code == 200, r_jwt.text
    assert r_jwt.json()["email"] == "no-bypass@example.com"


# --- Hybrid Auto-Mode (Embedded > System Tailscale CLI > Unavailable) -----


def test_hybrid_embedded_priority_over_system_tailscale(client, tmp_path, monkeypatch):
    fake_ts = tmp_path / "tailscale"
    fake_ts.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("src.core.tailnet.find_system_tailscale", lambda: fake_ts)

    orig_run = subprocess.run

    def _fail_if_system_called(args, *rest, **kwargs):
        if args and "tailscale" in str(args[0]).lower():
            raise AssertionError("System tailscale CLI must not be invoked when embedded binary exists")
        return orig_run(args, *rest, **kwargs)

    monkeypatch.setattr("src.core.tailnet.subprocess.run", _fail_if_system_called)

    _connect_mock_tailnet(
        client,
        tmp_path,
        monkeypatch,
        tailnet_url="https://cios.example.ts.net",
        hostname="cios",
    )

    st = client.get("/api/v1/mobile-access/status", headers=HEADERS)
    assert st.status_code == 200, st.text
    assert st.json() == {
        "enabled": True,
        "state": "connected",
        "transport": "embedded",
        "binaryAvailable": True,
        "systemTailscaleAvailable": True,
        "tailnetUrl": "https://cios.example.ts.net",
        "authUrl": None,
        "hostname": "cios",
        "error": None,
    }


def test_hybrid_system_tailscale_fallback_connect_pair_and_disable(client, tmp_path, monkeypatch):
    _user_id, bearer = _register_user(client, email="sys-ts@example.com")
    monkeypatch.setenv("CIOS_TAILNET_BIN", "")
    fake_ts = tmp_path / "tailscale"
    fake_ts.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("src.core.tailnet.find_system_tailscale", lambda: fake_ts)

    # Initial status reports system transport ready (disabled)
    st0 = client.get("/api/v1/mobile-access/status", headers=HEADERS)
    assert st0.status_code == 200, st0.text
    assert st0.json() == {
        "enabled": False,
        "state": "disabled",
        "transport": "system",
        "binaryAvailable": False,
        "systemTailscaleAvailable": True,
        "tailnetUrl": None,
        "authUrl": None,
        "hostname": "cios",
        "error": None,
    }

    calls: list[list[str]] = []

    def _fake_run(args, **kwargs):
        calls.append(list(args))
        assert kwargs.get("timeout", 0) <= 10.0
        if args[1:3] == ["status", "--json"]:
            payload = {
                "BackendState": "Running",
                "Self": {"DNSName": "My-Laptop.Tail1234.ts.net."},
            }
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(payload), stderr="")
        if args[1:3] == ["serve", "--bg"]:
            assert args[3].startswith("http://127.0.0.1:")
            return subprocess.CompletedProcess(args, 0, stdout="Available within your tailnet\n", stderr="")
        if args[1:] == ["serve", "--https=443", "off"]:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected subprocess command: {args}")

    monkeypatch.setattr("src.core.tailnet.subprocess.run", _fake_run)

    en = client.post("/api/v1/mobile-access/enable", json={"hostname": "cios"}, headers=HEADERS)
    assert en.status_code == 200, en.text
    assert en.json() == {
        "enabled": True,
        "state": "connected",
        "transport": "system",
        "binaryAvailable": False,
        "systemTailscaleAvailable": True,
        "tailnetUrl": "https://my-laptop.tail1234.ts.net",
        "authUrl": None,
        "hostname": "cios",
        "error": None,
    }
    assert calls[0][1:] == ["status", "--json"]
    assert calls[1][1:3] == ["serve", "--bg"]
    assert calls[1][3].startswith("http://127.0.0.1:")

    # Dynamic host allowlist + pair-token work over system transport
    assert client.get("/health", headers={"Host": "my-laptop.tail1234.ts.net"}).status_code == 200
    r_tok = client.post(
        "/api/v1/mobile-access/pair-token",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    assert r_tok.status_code == 200, r_tok.text
    assert r_tok.json()["pairUrl"].startswith("https://my-laptop.tail1234.ts.net/login?pair=")
    raw_token = parse_qs(urlparse(r_tok.json()["pairUrl"]).query)["pair"][0]

    # Disable tears down serve, clears active host, and revokes pending pair token
    dis = client.post("/api/v1/mobile-access/disable", headers=HEADERS)
    assert dis.status_code == 200, dis.text
    assert dis.json() == {
        "enabled": False,
        "state": "disabled",
        "transport": "system",
        "binaryAvailable": False,
        "systemTailscaleAvailable": True,
        "tailnetUrl": None,
        "authUrl": None,
        "hostname": "cios",
        "error": None,
    }
    assert calls[2][1:] == ["serve", "--https=443", "off"]
    assert client.get("/health", headers={"Host": "my-laptop.tail1234.ts.net"}).status_code == 400
    r_ex = client.post("/api/v1/mobile-access/pair-exchange", json={"token": raw_token})
    assert r_ex.status_code == 401


def test_hybrid_system_tailscale_needs_login_and_serve_reset_fallback(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_TAILNET_BIN", "")
    fake_ts = tmp_path / "tailscale"
    fake_ts.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("src.core.tailnet.find_system_tailscale", lambda: fake_ts)

    calls: list[list[str]] = []

    def _fake_run(args, **kwargs):
        calls.append(list(args))
        if args[1:3] == ["status", "--json"]:
            payload = {
                "BackendState": "NeedsLogin",
                "AuthURL": "https://login.tailscale.com/a/system-login-123",
            }
            return subprocess.CompletedProcess(args, 1, stdout=json.dumps(payload), stderr="")
        if args[1:] == ["serve", "--https=443", "off"]:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="unknown flag")
        if args[1:] == ["serve", "reset"]:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected subprocess command: {args}")

    monkeypatch.setattr("src.core.tailnet.subprocess.run", _fake_run)

    en = client.post("/api/v1/mobile-access/enable", headers=HEADERS)
    assert en.status_code == 200, en.text
    assert en.json() == {
        "enabled": True,
        "state": "needs_auth",
        "transport": "system",
        "binaryAvailable": False,
        "systemTailscaleAvailable": True,
        "tailnetUrl": None,
        "authUrl": "https://login.tailscale.com/a/system-login-123",
        "hostname": "cios",
        "error": None,
    }
    assert calls == [[str(fake_ts), "status", "--json"]]

    # Disable falls back to `serve reset` when `serve --https=443 off` returns non-zero
    dis = client.post("/api/v1/mobile-access/disable", headers=HEADERS)
    assert dis.status_code == 200, dis.text
    assert dis.json()["enabled"] is False
    assert dis.json()["state"] == "disabled"
    assert calls[1:] == [
        [str(fake_ts), "serve", "--https=443", "off"],
        [str(fake_ts), "serve", "reset"],
    ]


def test_hybrid_neither_transport_available_clean_user_status(client, monkeypatch):
    monkeypatch.setenv("CIOS_TAILNET_BIN", "")
    monkeypatch.setattr("src.core.tailnet.find_system_tailscale", lambda: None)

    for resp in (
        client.get("/api/v1/mobile-access/status", headers=HEADERS),
        client.post("/api/v1/mobile-access/enable", headers=HEADERS),
    ):
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body == {
            "enabled": False,
            "state": "unavailable",
            "transport": "none",
            "binaryAvailable": False,
            "systemTailscaleAvailable": False,
            "tailnetUrl": None,
            "authUrl": None,
            "hostname": "cios",
            "error": None,
        }
        lowered = resp.text.lower()
        assert "development checkout" not in lowered
        assert "npm run" not in lowered
        assert "build:tailnet" not in lowered


def test_find_system_tailscale_resolves_which_and_windows_default(tmp_path, monkeypatch):
    # Undo autouse monkeypatch so we test the real find_system_tailscale helper
    fake_which = str(tmp_path / "tailscale")
    monkeypatch.setattr("src.core.tailnet.shutil.which", lambda name: fake_which if name == "tailscale" else None)
    assert find_system_tailscale() == Path(fake_which)

    monkeypatch.setattr("src.core.tailnet.shutil.which", lambda name: None)
    win_exe = tmp_path / "tailscale.exe"
    win_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr("src.core.tailnet.sys.platform", "win32")
    monkeypatch.setattr("src.core.tailnet._WINDOWS_TAILSCALE_EXE", win_exe)
    assert find_system_tailscale() == win_exe

    monkeypatch.setattr("src.core.tailnet._WINDOWS_TAILSCALE_EXE", tmp_path / "missing.exe")
    assert find_system_tailscale() is None

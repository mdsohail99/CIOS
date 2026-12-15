"""Auth provider pluggable (ADR-027, Wave 1 W1-G): local / Clerk / Auth0.

The provider is chosen by the person setting up the install — in
Settings (stored per install) or by environment — never hardcoded.
All provider verification is tested with fixture JWKS/tokens only:
no real Clerk/Auth0 endpoint is ever contacted.
"""
from __future__ import annotations

import base64
import os
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwt
from sqlalchemy import create_engine

from src.core.auth_providers import new_oauth_state

# --- Fixture JWKS -------------------------------------------------------
# One throwaway RSA keypair for the whole file: the "provider" is a
# fixture issuer, and its JWKS is served by monkeypatching fetch_jwks
# — the tests never touch the network or a real provider.

_FIXTURE_KID = "fixture-key-1"
_CLERK_ISSUER = "https://fixture-clerk.example/"
_AUTH0_DOMAIN = "fixture.auth0.example"
_AUTH0_ISSUER = f"https://{_AUTH0_DOMAIN}"


def _b64u(n: int) -> str:
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PRIV_PEM = _KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption()).decode()
_PUB = _KEY.public_key().public_numbers()
_FIXTURE_JWKS = {"keys": [{"kty": "RSA", "kid": _FIXTURE_KID, "use": "sig",
                           "alg": "RS256", "n": _b64u(_PUB.n), "e": _b64u(_PUB.e)}]}


def _fixture_token(subject: str, email: str, issuer: str, name: str | None = None,
                   audience: str | None = None, tamper: bool = False) -> str:
    claims = {"sub": subject, "iss": issuer, "email": email}
    if name:
        claims["name"] = name
    if audience:
        claims["aud"] = audience
    token = jwt.encode(claims, _PRIV_PEM, algorithm="RS256",
                       headers={"kid": _FIXTURE_KID})
    return token[:-4] + "AAAA" if tamper else token


@pytest.fixture(autouse=True)
def _clean_rate_limits():
    """Rate-limit buckets are process-global and keyed by client host:
    the TestClient is one host, so without this the file's many
    /auth/external-login calls would trip the 10/min limit and later
    tests would see 429s instead of the behaviour under test."""
    from src.main import _buckets

    _buckets.clear()
    yield
    _buckets.clear()


@pytest.fixture(autouse=True)
def _fixture_jwks(monkeypatch):
    monkeypatch.setattr("src.core.auth_providers.fetch_jwks",
                        lambda url: _FIXTURE_JWKS)


def _set_clerk(client):
    r = client.post("/auth/provider", headers={"X-CIOS-Install-Token": "test-install-token-01"},
                    json={"provider": "clerk", "clerkIssuer": _CLERK_ISSUER,
                          "clerkClientId": "fixture-client-id"})
    assert r.status_code == 200, r.text
    return r.json()


def _set_auth0(client):
    r = client.post("/auth/provider", headers={"X-CIOS-Install-Token": "test-install-token-01"},
                    json={"provider": "auth0", "auth0Domain": _AUTH0_DOMAIN,
                          "auth0ClientId": "fixture-client-id"})
    assert r.status_code == 200, r.text
    return r.json()


def _external_login(client, provider, token):
    return client.post("/auth/external-login", json={"provider": provider, "token": token})


# --- Config: provider is real, not a dead knob --------------------------


def test_default_provider_is_local_and_configured(client):
    r = client.get("/auth/provider")
    assert r.status_code == 200
    body = r.json()
    assert body["provider"] == "local"
    assert body["status"] == "configured"
    assert body["source"] == "default"
    assert body["authorizeUrl"] is None


def test_invalid_auth_provider_is_rejected_by_config():
    from pydantic import ValidationError

    from src.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(auth_provider="bogus", install_token="x" * 16, jwt_secret="y" * 16)


def test_set_provider_persists_and_reports_setup_source(client):
    out = _set_clerk(client)
    assert out["provider"] == "clerk"
    assert out["source"] == "setup"
    assert out["status"] == "configured"
    assert out["authorizeUrl"] == "/auth/clerk/authorize"
    assert out["clerk"]["issuer"] == _CLERK_ISSUER
    # A stored secret is reported only as a boolean, never the value.
    assert out["clerk"]["hasSecretKey"] is False
    assert "secret" not in str(out["clerk"]).lower().replace("hassecretkey", "")

    r = client.get("/auth/provider")
    assert r.json()["provider"] == "clerk"
    assert r.json()["source"] == "setup"


def test_set_provider_requires_owner(client):
    # A plain registered user cannot change the install's provider.
    # (The first registrant is the owner, so the check uses the
    # second registrant, who is a regular user.)
    first = client.post("/auth/register", json={"email": "owner3@example.com",
                                                "password": "Password12345"})
    assert first.status_code == 201, first.text
    second = client.post("/auth/register", json={"email": "plain@example.com",
                                                 "password": "Password12345", "name": "Plain"})
    assert second.status_code == 201, second.text
    token = second.json()["accessToken"]
    r = client.post("/auth/provider", headers={"Authorization": f"Bearer {token}"},
                    json={"provider": "clerk", "clerkIssuer": _CLERK_ISSUER})
    assert r.status_code == 403


def test_set_provider_rejects_bad_values(client):
    headers = {"X-CIOS-Install-Token": "test-install-token-01"}
    r = client.post("/auth/provider", headers=headers, json={"provider": "bogus"})
    assert r.status_code == 422
    r = client.post("/auth/provider", headers=headers,
                    json={"provider": "clerk", "clerkIssuer": "http://not-https.example/"})
    assert r.status_code == 422
    r = client.post("/auth/provider", headers=headers,
                    json={"provider": "auth0", "auth0Domain": "https://tenant.auth0.com/"})
    assert r.status_code == 422
    # Nothing was stored by the rejected calls.
    assert client.get("/auth/provider").json()["provider"] == "local"


# --- Secret removal (F6): an empty secret field on save leaves the ---
# --- stored secret alone by design, so DELETE is the only API way ---
# --- to remove one. ---


def test_revoke_auth_provider_secret_removes_stored_clerk_key(client):
    headers = {"X-CIOS-Install-Token": "test-install-token-01"}
    r = client.post("/auth/provider", headers=headers,
                    json={"provider": "clerk", "clerkIssuer": _CLERK_ISSUER,
                          "clerkClientId": "fixture-client-id",
                          "clerkSecretKey": "sk-test-secret-key"})
    assert r.status_code == 200, r.text
    assert r.json()["clerk"]["hasSecretKey"] is True
    assert "sk-test-secret-key" not in r.text
    r = client.delete("/auth/provider/clerk/secret", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["clerk"]["hasSecretKey"] is False
    assert client.get("/auth/provider").json()["clerk"]["hasSecretKey"] is False
    # Idempotent: a second removal still succeeds.
    r = client.delete("/auth/provider/clerk/secret", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["clerk"]["hasSecretKey"] is False


def test_revoke_auth_provider_secret_removes_stored_auth0_secret(client):
    headers = {"X-CIOS-Install-Token": "test-install-token-01"}
    r = client.post("/auth/provider", headers=headers,
                    json={"provider": "auth0", "auth0Domain": _AUTH0_DOMAIN,
                          "auth0ClientId": "fixture-client-id",
                          "auth0ClientSecret": "auth0-test-client-secret"})
    assert r.status_code == 200, r.text
    assert r.json()["auth0"]["hasClientSecret"] is True
    assert "auth0-test-client-secret" not in r.text
    r = client.delete("/auth/provider/auth0/secret", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["auth0"]["hasClientSecret"] is False


def test_revoke_auth_provider_secret_guards(client):
    headers = {"X-CIOS-Install-Token": "test-install-token-01"}
    assert client.delete("/auth/provider/bogus/secret", headers=headers).status_code == 404
    # Local sign-in has no stored secret to remove.
    assert client.delete("/auth/provider/local/secret", headers=headers).status_code == 422
    # A plain registered user cannot remove the install's secret.
    first = client.post("/auth/register", json={"email": "owner5@example.com",
                                                "password": "Password12345"})
    assert first.status_code == 201, first.text
    second = client.post("/auth/register", json={"email": "plain5@example.com",
                                                 "password": "Password12345", "name": "Plain"})
    assert second.status_code == 201, second.text
    token = second.json()["accessToken"]
    r = client.delete("/auth/provider/clerk/secret",
                      headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403


def test_status_not_configured_when_fields_missing(client, db):
    # Auth0 chosen with no domain: honestly not_configured.
    from src.core.auth_providers import set_auth_provider_choice

    set_auth_provider_choice(db, "auth0")
    body = client.get("/auth/provider").json()
    assert body["provider"] == "auth0"
    assert body["status"] == "not_configured"


def test_status_misconfigured_when_stored_issuer_is_not_https(client, db):
    # A bad issuer stored directly (bypassing the API's 422) is
    # reported as misconfigured, never as configured.
    from src.core.auth_providers import set_auth_provider_choice

    set_auth_provider_choice(db, "clerk", {"clerk": {"issuer": "http://plain.example/"}})
    body = client.get("/auth/provider").json()
    assert body["provider"] == "clerk"
    assert body["status"] == "misconfigured"


def test_provider_test_endpoint_reaches_fixture_jwks(client):
    _set_clerk(client)
    r = client.post("/auth/provider/test", headers={"X-CIOS-Install-Token": "test-install-token-01"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "configured"
    assert body["jwksKeys"] == 1


def test_provider_test_reports_unreachable_jwks(client, monkeypatch):
    _set_clerk(client)
    monkeypatch.setattr("src.core.auth_providers.fetch_jwks",
                        lambda url: (_ for _ in ()).throw(RuntimeError("no network")))
    r = client.post("/auth/provider/test", headers={"X-CIOS-Install-Token": "test-install-token-01"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "misconfigured"
    assert "no network" in body["detail"]


def test_fetch_jwks_survives_malformed_proxy_env(monkeypatch):
    """Regression: a NO_PROXY list with bracketed IPv6 entries
    (``[::1]``) makes httpx raise InvalidURL at client construction
    when it honours the proxy env — provider verification must fall
    back to a direct connection instead of failing for that."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from src.core.auth_providers import fetch_jwks

    # The failure mode, pinned down even on a machine whose env is clean.
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(_FIXTURE_JWKS).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        got = fetch_jwks(f"http://127.0.0.1:{server.server_address[1]}/.well-known/jwks.json")
        assert got == _FIXTURE_JWKS
    finally:
        server.shutdown()


# --- Fixture token verification + provisioning --------------------------


def test_fixture_clerk_token_verifies_and_provisions_owner(client):
    _set_clerk(client)
    token = _fixture_token("clerk-user-1", "first@example.com", _CLERK_ISSUER, name="First Person")
    r = _external_login(client, "clerk", token)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["email"] == "first@example.com"
    assert body["user"]["name"] == "First Person"
    assert body["accessToken"] and body["refreshToken"]
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {body['accessToken']}"}).json()
    assert me["role"] == "owner"
    assert me["authProvider"] == "clerk"
    # Signing in again with the same provider subject returns the same user.
    r2 = _external_login(client, "clerk", token)
    assert r2.status_code == 200
    assert r2.json()["user"]["id"] == body["user"]["id"]


def test_second_user_via_provider_is_regular_user(client):
    _set_clerk(client)
    first = _external_login(client, "clerk", _fixture_token("u-1", "one@example.com", _CLERK_ISSUER))
    assert first.status_code == 200
    second = _external_login(client, "clerk", _fixture_token("u-2", "two@example.com", _CLERK_ISSUER))
    assert second.status_code == 200
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {second.json()['accessToken']}"}).json()
    assert me["role"] == "user"


def test_first_user_via_provider_is_owner_even_after_install_token_use(client):
    # W1-F follow-up: the install-token holder must not consume the
    # owner slot for a first provider sign-in.
    client.get("/auth/me", headers={"X-CIOS-Install-Token": "test-install-token-01"})
    _set_clerk(client)
    r = _external_login(client, "clerk", _fixture_token("u-9", "owner@example.com", _CLERK_ISSUER))
    assert r.status_code == 200, r.text
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {r.json()['accessToken']}"}).json()
    assert me["role"] == "owner"


def test_fixture_token_wrong_issuer_rejected(client):
    _set_clerk(client)
    token = _fixture_token("u-1", "one@example.com", "https://someone-else.example/")
    assert _external_login(client, "clerk", token).status_code == 401


def test_fixture_token_tampered_rejected(client):
    _set_clerk(client)
    token = _fixture_token("u-1", "one@example.com", _CLERK_ISSUER, tamper=True)
    assert _external_login(client, "clerk", token).status_code == 401


def test_fixture_token_without_email_rejected(client):
    _set_clerk(client)
    token = jwt.encode({"sub": "u-1", "iss": _CLERK_ISSUER}, _PRIV_PEM,
                       algorithm="RS256", headers={"kid": _FIXTURE_KID})
    assert _external_login(client, "clerk", token).status_code == 401


def test_fixture_auth0_token_verifies(client):
    _set_auth0(client)
    token = _fixture_token("auth0|abc", "auth0user@example.com", _AUTH0_ISSUER)
    r = _external_login(client, "auth0", token)
    assert r.status_code == 200, r.text
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {r.json()['accessToken']}"}).json()
    assert me["role"] == "owner"
    assert me["authProvider"] == "auth0"


def test_email_clash_across_providers_is_409(client):
    r = client.post("/auth/register", json={"email": "clash@example.com",
                                            "password": "Password12345"})
    assert r.status_code == 201, r.text
    client.cookies.clear()
    _set_clerk(client)
    token = _fixture_token("clerk-other", "clash@example.com", _CLERK_ISSUER)
    r = _external_login(client, "clerk", token)
    assert r.status_code == 409
    assert "local" in r.json()["message"]


def test_register_blocked_when_provider_is_external(client):
    _set_clerk(client)
    r = client.post("/auth/register", json={"email": "new@example.com",
                                            "password": "Password12345"})
    assert r.status_code == 409
    assert "clerk" in r.json()["message"]
    # Switching back to local re-opens local registration.
    client.post("/auth/provider", headers={"X-CIOS-Install-Token": "test-install-token-01"},
                json={"provider": "local"})
    r = client.post("/auth/register", json={"email": "new@example.com",
                                            "password": "Password12345"})
    assert r.status_code == 201, r.text


def test_local_login_still_works_for_existing_password_user(client):
    r = client.post("/auth/register", json={"email": "legacy@example.com",
                                            "password": "Password12345"})
    assert r.status_code == 201, r.text
    client.cookies.clear()
    _set_clerk(client)
    r = client.post("/auth/login", json={"email": "legacy@example.com",
                                         "password": "Password12345"})
    assert r.status_code == 200, r.text


# --- Authorize / callback / exchange round-trip -------------------------


def test_authorize_redirects_to_provider(client):
    _set_clerk(client)
    r = client.get("/auth/clerk/authorize", follow_redirects=False)
    assert r.status_code == 302
    location = r.headers["location"]
    assert location.startswith(_CLERK_ISSUER + "oauth/authorize?")
    assert "client_id=fixture-client-id" in location
    assert "response_type=code" in location
    assert "state=" in location


def test_authorize_refuses_wrong_provider_for_install(client):
    _set_clerk(client)
    r = client.get("/auth/auth0/authorize", follow_redirects=False)
    assert r.status_code == 409


def test_authorize_refuses_unconfigured_provider(client):
    r = client.get("/auth/clerk/authorize", follow_redirects=False)
    assert r.status_code == 409


def test_callback_exchange_round_trip_and_single_use(client, monkeypatch):
    _set_clerk(client)
    id_token = _fixture_token("clerk-cb-1", "callback@example.com", _CLERK_ISSUER,
                              name="Callback Person")
    seen = {}

    def _fake_post(url, data):
        seen["url"] = url
        seen["data"] = data
        assert data["code"] == "auth-code-1"
        return {"id_token": id_token, "refresh_token": "fixture-provider-refresh"}

    monkeypatch.setattr("src.core.auth_providers.post_token_endpoint", _fake_post)
    state = new_oauth_state("clerk")
    r = client.get("/auth/clerk/callback", params={"code": "auth-code-1", "state": state},
                   follow_redirects=False)
    assert r.status_code == 302, r.text
    location = r.headers["location"]
    assert location.startswith("/login?exchange=")
    assert seen["url"] == _CLERK_ISSUER + "oauth/token"
    exchange = location.split("exchange=", 1)[1]

    r = client.post("/auth/external-exchange", json={"exchangeToken": exchange})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["email"] == "callback@example.com"
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {body['accessToken']}"}).json()
    assert me["role"] == "owner"
    # The exchange token is single-use: replaying it fails.
    assert client.post("/auth/external-exchange", json={"exchangeToken": exchange}).status_code == 401


def test_callback_rejects_bad_state(client):
    _set_clerk(client)
    r = client.get("/auth/clerk/callback", params={"code": "x", "state": "not-a-state"},
                   follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("/login?error=provider_signin_failed")


def test_callback_exchange_failure_redirects_to_login_error(client, monkeypatch):
    _set_clerk(client)

    def _fake_post(url, data):
        raise RuntimeError("provider down")

    monkeypatch.setattr("src.core.auth_providers.post_token_endpoint", _fake_post)
    state = new_oauth_state("clerk")
    r = client.get("/auth/clerk/callback", params={"code": "x", "state": state},
                   follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("/login?error=provider_signin_failed")


# --- Sign-out / revocation ------------------------------------------------


def test_me_reports_can_manage_install(client):
    me = client.get("/auth/me", headers={"X-CIOS-Install-Token": "test-install-token-01"}).json()
    assert me["canManageInstall"] is True
    first = client.post("/auth/register", json={"email": "owner2@example.com",
                                                "password": "Password12345"})
    assert first.status_code == 201, first.text
    second = client.post("/auth/register", json={"email": "plain2@example.com",
                                                 "password": "Password12345"})
    assert second.status_code == 201, second.text
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {second.json()['accessToken']}"}).json()
    assert me["role"] == "user"
    assert me["canManageInstall"] is False


def test_provider_logout_revokes_cios_and_provider_tokens(client):
    _set_clerk(client)
    token = _fixture_token("clerk-lo-1", "logout@example.com", _CLERK_ISSUER)
    login = _external_login(client, "clerk", token)
    assert login.status_code == 200, login.text
    access = login.json()["accessToken"]
    refresh = login.json()["refreshToken"]
    client.cookies.clear()
    # Pretend the provider returned a refresh token at sign-in.
    from src.core.vault import auth_provider_token_name, set_secret

    user_id = login.json()["user"]["id"]
    set_secret(auth_provider_token_name(user_id, "clerk"), "fixture-provider-refresh")
    r = client.post("/auth/provider/logout", headers={"Authorization": f"Bearer {access}"},
                    json={"refreshToken": refresh})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "clerk"
    # Clerk has no hosted logout URL without a session id (ADR-027).
    assert body["providerLogoutUrl"] is None
    # The CIOS refresh token is revoked: it cannot refresh any more.
    assert client.post("/auth/refresh", json={"refreshToken": refresh}).status_code == 401
    # The stored provider token is gone from the vault.
    from src.core.vault import get_secret

    assert get_secret(auth_provider_token_name(user_id, "clerk")) is None


def test_provider_logout_url_for_auth0(client):
    _set_auth0(client)
    token = _fixture_token("auth0|lo", "logout0@example.com", _AUTH0_ISSUER)
    login = _external_login(client, "auth0", token)
    assert login.status_code == 200, login.text
    client.cookies.clear()
    r = client.post("/auth/provider/logout",
                    headers={"Authorization": f"Bearer {login.json()['accessToken']}"},
                    json={"refreshToken": login.json()["refreshToken"]})
    assert r.status_code == 200, r.text
    assert r.json()["providerLogoutUrl"].startswith(
        f"https://{_AUTH0_DOMAIN}/v2/logout?client_id=fixture-client-id")


# --- Migration 0007: legacy seed cleanup ---------------------------------


def _migration_db(tmp_path, monkeypatch, owned: bool) -> tuple[str, str]:
    """Throwaway SQLite file with the real Alembic history applied
    and one legacy seed row (owning a settings row when ``owned``).
    Returns (db_path, legacy_user_id)."""
    from alembic.config import Config
    from sqlalchemy.orm import sessionmaker

    from alembic import command
    from src.models.models import Settings as SettingsModel
    from src.models.models import User

    db_path = tmp_path / f"mig-{'owned' if owned else 'orphan'}.db"
    monkeypatch.setenv("CIOS_DATABASE_URL", f"sqlite:///{db_path}")
    ini = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    cfg = Config(ini)
    # script_location in alembic.ini is relative: resolve it against
    # the ini file, not the process working directory.
    cfg.set_main_option("script_location",
                        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic")))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    # 0001 creates the schema; head applies the seed cleanup (a no-op:
    # no seed rows exist yet).
    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite:///{db_path}")
    session = sessionmaker(bind=engine)()
    legacy = User(id=str(uuid.uuid4()), email="local@cios.local", role="user")
    session.add(legacy)
    session.flush()
    if owned:
        session.add(SettingsModel(id=str(uuid.uuid4()), user_id=legacy.id))
    session.commit()
    legacy_id = legacy.id
    session.close()
    # Head is already recorded, so step back to 0006 and upgrade to
    # head again: that runs 0007's real upgrade path (the same code
    # path init_db runs on a real install upgrade), with the seed row
    # now in place.
    command.downgrade(cfg, "0006_calendar_event_fields")
    command.upgrade(cfg, "head")
    return str(db_path), legacy_id


def test_migration_removes_orphan_seed(tmp_path, monkeypatch):
    """An orphan legacy seed row (no dependent rows) is removed."""
    import sqlite3

    db_path, _ = _migration_db(tmp_path, monkeypatch, owned=False)
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM users WHERE email = 'local@cios.local'").fetchone()[0] == 0
    conn.close()


def test_migration_keeps_seed_that_owns_data(tmp_path, monkeypatch):
    """A legacy seed row that owns a settings row is left in place —
    deleting it would destroy the data it owns."""
    import sqlite3

    db_path, legacy_id = _migration_db(tmp_path, monkeypatch, owned=True)
    conn = sqlite3.connect(db_path)
    remaining = [row[0] for row in conn.execute("SELECT id FROM users WHERE email = 'local@cios.local'")]
    assert remaining == [legacy_id]
    assert conn.execute("SELECT COUNT(*) FROM settings WHERE user_id = ?",
                        (legacy_id,)).fetchone()[0] == 1
    conn.close()

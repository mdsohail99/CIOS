"""Phase 0.3 security hardening tests:
- P0 privilege-escalation fix (forged X-CIOS-Install-Token cannot elevate role)
- Loopback + local-only enforcement for X-CIOS-Install-Token
- HttpOnly, SameSite=Lax cookie auth lifecycle (/register -> /me -> /refresh -> /revoke)
- Strict cookie-CSRF (blocks evil Origin and empty Origin/Referer/Sec-Fetch-Site)
- Security headers (Permissions-Policy microphone=(self), strict CSP script-src 'self')
- Windows DPAPI + Fernet durable vault persistence across subprocess restart
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from _helpers import HEADERS
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from src.core.config import settings as app_settings
from src.core.security import ACCESS_COOKIE, REFRESH_COOKIE, get_current_user
from src.core.vault import delete_secret, get_secret, set_secret
from src.main import app


@pytest.fixture(autouse=True)
def _no_rate_limit():
    old = app_settings.rate_limit_enabled
    app_settings.rate_limit_enabled = False
    yield
    app_settings.rate_limit_enabled = old


def _register_owner_and_user(client: TestClient) -> tuple[str, str]:
    r1 = client.post(
        "/auth/register",
        json={"email": "sec-owner@example.com", "password": "Password12345"},
    )
    assert r1.status_code == 201, r1.text
    r2 = client.post(
        "/auth/register",
        json={"email": "sec-user@example.com", "password": "Password12345"},
    )
    assert r2.status_code == 201, r2.text
    client.cookies.clear()
    return r1.json()["accessToken"], r2.json()["accessToken"]


# --- P0 Privilege-Escalation Fix ------------------------------------------


def test_p0_forged_install_token_cannot_escalate_regular_user(client):
    """Regression for P0: a normal user JWT + forged X-CIOS-Install-Token must
    never elevate to owner on require_role or require_permission endpoints."""
    _owner_jwt, user_jwt = _register_owner_and_user(client)
    forged_headers = {
        "Authorization": f"Bearer {user_jwt}",
        "X-CIOS-Install-Token": "bogus-forged-token",
    }

    # require_role("owner") endpoint
    r_provider = client.post(
        "/auth/provider",
        headers=forged_headers,
        json={"provider": "clerk", "clerkIssuer": "https://evil.example/"},
    )
    assert r_provider.status_code == 403, r_provider.text
    assert r_provider.json()["code"] == "FORBIDDEN"

    # require_permission(..., "owner", "admin") endpoint
    r_backup = client.post("/api/v1/admin/backup", headers=forged_headers)
    assert r_backup.status_code == 403, r_backup.text
    assert r_backup.json()["code"] == "FORBIDDEN"

    # /auth/me must also report canManageInstall == False
    r_me = client.get("/auth/me", headers=forged_headers)
    assert r_me.status_code == 200, r_me.text
    assert r_me.json()["role"] == "user"
    assert r_me.json()["canManageInstall"] is False


def test_install_token_rejected_in_non_local_environment(client, monkeypatch):
    """Real X-CIOS-Install-Token must be rejected (401) when environment != local."""
    monkeypatch.setattr(app_settings, "environment", "production")
    r = client.get("/auth/me", headers=HEADERS)
    assert r.status_code == 401, r.text


def test_install_token_rejected_from_non_loopback_client(db):
    """Real X-CIOS-Install-Token must be rejected (401) from an external client IP."""
    external_req = Request({
        "type": "http",
        "method": "GET",
        "path": "/auth/me",
        "headers": [(b"x-cios-install-token", app_settings.install_token.encode())],
        "query_string": b"",
        "server": ("api.example.com", 443),
        "scheme": "https",
        "client": ("203.0.113.10", 54321),
    })
    with pytest.raises(HTTPException) as exc_info:
        get_current_user(external_req, None, db)
    assert exc_info.value.status_code == 401


def test_install_token_accepted_from_loopback_in_local_env(db):
    """Real X-CIOS-Install-Token from 127.0.0.1 in local env authenticates as owner."""
    local_req = Request({
        "type": "http",
        "method": "GET",
        "path": "/auth/me",
        "headers": [(b"x-cios-install-token", app_settings.install_token.encode())],
        "query_string": b"",
        "server": ("127.0.0.1", 8000),
        "scheme": "http",
        "client": ("127.0.0.1", 54321),
    })
    user = get_current_user(local_req, None, db)
    assert user is not None
    assert local_req.state.role == "owner"
    assert local_req.state.auth_method == "install_token"


# --- HttpOnly, SameSite=Lax Cookie Auth Lifecycle -------------------------


def test_cookie_auth_full_lifecycle(client):
    """Register -> Set-Cookie (HttpOnly, SameSite=Lax) -> /auth/me via cookie ->
    /auth/refresh via cookie (rotates + revokes old) -> /auth/revoke clears cookies."""
    reg = client.post(
        "/auth/register",
        json={"email": "cookie-life@example.com", "password": "Password12345", "name": "Cookie User"},
    )
    assert reg.status_code == 201, reg.text
    set_cookies = reg.headers.get_list("set-cookie")
    assert len(set_cookies) >= 2, set_cookies

    access_sc = next((c for c in set_cookies if c.startswith(f"{ACCESS_COOKIE}=")), "")
    refresh_sc = next((c for c in set_cookies if c.startswith(f"{REFRESH_COOKIE}=")), "")
    assert access_sc, set_cookies
    assert refresh_sc, set_cookies
    for sc in (access_sc, refresh_sc):
        lower = sc.lower()
        assert "httponly" in lower, sc
        assert "samesite=lax" in lower, sc
    assert "path=/" in access_sc.lower()
    assert "path=/auth" in refresh_sc.lower()

    old_refresh = reg.json()["refreshToken"]
    assert client.cookies.get(ACCESS_COOKIE) == reg.json()["accessToken"]
    assert client.cookies.get(REFRESH_COOKIE) == old_refresh

    # /auth/me via cookie ONLY (no Authorization header, no install token)
    me = client.get("/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "cookie-life@example.com"
    assert me.json()["role"] == "owner"
    assert me.json()["canManageInstall"] is True

    # /auth/refresh via cookie ONLY (omitted body, allowed same-origin)
    ref = client.post("/auth/refresh", headers={"Origin": "http://127.0.0.1:5173"})
    assert ref.status_code == 200, ref.text
    new_refresh = ref.json()["refreshToken"]
    assert new_refresh and new_refresh != old_refresh
    assert client.cookies.get(REFRESH_COOKIE) == new_refresh

    # Old refresh token was rotated & revoked: replaying it fails with 401
    replay = client.post(
        "/auth/refresh",
        json={"refreshToken": old_refresh},
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    assert replay.status_code == 401, replay.text

    # /auth/revoke via cookie ONLY clears both cookies and revokes the current refresh token
    rev = client.post("/auth/revoke", headers={"Origin": "http://127.0.0.1:5173"})
    assert rev.status_code == 204, rev.text
    rev_cookies = rev.headers.get_list("set-cookie")
    assert any(c.startswith(f"{ACCESS_COOKIE}=") and "max-age=0" in c.lower() for c in rev_cookies)
    assert any(c.startswith(f"{REFRESH_COOKIE}=") and "max-age=0" in c.lower() for c in rev_cookies)

    # Cookie jar is cleared -> /auth/me now 401, and revoked refresh token cannot refresh
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/refresh", json={"refreshToken": new_refresh}).status_code == 401


# --- Strict Cookie-CSRF & Security Headers --------------------------------


def test_strict_cookie_csrf_enforcement(client):
    """Cookie-authenticated mutations must reject evil Origin AND empty
    Origin+Referer without Sec-Fetch-Site: same-origin; local Origin,
    Sec-Fetch-Site: same-origin, and Bearer-only CLI calls succeed."""
    reg = client.post(
        "/auth/register",
        json={"email": "csrf-user@example.com", "password": "Password12345"},
    )
    assert reg.status_code == 201, reg.text
    bearer_token = reg.json()["accessToken"]

    # 1. Cookie-authenticated mutation with evil Origin -> 403 CSRF_ORIGIN_REJECTED
    r_evil = client.patch(
        "/auth/me",
        json={"name": "Evil"},
        headers={"Origin": "https://evil.example"},
    )
    assert r_evil.status_code == 403, r_evil.text
    assert r_evil.json()["code"] == "CSRF_ORIGIN_REJECTED"

    # 2. Cookie-authenticated mutation with EMPTY Origin + empty Referer + no Sec-Fetch-Site -> 403
    r_empty = client.patch("/auth/me", json={"name": "EmptyOrigin"})
    assert r_empty.status_code == 403, r_empty.text
    assert r_empty.json()["code"] == "CSRF_ORIGIN_REJECTED"

    # Same for cookie-authenticated /auth/refresh with empty Origin/Referer/Sec-Fetch-Site
    r_ref_empty = client.post("/auth/refresh")
    assert r_ref_empty.status_code == 403, r_ref_empty.text
    assert r_ref_empty.json()["code"] == "CSRF_ORIGIN_REJECTED"

    # 3. Cookie-authenticated mutation with allowed local Origin (incl. Windows Tauri) -> succeeds
    r_local = client.patch(
        "/auth/me",
        json={"name": "LocalOrigin"},
        headers={"Origin": "http://127.0.0.1:5173"},
    )
    assert r_local.status_code == 200, r_local.text
    assert r_local.json()["name"] == "LocalOrigin"

    r_tauri = client.patch(
        "/auth/me",
        json={"name": "TauriWindowsOrigin"},
        headers={"Origin": "http://tauri.localhost"},
    )
    assert r_tauri.status_code == 200, r_tauri.text
    assert r_tauri.json()["name"] == "TauriWindowsOrigin"

    # 4. Cookie-authenticated mutation with Sec-Fetch-Site: same-origin -> succeeds
    r_sfs = client.patch(
        "/auth/me",
        json={"name": "SameOriginHeader"},
        headers={"Sec-Fetch-Site": "same-origin"},
    )
    assert r_sfs.status_code == 200, r_sfs.text
    assert r_sfs.json()["name"] == "SameOriginHeader"

    # 5. Bearer-only CLI request with empty Origin (no cookies) -> succeeds
    cli = TestClient(app)
    r_cli = cli.patch(
        "/auth/me",
        json={"name": "CliBearer"},
        headers={"Authorization": f"Bearer {bearer_token}"},
    )
    assert r_cli.status_code == 200, r_cli.text
    assert r_cli.json()["name"] == "CliBearer"


def test_cookie_csrf_blocks_forged_header_bypass_vectors(client):
    """Regression: unvalidated/forged Authorization or X-CIOS-Install-Token headers
    must NEVER exempt a cookie-carrying mutation from the empty-Origin CSRF gate."""
    reg = client.post(
        "/auth/register",
        json={"email": "csrf-bypass@example.com", "password": "Password12345"},
    )
    assert reg.status_code == 201, reg.text
    assert client.cookies.get(ACCESS_COOKIE)
    assert client.cookies.get(REFRESH_COOKIE)

    # 1. PATCH /api/v1/settings with cios_access cookie + forged X-CIOS-Install-Token + empty Origin
    r1 = client.patch(
        "/api/v1/settings",
        json={"minMatch": 40},
        headers={"X-CIOS-Install-Token": "bogus"},
    )
    assert r1.status_code == 403, r1.text
    assert r1.json()["code"] == "CSRF_ORIGIN_REJECTED"

    # 2. POST /auth/refresh with cios_refresh cookie + forged X-CIOS-Install-Token + empty Origin
    r2 = client.post(
        "/auth/refresh",
        headers={"X-CIOS-Install-Token": "bogus"},
    )
    assert r2.status_code == 403, r2.text
    assert r2.json()["code"] == "CSRF_ORIGIN_REJECTED"

    # 3. POST /auth/refresh with cios_refresh cookie + forged Authorization: Bearer + empty Origin
    r3 = client.post(
        "/auth/refresh",
        headers={"Authorization": "Bearer bogus"},
    )
    assert r3.status_code == 403, r3.text
    assert r3.json()["code"] == "CSRF_ORIGIN_REJECTED"

    # 4. POST /auth/revoke with cios_refresh cookie + forged Authorization: Bearer + empty Origin
    r4 = client.post(
        "/auth/revoke",
        headers={"Authorization": "Bearer bogus"},
    )
    assert r4.status_code == 403, r4.text
    assert r4.json()["code"] == "CSRF_ORIGIN_REJECTED"


def test_security_headers_permissions_policy_and_csp(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert "microphone=(self)" in r.headers["permissions-policy"]
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    assert "http://127.0.0.1:*" in csp
    assert "http://localhost:*" in csp
    assert "ws://127.0.0.1:*" in csp
    assert "ws://localhost:*" in csp


def test_csp_allows_blob_pdf_preview_without_weakening_script_or_framing(client):
    """Phase 8.1: CSP permits same-origin/blob PDF preview frames & objects
    while keeping script-src 'self' and frame-ancestors 'none' intact."""
    r = client.get("/health")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "frame-src 'self' blob:" in csp
    assert "object-src 'self' blob:" in csp
    assert "frame-ancestors 'none'" in csp
    script_directive = csp.split("script-src", 1)[1].split(";", 1)[0]
    assert "'self'" in script_directive
    assert "blob:" not in script_directive
    assert "'unsafe-inline'" not in script_directive


# --- Windows DPAPI + Fernet Vault Persistence -----------------------------


def test_dpapi_vault_persists_across_subprocess_restart_without_plaintext(tmp_path, monkeypatch):
    """Write a secret via vault.set_secret (dpapi backend), verify zero
    plaintext on disk, read back in a fresh Python subprocess with cleared
    CIOS_SECRET_* env vars, and verify delete_secret removes it."""
    vault_dir = tmp_path / "vault"
    secret_name = "llm_dpapi_test_openai"
    secret_value = "sk-dpapi-canary-987654321-xyz"

    monkeypatch.setenv("CIOS_VAULT_DIR", str(vault_dir))
    monkeypatch.setattr(app_settings, "vault_backend", "dpapi")

    set_secret(secret_name, secret_value)

    # Secret must NOT be stored in os.environ
    assert os.environ.get(f"CIOS_SECRET_{secret_name.upper()}") is None

    # Encrypted files must exist and contain zero plaintext secret or key name
    vault_file = vault_dir / "vault.enc"
    key_file = vault_dir / ("master.key.dpapi" if sys.platform == "win32" else "master.key")
    assert vault_file.is_file()
    assert key_file.is_file()
    raw_vault = vault_file.read_bytes()
    raw_key = key_file.read_bytes()
    assert secret_value.encode() not in raw_vault
    assert secret_name.encode() not in raw_vault
    assert secret_value.encode() not in raw_key

    # Fresh subprocess with zero CIOS_SECRET_* env vars must read back the exact secret
    api_root = Path(__file__).resolve().parents[2]
    clean_env = {
        k: v for k, v in os.environ.items() if not k.startswith("CIOS_SECRET_")
    }
    clean_env["CIOS_VAULT_DIR"] = str(vault_dir)
    clean_env["CIOS_VAULT_BACKEND"] = "dpapi"
    clean_env["CIOS_INSTALL_TOKEN"] = "test-install-token-01"
    clean_env["CIOS_JWT_SECRET"] = "test-jwt-secret-1234"

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from src.core.vault import get_secret; "
                f"print(get_secret({secret_name!r}) or '')"
            ),
        ],
        cwd=str(api_root),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == secret_value

    # delete_secret removes it durably
    delete_secret(secret_name)
    assert get_secret(secret_name) is None

    proc_after = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from src.core.vault import get_secret; "
                f"print('NONE' if get_secret({secret_name!r}) is None else 'PRESENT')"
            ),
        ],
        cwd=str(api_root),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc_after.stdout.strip() == "NONE"


def test_keychain_backend_falls_back_to_durable_dpapi_vault(tmp_path, monkeypatch):
    """When vault_backend='keychain' and keyring fails, secrets persist in the
    DPAPI/Fernet encrypted file rather than ephemeral os.environ."""
    vault_dir = tmp_path / "keychain-fallback"
    monkeypatch.setenv("CIOS_VAULT_DIR", str(vault_dir))
    monkeypatch.setattr(app_settings, "vault_backend", "keychain")

    class _BrokenKeyring:
        @staticmethod
        def get_password(_service: str, _name: str):
            raise RuntimeError("no OS keychain available")

        @staticmethod
        def set_password(_service: str, _name: str, _value: str):
            raise RuntimeError("no OS keychain available")

        @staticmethod
        def delete_password(_service: str, _name: str):
            raise RuntimeError("no OS keychain available")

    monkeypatch.setitem(sys.modules, "keyring", _BrokenKeyring)

    set_secret("llm_fallback_user_anthropic", "sk-ant-fallback-secret")
    assert os.environ.get("CIOS_SECRET_LLM_FALLBACK_USER_ANTHROPIC") is None
    assert get_secret("llm_fallback_user_anthropic") == "sk-ant-fallback-secret"
    assert (vault_dir / "vault.enc").is_file()

    delete_secret("llm_fallback_user_anthropic")
    assert get_secret("llm_fallback_user_anthropic") is None


def test_default_vault_backend_persists_across_restarts_without_env_override(tmp_path):
    """With CIOS_VAULT_BACKEND unset, two fresh Python subprocesses persist
    secrets durably instead of falling back to ephemeral os.environ."""
    vault_dir = tmp_path / "default-vault"
    api_root = Path(__file__).resolve().parents[2]
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CIOS_SECRET_") and k != "CIOS_VAULT_BACKEND"
    }
    clean_env["CIOS_VAULT_DIR"] = str(vault_dir)
    clean_env["CIOS_INSTALL_TOKEN"] = "test-install-token-01"
    clean_env["CIOS_JWT_SECRET"] = "test-jwt-secret-1234"
    name = "llm_default_restart_probe"
    val = "sk-default-durable-test-9911"

    subprocess.run(
        [
            sys.executable,
            "-c",
            f"from src.core.vault import set_secret; set_secret({name!r}, {val!r})",
        ],
        cwd=str(api_root),
        env=clean_env,
        check=True,
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from src.core.vault import get_secret, delete_secret; print(get_secret({name!r}) or ''); delete_secret({name!r})",
        ],
        cwd=str(api_root),
        env=clean_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == val


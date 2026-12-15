"""Auth CORE (ADR-006): local per-install token + bearer JWT, RBAC, revocation.

- Local-first API binds 127.0.0.1; auth via X-CIOS-Install-Token.
- Cloud: short-lived JWT access token + rotating refresh token.
- Roles: owner | admin | user. RBAC enforced server-side.
- Revoked refresh tokens are stored in the database
  (``revoked_refresh_tokens`` table) so a restart never forgets a
  revocation. Only the SHA-256 hash of a token is stored, never the
  token itself.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection

from ..models.models import RevokedRefreshToken, User
from ..models.models import Settings as SettingsModel
from .config import secret_is_acceptable, settings
from .database import get_db
from .paths import repo_root

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
_bearer = HTTPBearer(auto_error=False)

ROLES = {"owner", "admin", "user"}
ACCESS_COOKIE = "cios_access"
REFRESH_COOKIE = "cios_refresh"
_LOOPBACK_HOSTS = frozenset({
    "127.0.0.1",
    "::1",
    "::ffff:127.0.0.1",
    "localhost",
    "testclient",
    "gate-check",
})
_LOOPBACK_HOST_HEADERS = frozenset({
    "127.0.0.1",
    "::1",
    "[::1]",
    "localhost",
    "testserver",
    "tauri.localhost",
})


def hash_refresh_token(token: str) -> str:
    """SHA-256 of a refresh token — what revocation stores and checks.
    The raw token is never persisted."""
    return hashlib.sha256(token.encode()).hexdigest()


def is_refresh_token_revoked(db: Session, token: str) -> bool:
    return db.query(RevokedRefreshToken).filter(
        RevokedRefreshToken.token_hash == hash_refresh_token(token)).first() is not None


def revoke_refresh_token(db: Session, token: str, user_id: str | None = None) -> RevokedRefreshToken:
    """Persist a refresh-token revocation. Idempotent: revoking twice
    returns the existing row. Decodes the token best-effort for its
    jti / expiry / subject; an undecodable token is still revoked by
    hash, so a stolen or malformed token can always be killed."""
    token_hash = hash_refresh_token(token)
    existing = db.query(RevokedRefreshToken).filter(
        RevokedRefreshToken.token_hash == token_hash).first()
    if existing:
        return existing
    jti = None
    expires_at = None
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm],
                             options={"verify_exp": False})
        jti = payload.get("jti")
        user_id = user_id or payload.get("sub")
        exp = payload.get("exp")
        if exp is not None:
            expires_at = datetime.fromtimestamp(exp, tz=UTC)
    except JWTError:
        pass
    row = RevokedRefreshToken(id=str(uuid.uuid4()), jti=jti, token_hash=token_hash,
                              user_id=str(user_id) if user_id else None,
                              expires_at=expires_at)
    db.add(row)
    db.flush()
    return row


def claim_single_use_token(db: Session, token: str, *, user_id: str | None = None) -> bool:
    """Atomically claim a single-use token (refresh / external-exchange) via unique INSERT."""
    token_hash = hash_refresh_token(token)
    jti = None
    expires_at = None
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm],
                             options={"verify_exp": False})
        jti = payload.get("jti")
        user_id = user_id or payload.get("sub")
        exp = payload.get("exp")
        if exp is not None:
            expires_at = datetime.fromtimestamp(exp, tz=UTC)
    except JWTError:
        pass
    row = RevokedRefreshToken(
        id=str(uuid.uuid4()),
        jti=jti,
        token_hash=token_hash,
        user_id=str(user_id) if user_id else None,
        expires_at=expires_at,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
        return True
    except IntegrityError:
        return False


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return pwd_context.verify(password, password_hash)


def create_access_token(user_id: uuid.UUID, role: str = "user") -> str:
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "role": role, "iat": now,
               "exp": now + timedelta(seconds=settings.jwt_expires_seconds)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_refresh_token(user_id: uuid.UUID) -> str:
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "type": "refresh", "jti": str(uuid.uuid4()),
               "iat": now, "exp": now + timedelta(seconds=settings.refresh_expires_seconds)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except JWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid token") from exc


# Namespace UUID for the deterministic per-install holder id below.
# A fixed namespace identifier, not a secret: it only scopes the
# UUIDv5 derivation so the holder id cannot collide with any other
# UUIDv5 use.
_LOCAL_INSTALL_NAMESPACE = uuid.UUID("05c80170-4acd-4f0a-9455-9f5afb9f700a")


def local_install_user_id() -> str:
    """Deterministic id of the per-install holder, derived from the
    configured install token (SHA-256, then UUIDv5). Stable across
    restarts, different on every install (the token differs), and
    never a hardcoded identity: no email or display name lives in
    code. The token itself never enters the UUID input — only its
    SHA-256 digest does."""
    digest = hashlib.sha256(settings.install_token.encode()).hexdigest()
    return str(uuid.uuid5(_LOCAL_INSTALL_NAMESPACE, f"cios-local-install:{digest}"))


def local_install_user_email(user_id: str) -> str:
    """Non-deliverable placeholder address for the per-install holder.
    ``.invalid`` is the RFC 2606 reserved TLD for addresses that must
    never deliver; the local part is the derived id, so the address is
    unique per install and belongs to no real person. ``users.email``
    is NOT NULL, so a placeholder is required; the holder's real
    identity is whatever name they set in Profile, never this
    placeholder. No display name is ever stored for the holder."""
    return f"install-{user_id}@cios.invalid"


def get_local_install_user(db: Session) -> User:
    """Local-install holder: one per-install user row, created lazily
    on first install-token use. The row exists only so the holder's
    settings / profile / applications have a foreign-key anchor (FKs
    are enforced on SQLite); it carries no display name and no real
    email, and it never decides ownership — registration makes the
    first REAL registrant the owner (see routers/auth.py)."""
    user_id = local_install_user_id()
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        user = User(id=user_id, email=local_install_user_email(user_id),
                    name=None, auth_provider="local")
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _is_loopback_client(request: Request) -> bool:
    """True only when the TCP peer is loopback (or the explicit pytest/gate client)."""
    host = request.client.host if request.client else ""
    return host in _LOOPBACK_HOSTS


def _is_tailnet_proxied(request: HTTPConnection) -> bool:
    """True when the request arrived via a reverse proxy (Tailnet tsnet or system tailscale)."""
    return any(
        bool((request.headers.get(h) or "").strip())
        for h in (
            "x-cios-tailnet-proxy",
            "tailscale-user-login",
            "x-forwarded-for",
            "x-forwarded-host",
            "forwarded",
        )
    )


def _extract_host_without_port(raw_host: str) -> str:
    value = raw_host.strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        return value[: end + 1] if end != -1 else value
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def _is_loopback_host_header(request: HTTPConnection) -> bool:
    """Reject install-token auth for any non-loopback Host header (e.g. *.ts.net)."""
    raw_host = (request.headers.get("host") or "").strip()
    if raw_host:
        return _extract_host_without_port(raw_host) in _LOOPBACK_HOST_HEADERS
    server = request.scope.get("server")
    if isinstance(server, (tuple, list)) and server and server[0]:
        return _extract_host_without_port(str(server[0])) in _LOOPBACK_HOST_HEADERS
    return True


def _authenticate_jwt(request: Request, token: str, db: Session, *, auth_method: str) -> User:
    payload = decode_token(token)
    token_type = payload.get("type")
    if token_type == "refresh":
        raise HTTPException(status_code=401, detail="Refresh token cannot be used as access token")
    if token_type is not None:
        raise HTTPException(status_code=401, detail="Invalid access token type")
    try:
        user_id = uuid.UUID(str(payload.get("sub")))
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid token subject") from exc
    # User.id is String(36): compare as a plain string, never as a
    # uuid.UUID object (SQLite would miss the row).
    user = db.query(User).filter(User.id == str(user_id)).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    request.state.role = payload.get("role", "user")
    request.state.auth_method = auth_method
    return user


def get_current_user(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
                     db: Session = Depends(get_db)) -> User:
    # 1. Per-install token (local environment + direct loopback client + loopback Host + never Tailnet-proxied).
    install_token = request.headers.get("X-CIOS-Install-Token")
    if (
        install_token
        and settings.environment == "local"
        and _is_loopback_client(request)
        and not _is_tailnet_proxied(request)
        and _is_loopback_host_header(request)
        and secrets.compare_digest(install_token, settings.install_token)
    ):
        request.state.role = "owner"
        request.state.auth_method = "install_token"
        return get_local_install_user(db)
    # 2. Bearer JWT (Tauri / CLI / API clients).
    if credentials and credentials.credentials:
        return _authenticate_jwt(request, credentials.credentials, db, auth_method="bearer")
    # 3. HttpOnly access cookie (browser sessions).
    cookie_token = request.cookies.get(ACCESS_COOKIE)
    if cookie_token:
        return _authenticate_jwt(request, cookie_token, db, auth_method="cookie")
    raise HTTPException(status_code=401, detail="Missing or invalid credentials")


def require_role(*roles: str):
    def _check(request: Request, user: User = Depends(get_current_user)) -> User:
        role = getattr(request.state, "role", "user")
        if role not in roles:
            raise HTTPException(status_code=403, detail="Insufficient role")
        return user
    return _check


def get_user_settings(db: Session, user_id) -> SettingsModel:
    # user_id columns are String(36); always compare as a plain string,
    # never as a uuid.UUID object (SQLite would miss the row and the
    # subsequent insert would violate the UNIQUE constraint).
    user_id = str(user_id)
    row = db.query(SettingsModel).filter(SettingsModel.user_id == user_id).first()
    if not row:
        row = SettingsModel(id=str(uuid.uuid4()), user_id=str(user_id), mode="review",
                            auto_cap_per_day=settings.auto_cap_per_day_default)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


# --- Launch gate (docs/security/threat-model.md §7) -----------------------
# Code implementation of the spec's launch-gate checklist: every item
# is evaluated here and reported as pass / fail / manual. This NEVER
# blocks local use — it is a read-only report (GET /auth/launch-gate).
# Code-verifiable items are checked live — auth flows and rate limits
# are exercised, not read from config (see _check_auth_live /
# _check_rate_limits). Items that need human evidence report "manual"
# until that evidence is recorded in the repo.
#
# Evidence-file convention: a manual item passes when a Markdown file
# in docs/evidence/ (repo root, resolved from this file) contains a
# line of the exact form
#     Launch-gate: <item-id>: PASS [optional scope note]
# e.g. `Launch-gate: backups_tested: PASS`. Only what is actually
# evidenced is recorded — no marker line, no pass; a file whose own
# verdict is not green (e.g. the 2026-12-01 CI scans) carries no
# marker and the item stays manual. The optional scope note is
# surfaced in the gate detail, so a partial rehearsal is never
# reported as a full one. Evidence files are read, never executed,
# and only *.md files directly under docs/evidence/ are read. Where
# the docs/ directory is not shipped (packaged installs), every
# manual item stays manual: the gate fails closed.
# Local-first desktop releases need only the local subset of the gate
# (signed updates, per-install token, local data permissions, secret
# scan); the full cloud gate applies to any public/cloud launch.

_MANUAL_GATE_ITEMS: list[tuple[str, str, str]] = [
    ("penetration_test", "Penetration test completed, critical/high findings fixed",
     "Penetration test report not recorded — owner evidence required before public launch."),
    ("dependency_secret_scan", "Dependency scanning + secret scanning green in CI",
     "No CI scan evidence recorded — owner evidence required before public launch."),
    ("pii_encryption_redaction", "PII encryption at rest (cloud) + redaction verified in logs",
     "Cloud PII-encryption evidence not recorded — owner evidence required before public launch."),
    ("privacy_terms_export_delete", "Privacy policy + terms published; data export/delete tested end to end",
     "Privacy policy / terms / export-delete evidence not recorded — owner evidence required before public launch."),
    ("incident_runbook", "Incident runbook written and rehearsed",
     "Incident runbook rehearsal not recorded — owner evidence required before public launch."),
    ("backups_tested", "Backups tested (restore drill)",
     "Backup restore drill not recorded — owner evidence required before public launch."),
    ("scraping_legal_review", "Scraping legal review recorded per source",
     "Scraping legal review not recorded — owner evidence required before public launch."),
]


_EVIDENCE_DIR = repo_root() / "docs" / "evidence"
_EVIDENCE_MARKER = re.compile(r"^Launch-gate:\s*([a-z_]+):\s*PASS\b(.*)$", re.MULTILINE)


def _read_evidence() -> dict[str, tuple[str, str]]:
    """Scan the evidence directory for launch-gate marker lines.
    Returns {item_id: (filename, scope note)}; the first marker for
    an item wins. A missing or unreadable evidence directory means
    no evidence: every manual item stays manual."""
    found: dict[str, tuple[str, str]] = {}
    try:
        files = sorted(_EVIDENCE_DIR.glob("*.md"))
    except OSError:
        return found
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for match in _EVIDENCE_MARKER.finditer(text):
            found.setdefault(match.group(1), (path.name, match.group(2).strip()))
    return found


def _check_auth_live(db: Session) -> tuple[str, str]:
    """Exercise the real auth flows against the live schema, inside a
    SAVEPOINT that is always rolled back, so the probe leaves no rows
    behind: password hash/verify, access-token issue/decode, bearer
    auth resolving the user, refresh token rejected as an access
    token, persistent revocation (revoke -> revoked, revoke twice
    idempotent), bogus/missing credentials rejected, and RBAC (a plain
    user is denied an owner-only check; the install-token request
    passes it as owner)."""
    from fastapi.security import HTTPAuthorizationCredentials

    def _request(token: str | None = None, install_token: str | None = None) -> Request:
        headers: list[tuple[bytes, bytes]] = []
        if token is not None:
            headers.append((b"authorization", f"Bearer {token}".encode()))
        if install_token is not None:
            headers.append((b"x-cios-install-token", install_token.encode()))
        return Request({"type": "http", "method": "GET", "path": "/auth/me",
                        "headers": headers, "query_string": b"",
                        "server": ("testserver", 80), "scheme": "http",
                        "client": ("gate-check", 50000)})

    exercised: list[str] = []
    nested = None
    try:
        nested = db.begin_nested()
        uid = uuid.uuid4()
        user = User(id=str(uid), email=f"gate-probe-{uid}@cios.invalid",
                    name=None, password_hash=hash_password("GateProbeCorrect1"),
                    auth_provider="local", role="user")
        db.add(user)
        db.flush()
        assert verify_password("GateProbeCorrect1", str(user.password_hash))
        assert not verify_password("WrongPassword1", str(user.password_hash))
        exercised.append("password hash/verify")
        access = create_access_token(uid, "user")
        payload = decode_token(access)
        assert payload.get("sub") == str(uid) and payload.get("role") == "user"
        exercised.append("access-token issue/decode")
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=access)
        req = _request(access)
        got = get_current_user(req, creds, db)
        assert got.id == str(uid)
        assert getattr(req.state, "role", None) == "user"
        exercised.append("bearer auth resolves the user")
        refresh = create_refresh_token(uid)
        try:
            get_current_user(_request(refresh),
                             HTTPAuthorizationCredentials(scheme="Bearer", credentials=refresh), db)
            raise AssertionError("refresh token accepted as an access token")
        except HTTPException as exc:
            assert exc.status_code == 401
        exercised.append("refresh token rejected as access token")
        revoke_refresh_token(db, refresh, user_id=str(uid))
        assert is_refresh_token_revoked(db, refresh)
        revoke_refresh_token(db, refresh, user_id=str(uid))  # idempotent
        assert is_refresh_token_revoked(db, refresh)
        exercised.append("refresh revocation persisted and idempotent")
        for bad in ("bogus.token.value", None):
            try:
                bad_creds = (HTTPAuthorizationCredentials(scheme="Bearer", credentials=bad)
                             if bad is not None else None)
                get_current_user(_request(bad), bad_creds, db)
                raise AssertionError("bogus/missing credentials accepted")
            except HTTPException as exc:
                assert exc.status_code == 401
        exercised.append("bogus/missing credentials rejected")
        # RBAC: the plain user is denied an owner-only check (even with a forged install token)...
        forged_req = _request(access, install_token="forged-install-token")
        forged_user = get_current_user(forged_req, creds, db)
        for denied_req, denied_user in ((req, got), (forged_req, forged_user)):
            try:
                require_role("owner")(denied_req, denied_user)
                raise AssertionError("plain user passed an owner-only check")
            except HTTPException as exc:
                assert exc.status_code == 403
        require_role("user")(req, got)
        # ...while a validated local loopback install-token request (or owner JWT in non-local) passes.
        if settings.environment == "local":
            install_uid = local_install_user_id()
            if db.query(User).filter(User.id == install_uid).first() is None:
                db.add(User(id=install_uid, email=local_install_user_email(install_uid),
                            name=None, auth_provider="local"))
                db.flush()
            install_req = _request(install_token=settings.install_token)
            install_user = get_current_user(install_req, None, db)
            require_role("owner")(install_req, install_user)
        else:
            owner_access = create_access_token(uid, "owner")
            owner_req = _request(owner_access)
            owner_got = get_current_user(
                owner_req,
                HTTPAuthorizationCredentials(scheme="Bearer", credentials=owner_access),
                db,
            )
            require_role("owner")(owner_req, owner_got)
        exercised.append("RBAC: user denied owner-only, validated owner allowed")
        return "pass", "Auth flows exercised live: " + "; ".join(exercised) + "."
    except (AssertionError, SQLAlchemyError, ValueError, TypeError, RuntimeError) as exc:
        return "fail", f"Auth live exercise failed: {exc}"
    finally:
        if nested is not None:
            nested.rollback()


def _check_rate_limits() -> tuple[str, str]:
    """Exercise the real rate-limit middleware (main.rate_limit_middleware)
    with an isolated probe client, so the probe never consumes real
    callers' budget: 11 rapid calls to /auth/login (limit 10/min) must
    yield 10 passes and then a 429. The probe bucket is removed
    afterwards. Auto-cap enforcement is test-covered, not probed here.
    A live exercise is impossible outside a running app (e.g. the gate
    is called from async code, where asyncio.run cannot run) — then the
    item reports "manual" honestly instead of passing vacuously."""
    if not settings.rate_limit_enabled:
        return "fail", "Rate limiting is disabled in config (rate_limit_enabled=false)."
    try:
        from .. import main as main_mod

        _limit_for = main_mod._limit_for
        rate_limit_middleware = main_mod.rate_limit_middleware
    except (ImportError, AttributeError) as exc:
        detail = (f"Rate-limit middleware could not be loaded in this context ({exc}) — "
                  "live exercise not possible; evidence required.")
        return "manual", detail
    import asyncio

    from fastapi.responses import PlainTextResponse

    probe_key = "gate-check:/auth/login"

    async def _probe() -> list[int]:
        async def _ok(_request: Request) -> PlainTextResponse:
            return PlainTextResponse("ok")

        statuses: list[int] = []
        for _ in range(_limit_for("/auth/login") + 1):
            req = Request({"type": "http", "method": "POST", "path": "/auth/login",
                          "headers": [], "query_string": b"",
                          "server": ("testserver", 80), "scheme": "http",
                          "client": ("gate-check", 50000)})
            statuses.append((await rate_limit_middleware(req, _ok)).status_code)
        return statuses

    try:
        statuses = asyncio.run(_probe())
    except RuntimeError as exc:
        detail = (f"Rate-limit exercise could not run in this context ({exc}) — "
                  "evidence required.")
        return "manual", detail
    finally:
        try:
            from .state_store import get_state_store

            get_state_store().clear_rate_limit(f"rl:{probe_key}")
        except ImportError:
            pass
        buckets = getattr(main_mod, "_buckets", None)
        if isinstance(buckets, dict):
            buckets.pop(probe_key, None)
    limit = _limit_for("/auth/login")
    if statuses == [200] * limit + [429]:
        detail = (f"Rate-limit middleware exercised live: {limit} rapid /auth/login calls "
                  f"allowed, call {limit + 1} returned 429. Auto-cap enforcement is "
                  "test-covered, not probed here.")
        return "pass", detail
    detail = (f"Rate-limit probe did not enforce: /auth/login statuses were {statuses}, "
              f"expected {[200] * limit + [429]}.")
    return "fail", detail


def launch_gate_checks(db: Session) -> list[dict]:
    """Evaluate the launch-gate checklist. Returns one dict per item:
    {id, label, status, detail} with status pass | fail | manual."""
    from .audit import verify_chain  # deferred: audit imports models only

    checks: list[dict] = []

    def _add(item_id: str, label: str, status: str, detail: str) -> None:
        checks.append({"id": item_id, "label": label, "status": status, "detail": detail})

    # Auth live and tested: exercised for real (see _check_auth_live),
    # never a constant comparison.
    status, detail = _check_auth_live(db)
    _add("auth_live", "Auth live and tested (login, refresh, revoke, RBAC, session revocation)",
         status, detail)
    # Session revocation is persistent (not in-memory).
    try:
        count = db.query(RevokedRefreshToken).count()
        _add("persistent_revocation", "Session revocation persisted (survives restart)",
             "pass", f"Revocations stored in revoked_refresh_tokens ({count} recorded).")
    except SQLAlchemyError as exc:
        _add("persistent_revocation", "Session revocation persisted (survives restart)",
             "fail", f"Revocation table not queryable: {exc}")
    # Audit log hash chain intact.
    chain_ok, chain_detail = verify_chain(db)
    _add("audit_chain", "Audit log verification passing (hash chain intact)",
         "pass" if chain_ok else "fail", chain_detail)
    # Rate limits: exercised for real (see _check_rate_limits) — the
    # middleware must return 429 past the limit, not just be enabled.
    status, detail = _check_rate_limits()
    _add("rate_limits", "Rate limits + cost caps tested; Auto cap enforced server-side",
         status, detail)
    # Secrets must be configured. There are no defaults any more, so a
    # running app has secrets — but an explicitly-set published dev
    # placeholder or a too-short value still fails the gate.
    _add("jwt_secret_configured", "JWT secret configured (generated, not a dev default)",
         "pass" if secret_is_acceptable(settings.jwt_secret) else "fail",
         "Set CIOS_JWT_SECRET to a generated secret at install/setup time.")
    _add("install_token_configured", "Per-install token configured (generated, not a dev default)",
         "pass" if secret_is_acceptable(settings.install_token) else "fail",
         "Set CIOS_INSTALL_TOKEN to a generated token at install/setup time.")
    # Human-evidence items: pass only when a marker line is recorded
    # in docs/evidence/ (see _read_evidence); otherwise honestly manual.
    evidence = _read_evidence()
    for item_id, label, detail in _MANUAL_GATE_ITEMS:
        if item_id in evidence:
            filename, note = evidence[item_id]
            ev_detail = f"Evidence recorded in docs/evidence/{filename}."
            if note:
                ev_detail += f" Scope: {note}"
            _add(item_id, label, "pass", ev_detail)
        else:
            _add(item_id, label, "manual", detail)
    return checks


def launch_gate_status(db: Session) -> dict:
    """Full launch-gate report. launchReady is True only when every
    check passes; manual items fail until human evidence is recorded.
    localUseBlocked is always False: the gate never blocks local use."""
    checks = launch_gate_checks(db)
    return {"launchReady": all(c["status"] == "pass" for c in checks),
            "localUseBlocked": False, "checks": checks}

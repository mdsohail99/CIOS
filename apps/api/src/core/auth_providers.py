"""External sign-in providers (ADR-027): local / Clerk / Auth0.

Auth is core (ADR-006); only the provider is pluggable, and the
provider is chosen by the person setting up the install — in Settings
(the first-run setup step) or by environment — never a single owner
pick and never hardcoded. Local is the default for a local-first
install.

- The choice is install-level, not per-user: it is stored in the
  ``config`` table (``user_id`` NULL, ``plugin_id`` "auth", key
  "provider") when set in Settings, and that stored choice wins over
  the ``CIOS_AUTH_PROVIDER`` environment default.
- Provider credentials come from install config (env / the stored
  setup choice) and the vault — never from code. Secrets are never
  returned by any API: status reports only whether one is stored.
- Provider tokens are verified against the provider's JWKS (fetched
  from the provider's own ``/.well-known/jwks.json``) with issuer and
  audience checks — never a hardcoded key, never an unverified token.
- A first sign-in through a provider provisions a user from the
  provider's claims (email / name from the token, never a hardcoded
  identity). The first user with any credential — a password or a
  provider subject — is the owner (see routers/auth.py).
- Sign-out revokes the CIOS session exactly as local sign-out does
  (``/auth/revoke``); when the provider returned a refresh token it
  is stored per user in the vault and revoked at the provider too.
"""
from __future__ import annotations

import time
import uuid
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from ..models.models import ConfigEntry, Profile, User
from .audit import write_audit
from .config import settings
from .state_store import get_state_store
from .vault import (
    auth_provider_secret_name,
    auth_provider_token_name,
    delete_secret,
    get_secret,
    has_secret,
    set_secret,
)

AUTH_PROVIDERS = ("local", "clerk", "auth0")

# Install-level config rows (user_id NULL): the setup-time choice and
# the provider's non-secret fields, set in Settings. Secrets live in
# the vault (see vault.auth_provider_secret_name), never here.
_AUTH_PLUGIN_ID = "auth"
_AUTH_PROVIDER_KEY = "provider"
_AUTH_CONFIG_KEY = "provider_config"

# JWKS cache: {url: (fetched_at_epoch, jwks_dict)}. Keys rotate, so
# the cache is short-lived; a verification failure after a cache hit
# is retried once against a fresh fetch (see verify_provider_token).
_JWKS_TTL_SECONDS = 600
_jwks_cache: dict[str, tuple[float, dict]] = {}

# OAuth ``state`` tokens live in StateStore (single-use atomic CAS, 10 minutes).
_OAUTH_STATE_TTL_SECONDS = 600
_OAUTH_STATE_PREFIX = "oauth:auth:"


def _install_config_row(db: Session | None, key: str) -> ConfigEntry | None:
    if db is None:
        return None
    return db.query(ConfigEntry).filter(
        ConfigEntry.user_id.is_(None), ConfigEntry.plugin_id == _AUTH_PLUGIN_ID,
        ConfigEntry.key == key).first()


def get_auth_provider_choice(db: Session | None = None) -> str:
    """Effective sign-in provider for this install: the choice stored
    at setup time wins; otherwise the ``CIOS_AUTH_PROVIDER`` env
    default; otherwise local."""
    row = _install_config_row(db, _AUTH_PROVIDER_KEY)
    if row and isinstance(row.value, dict):
        stored = str(row.value.get("provider") or "").strip().lower()
        if stored in AUTH_PROVIDERS:
            return stored
    return settings.auth_provider


def get_auth_provider_choice_source(db: Session | None = None) -> str:
    """Where the effective choice came from: "setup" (stored in
    Settings), "environment" (CIOS_AUTH_PROVIDER set), or "default"."""
    if _install_config_row(db, _AUTH_PROVIDER_KEY) is not None:
        return "setup"
    if settings.auth_provider != "local":
        return "environment"
    return "default"


def _stored_provider_fields(db: Session | None) -> dict:
    row = _install_config_row(db, _AUTH_CONFIG_KEY)
    if row and isinstance(row.value, dict):
        return dict(row.value)
    return {}


def _field(stored: dict, provider: str, field: str, env_value: str) -> str:
    """One non-secret provider field: the stored setup value wins
    when present and non-empty, else the env value."""
    section = stored.get(provider)
    if isinstance(section, dict):
        value = str(section.get(field) or "").strip()
        if value:
            return value
    return (env_value or "").strip()


def get_auth_provider_config(db: Session | None = None) -> dict:
    """Effective provider configuration for this install. Secrets are
    never included — only whether one is stored."""
    stored = _stored_provider_fields(db)
    provider = get_auth_provider_choice(db)
    clerk_issuer = _field(stored, "clerk", "issuer", settings.clerk_issuer)
    auth0_domain = _field(stored, "auth0", "domain", settings.auth0_domain)
    return {
        "provider": provider,
        "source": get_auth_provider_choice_source(db),
        "clerk": {
            "issuer": clerk_issuer,
            "jwksUrl": _field(stored, "clerk", "jwksUrl", settings.clerk_jwks_url)
                       or (f"{clerk_issuer.rstrip('/')}/.well-known/jwks.json" if clerk_issuer else ""),
            "clientId": _field(stored, "clerk", "clientId", settings.clerk_client_id),
            "hasSecretKey": has_secret(auth_provider_secret_name("clerk", "secret_key")),
        },
        "auth0": {
            "domain": auth0_domain,
            "audience": _field(stored, "auth0", "audience", settings.auth0_audience),
            "jwksUrl": f"https://{auth0_domain}/.well-known/jwks.json" if auth0_domain else "",
            "clientId": _field(stored, "auth0", "clientId", settings.auth0_client_id),
            "hasClientSecret": has_secret(auth_provider_secret_name("auth0", "client_secret")),
        },
        "redirectUri": _field(stored, "common", "redirectUri", settings.auth_provider_redirect_uri),
    }


def set_auth_provider_choice(db: Session, provider: str, fields: dict | None = None,
                             secrets: dict | None = None) -> dict:
    """Persist a setup-time provider choice (install-level). Only the
    install owner may call this (enforced by the router). Non-secret
    fields go to the config table; secrets go to the vault. A secret
    field sent as an empty string leaves the stored secret alone;
    non-empty replaces it. Returns the effective config."""
    if provider not in AUTH_PROVIDERS:
        raise ValueError("provider must be local|clerk|auth0")
    row = _install_config_row(db, _AUTH_PROVIDER_KEY)
    if row:
        row.value = {"provider": provider}
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=None, plugin_id=_AUTH_PLUGIN_ID,
                           key=_AUTH_PROVIDER_KEY, value={"provider": provider},
                           updated_by="system:setup"))
    fields = fields or {}
    if fields:
        stored = _stored_provider_fields(db)
        for section, values in fields.items():
            if not isinstance(values, dict):
                continue
            merged = dict(stored.get(section) or {})
            for key, value in values.items():
                value = str(value or "").strip()
                if value:
                    merged[key] = value
                elif key in merged:
                    del merged[key]
            stored[section] = merged
        config_row = _install_config_row(db, _AUTH_CONFIG_KEY)
        if config_row:
            config_row.value = stored
            config_row.version += 1
        else:
            db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=None, plugin_id=_AUTH_PLUGIN_ID,
                               key=_AUTH_CONFIG_KEY, value=stored, updated_by="system:setup"))
    for provider_name, fields_map in (secrets or {}).items():
        if not isinstance(fields_map, dict):
            continue
        for field, value in fields_map.items():
            if value:
                set_secret(auth_provider_secret_name(provider_name, field), value)
    db.commit()
    return get_auth_provider_config(db)


# Install-level secrets, one per external provider: Clerk's secret key
# and Auth0's client secret. Local has no stored secret.
AUTH_PROVIDER_SECRET_FIELDS = {"clerk": "secret_key", "auth0": "client_secret"}


def revoke_auth_provider_secret(provider: str) -> None:
    """Remove the stored secret for an external sign-in provider from
    the vault. Idempotent: revoking when nothing is stored still
    succeeds. An empty secret field on save leaves the stored secret
    alone by design, so this is the only way to remove one through
    the API. This only removes what CIOS stored — it does not revoke
    anything at the provider (sign-out revocation already exists)."""
    field = AUTH_PROVIDER_SECRET_FIELDS.get(provider)
    if field is None:
        raise ValueError("provider must be clerk|auth0")
    delete_secret(auth_provider_secret_name(provider, field))


def provider_status(db: Session | None = None, config: dict | None = None) -> dict:
    """Honest status for the effective provider: "configured"
    (everything it needs is present), "not_configured" (nothing set
    up yet), or "misconfigured" (something is set but unusable).
    JWKS reachability is NOT checked here — it needs a network round
    trip, so the test endpoint does that (see test_provider)."""
    cfg = config or get_auth_provider_config(db)
    provider = cfg["provider"]
    if provider == "local":
        return {"provider": "local", "status": "configured",
                "detail": "Email and password sign-in on this install."}
    if provider == "clerk":
        issuer = cfg["clerk"]["issuer"]
        if not issuer:
            return {"provider": "clerk", "status": "not_configured",
                    "detail": "No Clerk issuer is set — add your Clerk instance URL in Settings."}
        if not issuer.startswith("https://"):
            return {"provider": "clerk", "status": "misconfigured",
                    "detail": "The Clerk issuer must be an https URL."}
        return {"provider": "clerk", "status": "configured",
                "detail": "Clerk is set up — sign-in goes through your Clerk instance."}
    domain = cfg["auth0"]["domain"]
    if not domain:
        return {"provider": "auth0", "status": "not_configured",
                "detail": "No Auth0 domain is set — add your Auth0 tenant domain in Settings."}
    if "://" in domain or "/" in domain:
        return {"provider": "auth0", "status": "misconfigured",
                "detail": "The Auth0 domain must be a bare domain, e.g. your-tenant.auth0.com."}
    return {"provider": "auth0", "status": "configured",
            "detail": "Auth0 is set up — sign-in goes through your Auth0 tenant."}


def _issuer_for(provider: str, cfg: dict) -> str:
    # Verbatim: the issuer claim must equal the configured issuer
    # exactly (a trailing slash matters — stripping it would make a
    # token for "https://x.example/" fail against "https://x.example").
    if provider == "clerk":
        return cfg["clerk"]["issuer"]
    return f"https://{cfg['auth0']['domain']}"


def _jwks_url_for(provider: str, cfg: dict) -> str:
    if provider == "clerk":
        return cfg["clerk"]["jwksUrl"]
    return cfg["auth0"]["jwksUrl"]


def _audience_for(provider: str, cfg: dict) -> str | None:
    if provider == "auth0":
        return cfg["auth0"]["audience"] or None
    return None


def _httpx_client(timeout: float) -> httpx.Client:
    """An httpx client that honours proxy env vars when they parse,
    and falls back to a direct connection when they don't. A
    malformed proxy list in the environment (e.g. a NO_PROXY with
    bracketed IPv6 entries) makes httpx raise InvalidURL at client
    construction — provider verification must not fail for that, so
    the fallback connects directly."""
    try:
        return httpx.Client(timeout=timeout, trust_env=True)
    except (httpx.InvalidURL, ValueError):  # malformed proxy environment; retry without it
        return httpx.Client(timeout=timeout, trust_env=False)


def fetch_jwks(url: str) -> dict:
    """Fetch a provider JWKS document. Kept as its own function so
    tests can substitute a fixture JWKS without touching the network."""
    with _httpx_client(10) as client:
        response = client.get(url)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        # ValueError, not TypeError, by design: it is the module's
        # verification-failure contract — callers catch ValueError
        # for every way a provider token cannot be verified.
        raise ValueError("JWKS document has no keys")  # noqa: TRY004
    return data


def get_jwks(url: str) -> dict:
    """Cached JWKS fetch (10 minutes). Keys rotate, so the cache is
    short-lived by design."""
    now = time.time()
    cached = _jwks_cache.get(url)
    if cached and cached[0] > now:
        return cached[1]
    jwks = fetch_jwks(url)
    _jwks_cache[url] = (now + _JWKS_TTL_SECONDS, jwks)
    return jwks


def test_provider(db: Session | None = None, config: dict | None = None) -> dict:
    """Actually reach the effective provider: fetch its JWKS and
    report what came back. This is the honest check behind the
    Settings "Test connection" button — status alone only checks
    that fields are present."""
    cfg = config or get_auth_provider_config(db)
    status = provider_status(db, cfg)
    if status["provider"] == "local":
        return {**status, "jwksKeys": None}
    if status["status"] != "configured":
        return {**status, "jwksKeys": None}
    url = _jwks_url_for(status["provider"], cfg)
    try:
        jwks = fetch_jwks(url)
        return {**status, "jwksKeys": len(jwks.get("keys", [])),
                "detail": f"Reached the provider's key endpoint ({len(jwks.get('keys', []))} keys)."}
    except (httpx.HTTPError, ValueError, TypeError, RuntimeError) as exc:
        return {"provider": status["provider"], "status": "misconfigured",
                "detail": f"Could not reach the provider's key endpoint: {exc}",
                "jwksKeys": None}


def _decode_with_jwks(token: str, jwks: dict, issuer: str, audience: str | None) -> dict:
    """Verify a provider token against a JWKS document: pick the key
    by ``kid`` (falling back to trying each key when the token
    carries no kid), then verify signature, issuer, audience and
    expiry. Raises ValueError on any failure."""
    try:
        header = jwt.get_unverified_header(token)
    except JWTError as exc:
        raise ValueError("Not a verifiable provider token") from exc
    kid = header.get("kid")
    keys = jwks.get("keys", [])
    candidates = [k for k in keys if k.get("kid") == kid] if kid else []
    if not candidates:
        candidates = keys
    last_error: Exception | None = None
    for key in candidates:
        try:
            options = {"verify_aud": audience is not None}
            return jwt.decode(token, key, algorithms=["RS256"], issuer=issuer,
                              audience=audience, options=options)
        except JWTError as exc:
            last_error = exc
    raise ValueError(f"Provider token did not verify: {last_error}")


def verify_provider_token(provider: str, token: str, db: Session | None = None,
                          config: dict | None = None) -> dict:
    """Verify a Clerk/Auth0 ID token against the provider (JWKS +
    issuer + audience + expiry). A cached JWKS that no longer
    verifies the token is refetched once, in case the provider
    rotated its keys. Returns the token claims. Raises ValueError
    when the token does not verify."""
    if provider not in ("clerk", "auth0"):
        raise ValueError("provider must be clerk|auth0")
    cfg = config or get_auth_provider_config(db)
    status = provider_status(db, cfg)
    if status["status"] != "configured":
        raise ValueError(f"{provider} is not configured: {status['detail']}")
    issuer = _issuer_for(provider, cfg)
    audience = _audience_for(provider, cfg)
    url = _jwks_url_for(provider, cfg)
    jwks = get_jwks(url)
    try:
        return _decode_with_jwks(token, jwks, issuer, audience)
    except ValueError:
        # The provider may have rotated keys since the cache was
        # filled: one fresh fetch before giving up.
        _jwks_cache.pop(url, None)
        return _decode_with_jwks(token, get_jwks(url), issuer, audience)


def claims_to_identity(provider: str, claims: dict) -> tuple[str, str | None, str]:
    """Profile from a verified provider token: email, name and the
    provider subject. The email must be present — a token without
    one cannot become an account (no invented address). The name is
    whatever the provider asserts, or None (never a hardcoded name)."""
    subject = str(claims.get("sub") or "").strip()
    if not subject:
        raise ValueError("Provider token has no subject")
    email = str(claims.get("email") or "").strip().lower()
    if "@" not in email:
        raise ValueError("Provider token has no email address")
    name = str(claims.get("name") or "").strip() or None
    if name is None:
        given = str(claims.get("given_name") or "").strip()
        family = str(claims.get("family_name") or "").strip()
        combined = f"{given} {family}".strip()
        name = combined or None
    return email, name, subject


def _first_credentialed_user_exists(db: Session) -> bool:
    """Whether any user already holds a credential — a password or a
    provider subject. The per-install holder row has neither, so it
    never decides ownership (see routers/auth.py)."""
    return db.query(User).filter(
        (User.password_hash.isnot(None)) | (User.auth_subject.isnot(None))).count() > 0


def provision_user_from_provider(db: Session, provider: str, claims: dict) -> tuple[User, bool]:
    """Find or create the user for a verified provider token.
    Returns (user, created). The first user with any credential is
    the owner; later users are regular users. An email already held
    by a different provider (or a local password account) is never
    silently linked — that would let one provider take over another
    account, so it is a 409 the user must resolve by signing in the
    way they originally did."""
    email, name, subject = claims_to_identity(provider, claims)
    existing = db.query(User).filter(
        User.auth_provider == provider, User.auth_subject == subject).first()
    if existing:
        if existing.email != email:
            existing.email = email
        if existing.name is None and name:
            existing.name = name
        db.commit()
        db.refresh(existing)
        write_audit(db, actor=f"user:{existing.id}", action="auth.provider_login",
                    entity_type="user", entity_id=existing.id, user_id=existing.id,
                    details={"auth_provider": provider})
        db.commit()
        return existing, False
    clash = db.query(User).filter(User.email == email).first()
    if clash:
        raise HTTPException(
            status_code=409,
            detail=f"An account with this email already exists — sign in with "
                   f"{clash.auth_provider or 'local'} instead")
    role = "owner" if not _first_credentialed_user_exists(db) else "user"
    user = User(id=str(uuid.uuid4()), email=email, name=name, password_hash=None,
                auth_provider=provider, auth_subject=subject, role=role)
    db.add(user)
    db.flush()
    db.add(Profile(id=str(uuid.uuid4()), user_id=user.id, name="Default", is_active=True))
    write_audit(db, actor=f"user:{user.id}", action="auth.provider_registered",
                entity_type="user", entity_id=user.id, user_id=user.id,
                details={"role": role, "auth_provider": provider})
    db.commit()
    db.refresh(user)
    return user, True


def new_oauth_state(provider: str) -> str:
    """One-time state value for the authorize round-trip (CSRF guard)."""
    state = uuid.uuid4().hex
    get_state_store().set(f"{_OAUTH_STATE_PREFIX}{state}", provider, ttl_seconds=_OAUTH_STATE_TTL_SECONDS)
    return state


def consume_oauth_state(state: str) -> str | None:
    """Validate and consume an authorize state value. Returns the
    provider it was issued for, or None when unknown / expired /
    already used."""
    provider = get_state_store().consume_once(f"{_OAUTH_STATE_PREFIX}{state}")
    return provider if isinstance(provider, str) else None


def authorize_url(provider: str, redirect_uri: str, state: str,
                  db: Session | None = None, config: dict | None = None) -> str:
    """The provider's hosted sign-in URL for the authorization-code
    flow (openid + email + profile). The user signs in at the
    provider; the provider returns a code to our callback."""
    cfg = config or get_auth_provider_config(db)
    params = {"response_type": "code", "scope": "openid email profile",
              "redirect_uri": redirect_uri, "state": state}
    if provider == "clerk":
        base = f"{cfg['clerk']['issuer'].rstrip('/')}/oauth/authorize"
        params["client_id"] = cfg["clerk"]["clientId"]
    elif provider == "auth0":
        base = f"https://{cfg['auth0']['domain']}/authorize"
        params["client_id"] = cfg["auth0"]["clientId"]
    else:
        raise ValueError("provider must be clerk|auth0")
    return f"{base}?{urlencode(params)}"


def _token_url_for(provider: str, cfg: dict) -> str:
    if provider == "clerk":
        return f"{cfg['clerk']['issuer'].rstrip('/')}/oauth/token"
    return f"https://{cfg['auth0']['domain']}/oauth/token"


def post_token_endpoint(url: str, data: dict) -> dict:
    """POST a form to a provider token endpoint. Kept as its own
    function so tests can substitute fixture responses without
    touching the network."""
    with _httpx_client(15) as client:
        response = client.post(url, data=data)
    response.raise_for_status()
    return response.json()


def exchange_code(provider: str, code: str, redirect_uri: str,
                  db: Session | None = None, config: dict | None = None) -> tuple[dict, str | None]:
    """Exchange an authorization code for the provider's tokens, then
    verify the ID token. Returns (claims, provider_refresh_token).
    The client secret is sent only when one is stored — public
    clients exchange without one."""
    cfg = config or get_auth_provider_config(db)
    if provider == "clerk":
        client_id = cfg["clerk"]["clientId"]
        secret = get_secret(auth_provider_secret_name("clerk", "secret_key"))
    else:
        client_id = cfg["auth0"]["clientId"]
        secret = get_secret(auth_provider_secret_name("auth0", "client_secret"))
    data = {"grant_type": "authorization_code", "code": code,
            "redirect_uri": redirect_uri, "client_id": client_id}
    if secret:
        data["client_secret"] = secret
    try:
        tokens = post_token_endpoint(_token_url_for(provider, cfg), data)
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        raise ValueError(f"Sign-in with {provider} failed at the token exchange: {exc}") from exc
    id_token = tokens.get("id_token")
    if not id_token:
        raise ValueError(f"Sign-in with {provider} returned no ID token")
    claims = verify_provider_token(provider, id_token, db, cfg)
    return claims, tokens.get("refresh_token")


def provider_logout_url(provider: str, return_to: str,
                        db: Session | None = None, config: dict | None = None) -> str | None:
    """Where to send the browser to end the provider session too.
    Auth0 has a hosted logout endpoint. Clerk has no hosted logout
    URL without a live session id, so there is nothing to send the
    browser to — the CIOS session is still revoked, and the Clerk
    session ends in Clerk (see ADR-027)."""
    cfg = config or get_auth_provider_config(db)
    if provider == "auth0":
        params = {"client_id": cfg["auth0"]["clientId"], "returnTo": return_to}
        return f"https://{cfg['auth0']['domain']}/v2/logout?{urlencode(params)}"
    return None


def revoke_provider_session(user_id: str, provider: str,
                            db: Session | None = None, config: dict | None = None) -> bool:
    """Revoke a stored provider refresh token at the provider and
    remove it from the vault. Returns True when a token was revoked
    or there was nothing stored; False when the provider refused.
    The CIOS session revocation (``/auth/revoke``) is separate and
    always happens — a provider refusal never blocks signing out of
    CIOS. Clerk sessions cannot be revoked from an ID token alone
    (no session id), so for Clerk this only drops the stored token."""
    name = auth_provider_token_name(user_id, provider)
    token = get_secret(name)
    if not token:
        return True
    cfg = config or get_auth_provider_config(db)
    ok = True
    if provider == "auth0":
        secret = get_secret(auth_provider_secret_name("auth0", "client_secret"))
        data = {"client_id": cfg["auth0"]["clientId"], "token": token}
        if secret:
            data["client_secret"] = secret
        try:
            with _httpx_client(10) as client:
                response = client.post(f"https://{cfg['auth0']['domain']}/oauth/revoke",
                                       data=data)
            ok = response.status_code in (200, 204)
        except httpx.HTTPError:  # provider unreachable: the local token is still dropped
            ok = False
    delete_secret(name)
    return ok


def store_provider_refresh_token(user_id: str, provider: str, token: str | None) -> None:
    """Store a provider refresh token per user in the vault (only
    when the provider returned one), so sign-out can revoke it."""
    if token:
        set_secret(auth_provider_token_name(user_id, provider), token)

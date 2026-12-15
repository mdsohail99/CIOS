"""Auth router: /auth/register, /auth/login, /auth/refresh, /auth/revoke,
/auth/me, /auth/onboarding, /auth/launch-gate, /auth/provider and the
external-provider sign-in flow (/auth/{provider}/authorize,
/auth/{provider}/callback, /auth/external-login, /auth/external-exchange).

- Registration creates a user + profile (the first user with any
  credential — a password or a provider subject — is the owner. The
  per-install holder row created lazily on install-token use is not
  a registrant: it has no password and no provider subject, so it
  never decides ownership. Later registrations are regular users).
- The sign-in provider (local / Clerk / Auth0) is chosen by the
  person setting up the install, in Settings or by environment
  (ADR-027) — never a single owner pick, never hardcoded. Local is
  the default. When an external provider is chosen, new accounts
  come from that provider: /auth/register is closed and the login
  page offers the provider sign-in instead. Password accounts that
  already exist keep signing in with /auth/login.
- Refresh-token revocation is persistent (``revoked_refresh_tokens``
  table): a restart never forgets a revocation. Refresh rotates: the
  presented refresh token is revoked when a new pair is issued.
- The local-install path (X-CIOS-Install-Token) works alongside
  registration and is unchanged.
- The launch gate (GET /auth/launch-gate) is a read-only report of
  the threat-model §7 checklist. It never blocks local use.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from jose import jwt as jose_jwt
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.auth_providers import (
    AUTH_PROVIDERS,
    authorize_url,
    consume_oauth_state,
    exchange_code,
    get_auth_provider_choice,
    get_auth_provider_config,
    new_oauth_state,
    provider_logout_url,
    provider_status,
    provision_user_from_provider,
    revoke_auth_provider_secret,
    revoke_provider_session,
    set_auth_provider_choice,
    store_provider_refresh_token,
    test_provider,
    verify_provider_token,
)
from ..core.auth_session import (
    is_https_request as _is_https_request,
)
from ..core.auth_session import (
    onboarding_status as _onboarding_status,
)
from ..core.auth_session import (
    set_auth_cookies as _set_auth_cookies,
)
from ..core.auth_session import (
    tokens_for as _tokens_for,
)
from ..core.config import settings
from ..core.database import get_db
from ..core.plugins import require_permission
from ..core.profiles import (
    get_or_create_active_profile,
    sync_account_timezone,
    sync_profile_to_settings,
    validate_remote_preference,
)
from ..core.security import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    claim_single_use_token,
    decode_token,
    get_current_user,
    hash_password,
    is_refresh_token_revoked,
    launch_gate_status,
    require_role,
    revoke_refresh_token,
    verify_password,
)
from ..models.models import Profile, User

router = APIRouter(tags=["Auth"])

# Profile fields required before onboarding is complete. A user who
# has not finished onboarding still signs in fine — /auth/me and
# /auth/onboarding report the missing fields honestly instead of
# pretending the profile is done.
ONBOARDING_REQUIRED = ("name", "locations", "jobTypes")


def _clear_auth_cookies(response: Response, request: Request | None = None) -> None:
    secure = settings.environment != "local" or _is_https_request(request)
    response.delete_cookie(
        key=ACCESS_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    response.delete_cookie(
        key=REFRESH_COOKIE,
        path="/auth",
        httponly=True,
        samesite="lax",
        secure=secure,
    )


class RegisterIn(BaseModel):
    email: EmailStr
    # Relaxed local password rule: at least 8 characters. No complexity
    # mix required so local sign-up is low-friction while keeping email
    # format compatible with future Clerk/Auth0/OAuth matching.
    password: str
    name: str | None = None
    profileName: str | None = None

    @field_validator("password")
    @classmethod
    def _password_rules(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        if len(v) > 256:
            raise ValueError("Password is too long")
        return v

    @field_validator("name", "profileName")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        return (v or "").strip() or None


@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)):
    # Local registration is closed while an external provider is the
    # install's sign-in provider: new accounts come from that
    # provider (see ADR-027). Password accounts that already exist
    # keep signing in with /auth/login.
    provider = get_auth_provider_choice(db)
    if provider != "local":
        raise HTTPException(
            status_code=409,
            detail=f"This install signs in with {provider} — create your account there, "
                   f"then sign in with {provider}")
    email = body.email.lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    # Bootstrap: the first user with any credential is the owner.
    registered = db.query(User).filter(
        (User.password_hash.isnot(None)) | (User.auth_subject.isnot(None))).count()
    role = "owner" if registered == 0 else "user"
    user = User(id=str(uuid.uuid4()), email=email, name=body.name,
                password_hash=hash_password(body.password),
                auth_provider="local", role=role)
    db.add(user)
    db.flush()
    db.add(Profile(id=str(uuid.uuid4()), user_id=user.id,
                   name=body.profileName or "Default", is_active=True))
    write_audit(db, actor=f"user:{user.id}", action="auth.registered",
                entity_type="user", entity_id=user.id, user_id=user.id,
                details={"role": role, "auth_provider": "local"})
    db.commit()
    db.refresh(user)
    status = _onboarding_status(db, user)
    tokens = _tokens_for(user)
    _set_auth_cookies(response, tokens, request=request)
    return {**tokens,
            "user": {"id": user.id, "email": user.email, "name": user.name,
                     "role": user.role, "authProvider": user.auth_provider, "createdAt": user.created_at},
            "onboardingComplete": status["complete"], "missingProfileFields": status["missing"]}


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class RefreshIn(BaseModel):
    refreshToken: str | None = None


def _resolve_refresh_token(request: Request, body: RefreshIn | None) -> str | None:
    if body and body.refreshToken:
        return body.refreshToken
    return request.cookies.get(REFRESH_COOKIE)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == body.email.lower()).first()
    if not user or not user.password_hash or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    status = _onboarding_status(db, user)
    tokens = _tokens_for(user)
    _set_auth_cookies(response, tokens, request=request)
    return {**tokens,
            "onboardingComplete": status["complete"], "missingProfileFields": status["missing"]}


@router.post("/auth/refresh")
def refresh(request: Request, response: Response,
            body: RefreshIn | None = Body(default=None),
            db: Session = Depends(get_db)):
    refresh_token = _resolve_refresh_token(request, body)
    if not refresh_token:
        raise HTTPException(status_code=401, detail="Missing refresh token")
    # Persistent revocation: a revoked token stays revoked across restarts.
    if is_refresh_token_revoked(db, refresh_token):
        raise HTTPException(status_code=401, detail="Refresh token revoked")
    payload = decode_token(refresh_token)
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="Not a refresh token")
    user_id = uuid.UUID(str(payload["sub"]))
    # User.id is String(36): compare as a plain string, never as a
    # uuid.UUID object (SQLite would miss the row).
    user = db.query(User).filter(User.id == str(user_id)).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    # Rotation: atomically claim the presented refresh token via unique INSERT
    # so concurrent replays cannot mint duplicate token pairs.
    if not claim_single_use_token(db, refresh_token, user_id=str(user_id)):
        raise HTTPException(status_code=401, detail="Refresh token revoked")
    db.commit()
    tokens = _tokens_for(user)
    _set_auth_cookies(response, tokens, request=request)
    return {**tokens}


@router.post("/auth/revoke", status_code=204)
def revoke(request: Request, response: Response,
           body: RefreshIn | None = Body(default=None),
           db: Session = Depends(get_db)):
    # Stored by hash in the database (never the raw token). Revoking an
    # undecodable token still records its hash, so it can never be used.
    refresh_token = _resolve_refresh_token(request, body)
    if refresh_token:
        revoke_refresh_token(db, refresh_token)
        db.commit()
    _clear_auth_cookies(response, request=request)


@router.get("/auth/me")
def me(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    status = _onboarding_status(db, user)
    # Role is established exclusively by get_current_user (validated
    # loopback local install token or signed JWT / HttpOnly cookie).
    can_manage = getattr(request.state, "role", "user") == "owner"
    return {"id": user.id, "email": user.email, "name": user.name, "createdAt": user.created_at,
            "role": getattr(user, "role", "user") or "user",
            "authProvider": getattr(user, "auth_provider", "local") or "local",
            "canManageInstall": can_manage,
            "onboardingComplete": status["complete"], "missingProfileFields": status["missing"]}


class MeUpdateIn(BaseModel):
    # The only name CIOS ever shows comes from this Profile field, set by
    # the signed-in user. Empty means no name is shown anywhere.
    name: str | None = None


@router.patch("/auth/me")
def update_me(body: MeUpdateIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    # Explicitly provided name wins, including an empty one: clearing the
    # field must clear the name (QA round 3: sending null used to be a
    # silent no-op, so the old name stayed while the UI claimed success).
    if "name" in body.model_fields_set:
        user.name = (body.name or "").strip() or None
        db.commit()
        db.refresh(user)
    status = _onboarding_status(db, user)
    return {"id": user.id, "email": user.email, "name": user.name, "createdAt": user.created_at,
            "role": getattr(user, "role", "user") or "user",
            "onboardingComplete": status["complete"], "missingProfileFields": status["missing"]}


class OnboardingIn(BaseModel):
    name: str | None = None
    profileName: str | None = None
    locations: list[str] | None = None
    jobTypes: list[str] | None = None
    roles: list[str] | None = None
    remotePreference: str | None = None
    # IANA timezone for the cap day (e.g. "Australia/Sydney"); null
    # clears it back to UTC. Validated server-side.
    timezone: str | None = None


@router.get("/auth/onboarding")
def get_onboarding(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _onboarding_status(db, user)


@router.post("/auth/onboarding")
def complete_onboarding(body: OnboardingIn, db: Session = Depends(get_db),
                        user: User = Depends(get_current_user)):
    from ..core.apply import resolve_timezone

    profile = get_or_create_active_profile(db, user.id)
    if "name" in body.model_fields_set and body.name is not None:
        user.name = body.name.strip() or None
    if "profileName" in body.model_fields_set and body.profileName is not None:
        cleaned_pname = body.profileName.strip()
        if cleaned_pname:
            profile.name = cleaned_pname
    if body.locations is not None:
        profile.location = [str(x).strip() for x in body.locations if str(x).strip()]
    if body.jobTypes is not None:
        profile.job_types = [str(x).strip() for x in body.jobTypes if str(x).strip()]
    if body.roles is not None:
        profile.roles = [str(x).strip() for x in body.roles if str(x).strip()]
    if "remotePreference" in body.model_fields_set:
        profile.remote_preference = validate_remote_preference(body.remotePreference)
    if "timezone" in body.model_fields_set:
        try:
            resolve_timezone(body.timezone)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        tz_clean = (body.timezone or "").strip() or None
        sync_account_timezone(db, user.id, tz_clean)
    sync_profile_to_settings(db, profile)
    status = _onboarding_status(db, user)
    write_audit(db, actor=f"user:{user.id}",
                action="auth.onboarding_completed" if status["complete"] else "auth.onboarding_updated",
                entity_type="user", entity_id=user.id, user_id=user.id,
                details={"complete": status["complete"], "missing": status["missing"]})
    db.commit()
    return status


@router.get("/auth/launch-gate")
def launch_gate(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Launch-gate report (threat-model §7): every checklist item with
    pass / fail / manual status. Read-only — it never blocks local use
    (localUseBlocked is always False). Any signed-in user may read it;
    acting on it is an owner decision."""
    return launch_gate_status(db)


# --- Sign-in provider (ADR-027) ---------------------------------------
# The provider is chosen by the person setting up the install, in
# Settings or by environment. Local is the default. These endpoints
# are public where the login page needs them (GET /auth/provider,
# the authorize/callback round-trip, external login/exchange) and
# owner-only where they change install setup.

def _provider_out(db: Session) -> dict:
    """Public provider state for the login page and Settings: the
    effective provider, its honest status, the non-secret fields it
    needs, and where to send the browser when it is external.
    Secrets are never included — only whether one is stored."""
    cfg = get_auth_provider_config(db)
    status = provider_status(db, cfg)
    out = {**cfg, **status,
           "authorizeUrl": f"/auth/{cfg['provider']}/authorize" if cfg["provider"] != "local" else None}
    return out


@router.get("/auth/provider")
def get_auth_provider(db: Session = Depends(get_db)):
    """Effective sign-in provider for this install (public — the
    login page needs it before anyone signs in)."""
    return _provider_out(db)


class AuthProviderSetIn(BaseModel):
    provider: str
    clerkIssuer: str | None = None
    clerkJwksUrl: str | None = None
    clerkClientId: str | None = None
    clerkSecretKey: str | None = None
    auth0Domain: str | None = None
    auth0Audience: str | None = None
    auth0ClientId: str | None = None
    auth0ClientSecret: str | None = None
    redirectUri: str | None = None


@router.post("/auth/provider")
def set_auth_provider(body: AuthProviderSetIn, db: Session = Depends(get_db),
                      user: User = Depends(require_role("owner"))):
    """Choose the install's sign-in provider (owner only). Only the
    fields actually sent change: an absent field is left alone, an
    empty string clears a stored non-secret field, and an empty
    secret leaves the stored secret alone. A provider may be saved
    half-configured — its status then honestly says so until the
    missing fields are filled in."""
    provider = (body.provider or "").strip().lower()
    if provider not in AUTH_PROVIDERS:
        raise HTTPException(status_code=422, detail="provider must be local|clerk|auth0")
    sent = body.model_fields_set
    if "clerkIssuer" in sent and body.clerkIssuer and not body.clerkIssuer.startswith("https://"):
        raise HTTPException(status_code=422, detail="The Clerk issuer must be an https URL")
    if "auth0Domain" in sent and body.auth0Domain and ("://" in body.auth0Domain or "/" in body.auth0Domain):
        raise HTTPException(status_code=422, detail="The Auth0 domain must be a bare domain")
    # Only the fields actually sent change; an empty string clears a
    # stored non-secret field.
    fields: dict = {}
    clerk_fields = {}
    if "clerkIssuer" in sent:
        clerk_fields["issuer"] = body.clerkIssuer or ""
    if "clerkJwksUrl" in sent:
        clerk_fields["jwksUrl"] = body.clerkJwksUrl or ""
    if "clerkClientId" in sent:
        clerk_fields["clientId"] = body.clerkClientId or ""
    if clerk_fields:
        fields["clerk"] = clerk_fields
    auth0_fields = {}
    if "auth0Domain" in sent:
        auth0_fields["domain"] = body.auth0Domain or ""
    if "auth0Audience" in sent:
        auth0_fields["audience"] = body.auth0Audience or ""
    if "auth0ClientId" in sent:
        auth0_fields["clientId"] = body.auth0ClientId or ""
    if auth0_fields:
        fields["auth0"] = auth0_fields
    if "redirectUri" in sent:
        fields["common"] = {"redirectUri": body.redirectUri or ""}
    secrets: dict = {}
    if "clerkSecretKey" in sent and body.clerkSecretKey:
        secrets.setdefault("clerk", {})["secret_key"] = body.clerkSecretKey
    if "auth0ClientSecret" in sent and body.auth0ClientSecret:
        secrets.setdefault("auth0", {})["client_secret"] = body.auth0ClientSecret
    cfg = set_auth_provider_choice(db, provider, fields, secrets)
    write_audit(db, actor=f"user:{user.id}", action="auth.provider_changed",
                entity_type="auth", entity_id="provider", user_id=user.id,
                details={"provider": provider})
    db.commit()
    return {**cfg, **provider_status(db, cfg),
            "authorizeUrl": f"/auth/{cfg['provider']}/authorize" if cfg["provider"] != "local" else None}


@router.delete("/auth/provider/{provider}/secret")
def revoke_auth_provider_secret_endpoint(provider: str, db: Session = Depends(get_db),
                                         user: User = Depends(require_permission("settings", "providers.write", "owner"))):
    """Remove the stored secret for an external sign-in provider
    (owner only). Saving with an empty secret field leaves the stored
    secret alone by design, so this is the only way to remove one
    through the API. Idempotent: removing when nothing is stored
    still succeeds. This only removes what CIOS stored — it does not
    revoke anything at the provider (sign-out revocation already
    exists). Returns the provider state, so Settings shows "No secret
    stored" straight after removal."""
    provider = (provider or "").strip().lower()
    if provider == "local":
        raise HTTPException(status_code=422, detail="Local sign-in has no stored secret to remove")
    if provider not in ("clerk", "auth0"):
        raise HTTPException(status_code=404, detail="Unknown sign-in provider")
    revoke_auth_provider_secret(provider)
    write_audit(db, actor=f"user:{user.id}", action="auth.provider_secret_revoked",
                entity_type="auth", entity_id=provider, user_id=user.id,
                details={"provider": provider})
    db.commit()
    return _provider_out(db)


@router.post("/auth/provider/test")
def test_auth_provider(db: Session = Depends(get_db),
                       user: User = Depends(require_role("owner"))):
    """Actually reach the effective provider's key endpoint (owner
    only). Status alone only checks that fields are present; this
    proves the provider answers."""
    return test_provider(db)


def _callback_redirect_uri(request: Request, provider: str, db: Session) -> str:
    cfg = get_auth_provider_config(db)
    if cfg["redirectUri"]:
        return cfg["redirectUri"]
    return f"{str(request.base_url).rstrip('/')}/auth/{provider}/callback"


@router.get("/auth/{provider}/authorize")
def provider_authorize(provider: str, request: Request, db: Session = Depends(get_db)):
    """Start the external sign-in: redirect the browser to the
    provider's hosted sign-in page (authorization-code flow)."""
    if provider not in ("clerk", "auth0"):
        raise HTTPException(status_code=404, detail="Unknown sign-in provider")
    cfg = get_auth_provider_config(db)
    status = provider_status(db, cfg)
    if cfg["provider"] != provider:
        raise HTTPException(status_code=409,
                            detail=f"This install signs in with {cfg['provider']}, not {provider}")
    if status["status"] != "configured":
        raise HTTPException(status_code=409, detail=f"{provider} is not configured: {status['detail']}")
    state = new_oauth_state(provider)
    return RedirectResponse(authorize_url(
        provider, _callback_redirect_uri(request, provider, db), state, db, cfg),
        status_code=302)


@router.get("/auth/{provider}/callback")
def provider_callback(provider: str, request: Request, db: Session = Depends(get_db),
                      code: str | None = None, state: str | None = None,
                      error: str | None = None):
    """Return from the provider's hosted sign-in: exchange the code,
    verify the ID token, provision the user, and redirect to the
    login page with a short-lived, single-use exchange token the
    frontend swaps for CIOS tokens. Failures redirect to the login
    page with ?error= — never a raw provider error in the URL."""
    if error or not code or not state or consume_oauth_state(state) != provider:
        return RedirectResponse("/login?error=provider_signin_failed", status_code=302)
    try:
        claims, provider_refresh = exchange_code(
            provider, code, _callback_redirect_uri(request, provider, db), db)
        user, _created = provision_user_from_provider(db, provider, claims)
        store_provider_refresh_token(str(user.id), provider, provider_refresh)
    except (ValueError, HTTPException):
        return RedirectResponse("/login?error=provider_signin_failed", status_code=302)
    now = datetime.now(UTC)
    exchange = jose_jwt.encode(
        {"sub": user.id, "type": "exchange", "jti": str(uuid.uuid4()), "iat": now,
         "exp": now + timedelta(seconds=120)},
        settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return RedirectResponse(f"/login?exchange={exchange}", status_code=302)


class ExternalLoginIn(BaseModel):
    provider: str
    token: str


@router.post("/auth/external-login")
def external_login(body: ExternalLoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    """Sign in with a provider-issued ID token (e.g. from the
    provider's SDK in the desktop shell): the token is verified
    against the provider's JWKS before any user is provisioned."""
    provider = (body.provider or "").strip().lower()
    if provider not in ("clerk", "auth0"):
        raise HTTPException(status_code=422, detail="provider must be clerk|auth0")
    if provider != get_auth_provider_choice(db):
        raise HTTPException(
            status_code=409,
            detail=f"This install signs in with {get_auth_provider_choice(db)}, not {provider}")
    try:
        claims = verify_provider_token(provider, body.token, db)
        user, _created = provision_user_from_provider(db, provider, claims)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    status = _onboarding_status(db, user)
    tokens = _tokens_for(user)
    _set_auth_cookies(response, tokens, request=request)
    return {**tokens,
            "user": {"id": user.id, "email": user.email, "name": user.name, "createdAt": user.created_at},
            "onboardingComplete": status["complete"], "missingProfileFields": status["missing"]}


class ExternalExchangeIn(BaseModel):
    exchangeToken: str


@router.post("/auth/external-exchange")
def external_exchange(body: ExternalExchangeIn, request: Request, response: Response, db: Session = Depends(get_db)):
    """Swap the short-lived exchange token from the provider callback
    for CIOS tokens. Single-use: the exchange token is revoked as it
    is spent, so a replayed or stolen redirect cannot sign in twice."""
    if is_refresh_token_revoked(db, body.exchangeToken):
        raise HTTPException(status_code=401, detail="Exchange token already used")
    payload = decode_token(body.exchangeToken)
    if payload.get("type") != "exchange":
        raise HTTPException(status_code=401, detail="Not an exchange token")
    user = db.query(User).filter(User.id == str(payload.get("sub"))).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    if not claim_single_use_token(db, body.exchangeToken, user_id=str(user.id)):
        raise HTTPException(status_code=401, detail="Exchange token already used")
    db.commit()
    status = _onboarding_status(db, user)
    tokens = _tokens_for(user)
    _set_auth_cookies(response, tokens, request=request)
    return {**tokens,
            "user": {"id": user.id, "email": user.email, "name": user.name, "createdAt": user.created_at},
            "onboardingComplete": status["complete"], "missingProfileFields": status["missing"]}


class ProviderLogoutIn(BaseModel):
    refreshToken: str | None = None


@router.post("/auth/provider/logout")
def provider_logout(request: Request, response: Response,
                    body: ProviderLogoutIn | None = Body(default=None),
                    db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    """Sign out of CIOS and of the external provider: the CIOS
    refresh token is revoked exactly as /auth/revoke does, a stored
    provider refresh token is revoked at the provider, and the
    response carries the provider's hosted logout URL when it has
    one (Auth0) so the browser can end that session too. A provider
    refusal never blocks signing out of CIOS."""
    refresh_token = (
        (body.refreshToken if body and body.refreshToken else None)
        or request.cookies.get(REFRESH_COOKIE)
    )
    if refresh_token:
        revoke_refresh_token(db, refresh_token, user_id=str(user.id))
        db.commit()
    _clear_auth_cookies(response, request=request)
    provider = get_auth_provider_choice(db)
    provider_revoked = True
    logout_url = None
    if provider != "local":
        provider_revoked = revoke_provider_session(str(user.id), provider, db)
        logout_url = provider_logout_url(
            provider, f"{str(request.base_url).rstrip('/')}/login", db)
    return {"provider": provider, "providerSessionRevoked": provider_revoked,
            "providerLogoutUrl": logout_url}

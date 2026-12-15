"""Typed settings (spec §6/§23). Secrets come from env/vault only — never code."""
from __future__ import annotations

import re
import sys

from pydantic import AliasChoices, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Published dev placeholders that must never be accepted as real
# secrets. They used to ship as code defaults; the defaults are gone
# (fail closed) and the values are rejected explicitly here, so an
# install that copies them from old docs still refuses to start
# instead of running with publicly known credentials.
_REJECTED_SECRETS = frozenset({"dev-install-token-change-me", "dev-jwt-secret-change-me"})

# Minimum length for a configured secret. Short values are typos or
# placeholders, not generated secrets.
_MIN_SECRET_LENGTH = 16

_OUTLOOK_TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def secret_is_acceptable(value: str) -> bool:
    """A configured secret is acceptable when it is present, long
    enough, and not one of the published dev placeholders."""
    return bool(value) and len(value) >= _MIN_SECRET_LENGTH and value not in _REJECTED_SECRETS


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CIOS_", env_file=".env", extra="ignore")

    app_name: str = "cios-api"
    environment: str = "local"  # local | staging | production
    database_url: str = "sqlite:///./cios.db"
    host: str = "127.0.0.1"
    port: int = 8000
    # Per-install token for the local-first API (127.0.0.1 only).
    # REQUIRED — there is no default. Generate one at install/setup
    # time and set it via env/vault; the app refuses to start without it.
    install_token: str
    # JWT signing secret. REQUIRED — there is no default. Generate one
    # at install/setup time and set it via env/vault; the app refuses
    # to start without it.
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expires_seconds: int = 900
    refresh_expires_seconds: int = 60 * 60 * 24 * 30
    # Sign-in provider, chosen by the person setting up the install
    # (local / clerk / auth0) — see ADR-027. Local is the default for a
    # local-first install. This env value is the install default; a
    # choice made in Settings (first-run setup) is stored per install
    # in the database and wins over it (see core/auth_providers.py).
    # Auth itself is core (ADR-006); only the provider is pluggable
    # and user-chosen — never a single owner pick, never hardcoded.
    auth_provider: str = "local"
    # Clerk: the issuer is the Clerk instance's front-end API URL,
    # e.g. https://<instance>.clerk.accounts.dev. The JWKS URL
    # defaults to {issuer}/.well-known/jwks.json. The client id is the
    # publishable key's application id used for the hosted sign-in
    # redirect; the secret key lives in the vault, never here.
    clerk_issuer: str = ""
    clerk_jwks_url: str = ""
    clerk_client_id: str = ""
    # Auth0: tenant domain, e.g. <tenant>.auth0.com. The JWKS URL is
    # https://{domain}/.well-known/jwks.json. The audience is the API
    # identifier when one is configured (optional). The client secret
    # lives in the vault, never here.
    auth0_domain: str = ""
    auth0_audience: str = ""
    auth0_client_id: str = ""
    # Where the provider returns after sign-in (the callback URL
    # registered with the provider). Empty = the API's own
    # /auth/{provider}/callback on the request host.
    auth_provider_redirect_uri: str = ""
    cors_origins: list[str] = [
        "http://localhost:5173",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ]
    rate_limit_per_minute: int = 60
    rate_limit_enabled: bool = True
    auto_cap_per_day_default: int = 10
    email_sync_interval_minutes: int = 15
    otel_enabled: bool = False
    # Sentry error reporting (W1-I): OFF unless a DSN is set — no DSN
    # means a clean no-op, never an error. The CIOS_ name is
    # canonical; the standard SENTRY_DSN is honoured as a fallback so
    # a standard DSN works unchanged. This mirrors what
    # observability.init_sentry reads from the environment, so the
    # setting is visible (and validated) in config instead of living
    # env-only. (init_sentry still reads the environment at call
    # time; these fields are the install-time view of the same value.)
    sentry_dsn: str = Field(default="",
                            validation_alias=AliasChoices("CIOS_SENTRY_DSN", "SENTRY_DSN"))
    # OpenTelemetry OTLP export endpoint (W1-I): tracing runs without
    # export unless an endpoint is set. CIOS_ canonical; the standard
    # OTEL_EXPORTER_OTLP_ENDPOINT is the fallback. The value may be a
    # collector base URL or a full signal URL (see observability.py).
    otel_exporter_otlp_endpoint: str = Field(
        default="", validation_alias=AliasChoices(
            "CIOS_OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"))
    vault_backend: str = Field(
        default_factory=lambda: "dpapi" if sys.platform == "win32" else "keychain"
    )  # dpapi | keychain | env | kms (cloud placeholder)
    log_level: str = "INFO"
    # Job search / Gmail: no real credentials here; keys live in the vault.
    adzuna_app_id: str = ""
    adzuna_api_key: str = ""  # placeholder only — real key must come from the vault
    gmail_client_id: str = ""
    # Outlook OAuth (non-secret app config; client secret lives in env/vault only).
    outlook_client_id: str = ""
    outlook_tenant: str = "common"

    @field_validator("install_token", "jwt_secret")
    @classmethod
    def _secret(cls, v: str) -> str:
        if not v or len(v) < _MIN_SECRET_LENGTH:
            raise ValueError(
                "must be at least 16 characters — generate a secret at install/setup time "
                "and set it via env/vault; there is no default")
        if v in _REJECTED_SECRETS:
            raise ValueError(
                "must not be the published dev placeholder — generate a secret at "
                "install/setup time and set it via env/vault")
        return v

    @field_validator("auto_cap_per_day_default")
    @classmethod
    def _cap(cls, v: int) -> int:
        if not 1 <= v <= 50:
            raise ValueError("auto_cap_per_day_default must be 1..50")
        return v

    @field_validator("environment")
    @classmethod
    def _env(cls, v: str) -> str:
        if v not in {"local", "staging", "production"}:
            raise ValueError("environment must be local|staging|production")
        return v

    @field_validator("auth_provider")
    @classmethod
    def _auth_provider(cls, v: str) -> str:
        if v not in {"local", "clerk", "auth0"}:
            raise ValueError("auth_provider must be local|clerk|auth0")
        return v

    @field_validator("outlook_tenant")
    @classmethod
    def _outlook_tenant(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("outlook_tenant must be non-empty")
        if ".." in v or not _OUTLOOK_TENANT_RE.fullmatch(v):
            raise ValueError(
                "outlook_tenant must contain only alphanumeric, '.', '_', or '-' characters"
            )
        return v

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


try:
    # Required secrets are supplied by the environment (or .env), not
    # by call arguments: mypy cannot see that, hence the ignore.
    settings = Settings()  # type: ignore[call-arg]
except ValidationError as exc:
    # Fail closed with a message that says what to do, not a pydantic
    # dump: secrets are generated at install/setup time, never shipped.
    missing = sorted({str(err["loc"][0]) for err in exc.errors() if err["type"] == "missing"})
    detail = f"missing required setting(s): {', '.join(missing)}" if missing else str(exc)
    raise RuntimeError(
        "CIOS will not start without generated secrets. "
        "Generate CIOS_INSTALL_TOKEN and CIOS_JWT_SECRET at install/setup time "
        "(e.g. `python -c \"import secrets; print(secrets.token_urlsafe(32))\"` for each) "
        "and set them in the environment or vault before starting the API. "
        "There are no default secrets. "
        f"({detail})"
    ) from exc

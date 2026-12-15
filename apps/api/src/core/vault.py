"""Secret vault (docs/security/threat-model.md §4).

Local: OS keychain via ``keyring`` when available, with durable Windows DPAPI
+ Fernet encrypted file fallback (``core/encryption.py``) so secrets persist
across restarts instead of falling back to ephemeral ``os.environ``.
The explicit ``dpapi`` backend writes directly to the encrypted local vault;
the ``env`` backend stays available for isolated tests and local env overrides.
Cloud: KMS-backed secret manager — placeholder only; no cloud KMS is
wired up in v1, and ``get_secret`` raises for the kms backend until it is.
Secrets are NEVER stored in the DB, code, or logs.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from .config import settings
from .encryption import encrypted_vault_delete, encrypted_vault_get, encrypted_vault_set

logger = logging.getLogger(__name__)


class VaultError(RuntimeError):
    pass


def _env_get(name: str) -> str | None:
    return os.environ.get(f"CIOS_SECRET_{name.upper()}") or os.environ.get(name.upper())


def _env_delete(name: str) -> None:
    os.environ.pop(f"CIOS_SECRET_{name.upper()}", None)
    os.environ.pop(name.upper(), None)


def _load_keyring() -> tuple[Any | None, tuple[type[BaseException], ...]]:
    """Import ``keyring`` lazily and return ``(module, caught_error_types)``."""
    try:
        import keyring  # type: ignore[import-untyped]
    except ImportError:
        return None, (OSError, RuntimeError)
    errors: list[type[BaseException]] = [OSError, RuntimeError]
    try:
        from keyring.errors import KeyringError  # type: ignore[import-untyped]

        errors.append(KeyringError)
    except ImportError:
        pass
    return keyring, tuple(errors)


def get_secret(name: str) -> str | None:
    """Return a secret by name, or None if not present. Never log the value."""
    backend = settings.vault_backend
    if backend == "kms":
        raise VaultError("KMS vault backend is a placeholder in v1 — not configured")
    if backend == "keychain":
        keyring, keyring_errors = _load_keyring()
        if keyring is not None:
            try:
                value = keyring.get_password("cios", name)
                if value:
                    return str(value)
            except keyring_errors as exc:
                logger.debug("OS keychain read unavailable (%s); falling back to encrypted vault", type(exc).__name__)
        encrypted = encrypted_vault_get(name)
        if encrypted is not None:
            return encrypted
    elif backend == "dpapi":
        encrypted = encrypted_vault_get(name)
        if encrypted is not None:
            return encrypted
    # env fallback (local dev / tests / operator overrides); env names are CIOS_SECRET_<NAME>
    return _env_get(name)


def set_secret(name: str, value: str) -> None:
    """Persist a secret under ``name``. Never logs the value."""
    backend = settings.vault_backend
    if backend == "kms":
        raise VaultError("KMS vault backend is a placeholder in v1 — not configured")
    if backend == "dpapi":
        encrypted_vault_set(name, value)
        return
    if backend == "keychain":
        keyring, keyring_errors = _load_keyring()
        if keyring is not None:
            try:
                keyring.set_password("cios", name, value)
                return
            except keyring_errors as exc:
                logger.debug("OS keychain write unavailable (%s); persisting in encrypted vault", type(exc).__name__)
        encrypted_vault_set(name, value)
        return
    os.environ[f"CIOS_SECRET_{name.upper()}"] = value


def delete_secret(name: str) -> None:
    """Remove a secret. Idempotent: missing secrets are not an error.
    Never logs the value (the name is not secret)."""
    backend = settings.vault_backend
    if backend == "kms":
        raise VaultError("KMS vault backend is a placeholder in v1 — not configured")
    if backend == "keychain":
        keyring, keyring_errors = _load_keyring()
        if keyring is not None:
            try:
                keyring.delete_password("cios", name)
            except keyring_errors as exc:
                logger.debug("OS keychain delete skipped (%s)", type(exc).__name__)
        encrypted_vault_delete(name)
    elif backend == "dpapi":
        encrypted_vault_delete(name)
    _env_delete(name)


def llm_secret_name(user_id: str, provider_id: str) -> str:
    """Vault name for one user's API key for one LLM provider.

    Keys are scoped per user: the name carries the user id, so two
    users' keys for one provider never collide and one user
    cannot read another's key. Callers must use this helper — never
    build the ``llm_<provider>`` name by hand."""
    return f"llm_{user_id}_{provider_id}"


# Legacy (pre-per-user) Gmail token name. Kept only so a stale install can
# be recognised as legacy (never as a connection): no new token is ever
# stored under it, and no code path may treat its presence as a connected
# Gmail account — Gmail consent is per-user only (gmail_secret_name).
# Every OAuth connect stores the refresh token under
# gmail_secret_name(user_id).
LEGACY_GMAIL_SECRET_NAME = "gmail_oauth_refresh_token"


def gmail_secret_name(user_id: str) -> str:
    """Vault name for one user's Gmail OAuth refresh token.

    Per-user, like llm_secret_name: the name carries the user id, so
    two users' Gmail tokens never collide, status/sync/disconnect for
    one user can never see or revoke another user's Gmail, and the
    background scheduler syncs each user with only their own token.
    Callers must use this helper — never build the name by hand."""
    return f"gmail_oauth_refresh_token_{user_id}"


def has_secret(name: str) -> bool:
    try:
        return bool(get_secret(name))
    except VaultError:
        return False


def mcp_secret_name(user_id: str, server_id: str) -> str:
    """Vault name for one user's credential for one MCP server they added
    themselves. Per-user, like llm_secret_name: the name carries the user
    id, so one user's MCP credential can never authenticate another
    user's server. Callers must use this helper — never build the name
    by hand."""
    return f"mcp_{user_id}_{server_id}"


def learning_secret_name(user_id: str, provider_id: str) -> str:
    """Vault name for one user's credentials for one learning provider
    (e.g. Udemy client id/secret, stored as JSON). Per-user, like
    llm_secret_name. Callers must use this helper — never build the
    name by hand."""
    return f"learning_{user_id}_{provider_id}"


def calendar_secret_name(user_id: str) -> str:
    """Vault name for one user's Google Calendar OAuth refresh token.

    Per-user, like gmail_secret_name: the name carries the user id, so
    one user's calendar token can never create events on another
    user's calendar. The token is stored by the calendar OAuth
    callback (routers/calendar.py) after that user grants the
    calendar.events scope for their own Google account. Callers must
    use this helper — never build the name by hand."""
    return f"calendar_{user_id}_google"


def auth_provider_secret_name(provider: str, field: str) -> str:
    """Vault name for an install-level auth-provider secret.

    Install-level (not per-user): the provider is chosen once per
    install at setup, and its secret belongs to the install, not to
    any one user. ``field`` is ``secret_key`` (Clerk) or
    ``client_secret`` (Auth0). Callers must use this helper — never
    build the name by hand. The value is never returned by any API:
    status endpoints report only whether a secret is stored."""
    return f"auth_{provider}_{field}"


def auth_provider_token_name(user_id: str, provider: str) -> str:
    """Vault name for one user's refresh token at an external auth
    provider (stored at sign-in when the provider returns one, so
    sign-out can revoke it there too). Per-user, like
    gmail_secret_name: the name carries the user id, so one user's
    provider token can never revoke another user's session. Callers
    must use this helper — never build the name by hand."""
    return f"auth_{provider}_refresh_token_{user_id}"


def channel_secret_name(user_id: str, channel: str) -> str:
    """Vault name for one user's credential for one messaging channel.

    Per-user, like llm_secret_name / mcp_secret_name: the name carries
    the user id, so one user's channel token or session secret can never
    authenticate or read another user's channel. Callers must use this
    helper — never build the name by hand."""
    return f"channels_{user_id}_{channel}"


def _validate_secret_segment(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    if ".." in value or "/" in value or "\\" in value or "\x00" in value:
        raise ValueError(f"{label} contains invalid characters")
    if any(ch.isspace() for ch in value):
        raise ValueError(f"{label} must not contain whitespace")
    return value


def email_secondary_secret_name(user_id: str, account_id: str) -> str:
    """Vault name for one user's secondary email account credential (IMAP app
    password or Outlook OAuth token JSON).

    Per-user, like llm_secret_name / mcp_secret_name: the ``_{user_id}_``
    segment ensures two users never collide and ``_matches_user_secret`` in
    ``routers/data.py`` matches it cleanly for full erasure on account delete.
    Callers must use this helper — never build the name by hand."""
    uid = _validate_secret_segment(user_id, "user_id")
    aid = _validate_secret_segment(account_id, "account_id")
    return f"email_secondary_{uid}_{aid}"

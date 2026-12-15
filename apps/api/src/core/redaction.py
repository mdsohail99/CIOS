"""PII and secret redaction (docs/observability/audit-log.md).

Never log full resumes, full email bodies, passwords, API keys, or
OAuth/per-install/session tokens. Supports both pattern-based scrubbing
and a thread-safe ref-counted runtime registry for active transient
secrets (``scrubbing_secret``) so keys that do not match a fixed prefix
are still stripped from logs, audit details, and error messages.
"""
from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

REDACTED_FIELDS = {
    "password", "app_password", "imap_password", "api_key", "apikey",
    "access_token", "refresh_token", "id_token", "install_token",
    "oauth_token", "outlook_token", "client_secret", "auth_code",
    "token", "secret", "authorization",
    "resume", "cover_letter", "email_body", "body", "transcript",
    "gmail_id",  # ids are ok in DB, not in logs with content
}
_PLACEHOLDER = "[REDACTED:{field}]"
_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[^\s]+"), r"\1[REDACTED:token]"),
    (re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[^\s&,]+"), r"\1[REDACTED:api_key]"),
    # OpenRouter / Anthropic / OpenAI / Stripe-style secret keys (more specific prefixes first)
    (re.compile(r"sk-or-v1-[A-Za-z0-9_-]{8,}"), "[REDACTED:api_key]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"), "[REDACTED:api_key]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{12,}"), "[REDACTED:api_key]"),
    # Google API / Vertex keys
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "[REDACTED:api_key]"),
    (re.compile(r"(?<![A-Za-z0-9_-])AQ\.[A-Za-z0-9_-]{20,}"), "[REDACTED:api_key]"),
    # GitHub personal / OAuth / server / refresh tokens
    (re.compile(r"gh[pousr]_[0-9A-Za-z]{20,}"), "[REDACTED:token]"),
    # Slack bot / user / app / legacy tokens
    (re.compile(r"xox[baprs]-[0-9A-Za-z-]+"), "[REDACTED:token]"),
    # Telegram bot tokens (URL path /bot<id>:<secret> and bare bot<id>:<secret>)
    (re.compile(r"(\bbot)\d+:[A-Za-z0-9_-]+"), r"\1[REDACTED:token]"),
    # Query-string token / key / mobile-pair secrets (?token=..., &pair=..., etc.)
    (re.compile(r"(?i)([?&](?:token|key|code|auth_code|pair)=)[^&\s#]+"), r"\1[REDACTED:token]"),
    # IMAP LOGIN <user> <password> command lines
    (re.compile(r'(?m)(\bLOGIN\s+(?:"[^"]+"|[^\s]+)\s+)[^\r\n]+'), r"\1[REDACTED:password]"),
    # OAuth / Outlook Graph JSON or dict token fragments
    (
        re.compile(
            r'(?i)(["\'](?:access_token|refresh_token|id_token|client_secret|outlook_token'
            r'|oauth_token|app_password|imap_password|password)["\']\s*:\s*)(["\'])[^"\']+\2'
        ),
        r"\1\2[REDACTED:token]\2",
    ),
    # URL-encoded query or form body secrets (client_secret=..., refresh_token=..., etc.)
    (
        re.compile(
            r"(?i)\b((?:client_secret|refresh_token|access_token|id_token|outlook_token"
            r"|oauth_token|password|app_password|imap_password)=)[^&\s#]+"
        ),
        r"\1[REDACTED:secret]",
    ),
]

_ACTIVE_SECRETS_LOCK = threading.Lock()
_ACTIVE_SECRETS: dict[str, int] = {}


def register_secret_for_redaction(secret: str | None) -> None:
    """Register an active transient secret value for runtime scrubbing (ref-counted)."""
    if not isinstance(secret, str) or not secret:
        return
    with _ACTIVE_SECRETS_LOCK:
        _ACTIVE_SECRETS[secret] = _ACTIVE_SECRETS.get(secret, 0) + 1


def unregister_secret_for_redaction(secret: str | None) -> None:
    """Decrement the ref-count for an active transient secret and remove it at zero."""
    if not isinstance(secret, str) or not secret:
        return
    with _ACTIVE_SECRETS_LOCK:
        count = _ACTIVE_SECRETS.get(secret, 0)
        if count <= 1:
            _ACTIVE_SECRETS.pop(secret, None)
        else:
            _ACTIVE_SECRETS[secret] = count - 1


@contextmanager
def scrubbing_secret(secret: str | None) -> Iterator[None]:
    """Context manager ensuring ``secret`` is scrubbed from any redacted text/dict
    for the duration of the block (even on exceptions)."""
    register_secret_for_redaction(secret)
    try:
        yield
    finally:
        unregister_secret_for_redaction(secret)


def redact_text(text: str) -> str:
    out = text or ""
    if not out:
        return out
    with _ACTIVE_SECRETS_LOCK:
        active = sorted(_ACTIVE_SECRETS.keys(), key=len, reverse=True)
    for secret in active:
        if secret in out:
            out = out.replace(secret, "[REDACTED:secret]")
    for pat, repl in _PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_value(field: str, value: Any) -> Any:
    if field.lower() in REDACTED_FIELDS:
        return _PLACEHOLDER.format(field=field.lower())
    if isinstance(value, str):
        return redact_text(value)
    return value


def _redact_nested(value: Any) -> Any:
    if isinstance(value, dict):
        return redact_dict(value)
    if isinstance(value, list):
        return [_redact_nested(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_nested(item) for item in value)
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_dict(data: dict) -> dict:
    if not isinstance(data, dict):
        return data
    out: dict = {}
    for k, v in data.items():
        if isinstance(k, str) and k.lower() in REDACTED_FIELDS:
            out[k] = _PLACEHOLDER.format(field=k.lower())
        else:
            out[k] = _redact_nested(v)
    return out

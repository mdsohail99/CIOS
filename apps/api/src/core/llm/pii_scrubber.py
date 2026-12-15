"""Reversible PII scrubber & secret redactor for outbound cloud LLM inference.

Masks emails, phones, SSNs, street addresses, and caller-supplied extra PII
values with numbered reversible placeholders (``<REDACTED_EMAIL_1>``, etc.).
API keys and Bearer tokens are scrubbed via :func:`core.redaction.redact_text`
into ``<REDACTED_KEY>`` and are NEVER placed in ``restore_map`` so leaked keys
can never be restored.
"""
from __future__ import annotations

import copy
import re
from typing import Any

from ..redaction import redact_text

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_INTL_RE = re.compile(
    r"(?<!\w)\+\d{1,3}[\s.-]?(?:\(?\d{1,4}\)?[\s.-]?){2,4}\d{2,4}\b"
)
_PHONE_NA_RE = re.compile(
    r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+(?:[A-Z0-9][A-Za-z0-9'.-]+\s+){1,4}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|"
    r"Court|Ct|Way|Place|Pl|Terrace|Tce)\.?"
    r"(?:\s*,?\s*(?:Apt|Suite|Ste|Unit|#)\s*[A-Za-z0-9-]+)?\b",
    re.IGNORECASE,
)

# Extra fallback secret patterns in addition to core.redaction.redact_text
_EXTRA_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9_-])sk-or-v1-[A-Za-z0-9._-]+"),
    re.compile(r"(?<![A-Za-z0-9_-])sk-ant-[A-Za-z0-9._-]+"),
    re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9._-]{12,}"),
    re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_-])AQ\.[A-Za-z0-9_-]{20,}"),
)
_REDACT_MARKER_RE = re.compile(
    r"\[REDACTED:(?:api_key|secret|token)\]"
)
_BEARER_MARKER_RE = re.compile(r"(?i)\bbearer\s+\[REDACTED:token\]|<REDACTED_KEY>")


def _scrub_keys(text: str) -> str:
    """Scrub API keys & Bearer tokens irreversibly to ``<REDACTED_KEY>``."""
    out = redact_text(text)
    for pat in _EXTRA_KEY_PATTERNS:
        out = pat.sub("<REDACTED_KEY>", out)
    out = _BEARER_MARKER_RE.sub("<REDACTED_KEY>", out)
    out = _REDACT_MARKER_RE.sub("<REDACTED_KEY>", out)
    return out


def _tag_for_extra_key(key: str) -> str:
    low = (key or "").strip().lower()
    if "email" in low:
        return "EMAIL"
    if "phone" in low or "mobile" in low or "tel" in low:
        return "PHONE"
    if "ssn" in low:
        return "SSN"
    if "address" in low or "street" in low:
        return "ADDRESS"
    if "name" in low:
        return "NAME"
    return "PII"


class _ScrubState:
    def __init__(self) -> None:
        self.counters: dict[str, int] = {}
        self.value_to_token: dict[str, str] = {}
        self.restore_map: dict[str, str] = {}

    def token_for(self, kind: str, original: str) -> str:
        existing = self.value_to_token.get(original)
        if existing is not None:
            return existing
        idx = self.counters.get(kind, 0) + 1
        self.counters[kind] = idx
        placeholder = f"<REDACTED_{kind}_{idx}>"
        self.value_to_token[original] = placeholder
        self.restore_map[placeholder] = original
        return placeholder


def _scrub_with_state(
    text: str,
    state: _ScrubState,
    extra_values: dict[str, str] | None,
) -> str:
    if not text:
        return text

    # 1. Irreversibly mask API keys / Bearer tokens first (never restorable).
    out = _scrub_keys(text)

    # 2. Apply caller-supplied extra PII values (longest first).
    if extra_values:
        items = sorted(
            (
                (str(k), str(v))
                for k, v in extra_values.items()
                if isinstance(v, str) and len(v.strip()) >= 3
            ),
            key=lambda kv: len(kv[1]),
            reverse=True,
        )
        for key, raw_val in items:
            val = raw_val.strip()
            if _scrub_keys(val) != val:
                out = out.replace(val, "<REDACTED_KEY>")
                continue
            left = r"(?<!\w)" if (val[0].isalnum() or val[0] == "_") else ""
            right = r"(?!\w)" if (val[-1].isalnum() or val[-1] == "_") else ""
            pat = re.compile(f"{left}{re.escape(val)}{right}")
            if pat.search(out):
                kind = _tag_for_extra_key(key)
                token = state.token_for(kind, val)
                def _replace_tok(_m: re.Match[str], _tok: str = token) -> str:
                    return _tok

                out = pat.sub(_replace_tok, out)

    # 3. Pattern-based reversible PII masking.
    for kind, pattern in (
        ("SSN", _SSN_RE),
        ("EMAIL", _EMAIL_RE),
        ("PHONE", _PHONE_INTL_RE),
        ("PHONE", _PHONE_NA_RE),
        ("ADDRESS", _ADDRESS_RE),
    ):
        def _repl(match: re.Match[str], _kind: str = kind) -> str:
            matched = match.group(0)
            return state.token_for(_kind, matched)

        out = pattern.sub(_repl, out)

    return out


def scrub_pii(
    text: str,
    *,
    extra_values: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Scrub PII & secrets from ``text``. Returns ``(scrubbed_text, restore_map)``."""
    state = _ScrubState()
    scrubbed = _scrub_with_state(text or "", state, extra_values)
    return scrubbed, dict(state.restore_map)


def scrub_messages(
    messages: list[dict[str, Any]],
    *,
    extra_values: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Scrub PII across OpenAI-style chat messages without mutating inputs."""
    state = _ScrubState()
    out: list[dict[str, Any]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        cloned = copy.deepcopy(msg)
        content = cloned.get("content")
        if isinstance(content, str):
            cloned["content"] = _scrub_with_state(content, state, extra_values)
        elif isinstance(content, list):
            new_parts: list[Any] = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    new_parts.append({
                        **part,
                        "text": _scrub_with_state(part["text"], state, extra_values),
                    })
                else:
                    new_parts.append(part)
            cloned["content"] = new_parts
        out.append(cloned)
    return out, dict(state.restore_map)


def restore_pii(text: str, mapping: dict[str, str]) -> str:
    """Restore reversible PII placeholders in ``text`` using ``mapping``."""
    out = text or ""
    if not out or not mapping:
        return out
    for placeholder in sorted(mapping.keys(), key=len, reverse=True):
        out = out.replace(placeholder, mapping[placeholder])
    return out

"""Canonical tailoring context: sanitize job inputs and fingerprint sources.

Strips HTML tags/entities and Unicode control characters from job descriptions
before they reach the tailoring model, flags incomplete inputs with
``DATA_INCOMPLETE`` reasons instead of crashing minimal fixtures, and computes
a deterministic SHA-256 ``source_fingerprint`` over canonical inputs.

Ported from V2 ``C:\\Dev\\CIOS-old\\ai\\tailoring_context.py``.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from dataclasses import dataclass

# Unicode spaces and dashes folded during normalization.
_UNICODE_SPACES = "\u00a0\u2007\u202f\u2009\u200a\u2002\u2003\u200b\ufeff\t"
_UNICODE_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class TailoringContext:
    canonical_title: str
    canonical_company: str
    cleaned_description: str
    source_fingerprint: str
    incomplete_reasons: tuple[str, ...]

    def opening_directive(self) -> str:
        """Prompt instruction: the exact canonical company and title must appear in the opening."""
        return (
            f'The opening sentence MUST name the exact company "{self.canonical_company}" '
            f'and the exact role "{self.canonical_title}". Do not paraphrase the company '
            f'name or replace it with a generic phrase like "your company".'
        )


def clean_job_description(raw: str | None) -> str:
    """Decode HTML entities, strip tags, remove Unicode control chars, and normalize whitespace/dashes."""
    if not raw:
        return ""
    out = html.unescape(str(raw))
    out = _TAG_RE.sub(" ", out)
    out = html.unescape(out)  # decode entities revealed after tag stripping
    for ch in _UNICODE_SPACES:
        out = out.replace(ch, " ")
    for ch in _UNICODE_DASHES:
        out = out.replace(ch, "-")
    # Drop ASCII/Unicode control and format chars (Cc/Cf) while turning line breaks into spaces.
    cleaned_chars: list[str] = []
    for ch in out:
        if ch in "\r\n":
            cleaned_chars.append(" ")
        elif unicodedata.category(ch) in {"Cc", "Cf"}:
            continue
        else:
            cleaned_chars.append(ch)
    return _WS_RE.sub(" ", "".join(cleaned_chars)).strip()


def build_tailoring_context(
    master_resume_text: str | None,
    job_title: str | None,
    company: str | None,
    job_description: str | None,
) -> TailoringContext:
    """Sanitize canonical tailoring inputs, record DATA_INCOMPLETE flags, and compute SHA-256 fingerprint."""
    canonical_title = clean_job_description(job_title)
    canonical_company = clean_job_description(company)
    cleaned_description = clean_job_description(job_description)
    master_norm = (master_resume_text or "").strip()

    reasons: list[str] = []
    if not master_norm:
        reasons.append("DATA_INCOMPLETE:master_resume_empty")
    if not canonical_company:
        reasons.append("DATA_INCOMPLETE:company")
    if not canonical_title:
        reasons.append("DATA_INCOMPLETE:title")

    canonical_payload = json.dumps(
        [master_norm, canonical_company, canonical_title, cleaned_description],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

    return TailoringContext(
        canonical_title=canonical_title,
        canonical_company=canonical_company,
        cleaned_description=cleaned_description,
        source_fingerprint=fingerprint,
        incomplete_reasons=tuple(reasons),
    )

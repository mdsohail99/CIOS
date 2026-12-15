"""Industry role-title catalog and deterministic title expansion.

Loads ``cios_search/plugins/sdk/industry_titles.yaml`` lazily once (stdlib +
PyYAML only — no sentence-transformers or torch dependencies).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

_YAML_PATH = Path(__file__).with_name("industry_titles.yaml")
_INDUSTRY_TITLES: dict[str, list[str]] | None = None

_SENIORITY_PREFIXES = (
    "junior",
    "jr.",
    "jr",
    "entry level",
    "entry-level",
    "graduate",
    "grad",
    "associate",
    "trainee",
    "intern",
    "internship",
    "senior",
    "sr.",
    "sr",
    "lead",
    "principal",
    "staff",
)

_ENTRY_SENIORITY = frozenset({
    "junior",
    "jr.",
    "jr",
    "entry level",
    "entry-level",
    "graduate",
    "grad",
    "associate",
    "trainee",
    "intern",
    "internship",
})

_ENGINEERING_DISCIPLINES = (
    "mechanical",
    "electrical",
    "civil",
    "structural",
    "chemical",
    "aerospace",
    "industrial",
    "mechatronic",
    "mechatronics",
    "mining",
)


def load_industry_titles() -> dict[str, list[str]]:
    """Return ``{pattern_key: [title, ...]}`` from ``industry_titles.yaml``."""
    global _INDUSTRY_TITLES
    if _INDUSTRY_TITLES is not None:
        return _INDUSTRY_TITLES
    try:
        data = yaml.safe_load(_YAML_PATH.read_text(encoding="utf-8")) or {}
        industries = data.get("industries") or {}
        _INDUSTRY_TITLES = {
            str(k): [str(t).strip() for t in (v or []) if str(t).strip()]
            for k, v in industries.items()
        }
    except Exception as exc:  # noqa: BLE001 — degrade gracefully if YAML missing/unreadable
        logger.warning("Failed to load industry_titles.yaml (%s), using fallback", type(exc).__name__)
        _INDUSTRY_TITLES = {"default": ["software engineer"]}
    return _INDUSTRY_TITLES


def related_titles(query: str, *, limit: int = 8) -> list[str]:
    """Return role synonyms from ``industry_titles.yaml`` matching ``query``."""
    ql = (query or "").strip().lower()
    if not ql:
        return []
    industries = load_industry_titles()
    matches: list[str] = []
    for key_expr, titles in industries.items():
        keywords = [k.strip().lower() for k in key_expr.split("|") if k.strip()]
        if any(re.search(rf"\b{re.escape(kw)}\b", ql) for kw in keywords):
            for title in titles:
                if title.lower() not in {m.lower() for m in matches}:
                    matches.append(title)
                if len(matches) >= limit:
                    return matches
    return matches


def expand_titles(query: str) -> list[str]:
    """Return search title variants for ``query``.

    A non-empty query is always preserved first as the primary title.
    Seniority modifiers and engineering disciplines produce targeted adjacent
    variants without drifting across unrelated domains. An empty query returns
    representative titles across all configured industries.
    """
    industries = load_industry_titles()
    if not industries:
        return [query] if query else []

    ql = (query or "").lower().strip()
    if not ql:
        broad: list[str] = []
        for titles in industries.values():
            if titles and titles[0] not in broad:
                broad.append(titles[0])
        for titles in industries.values():
            for title in titles[1:]:
                if len(broad) >= 30:
                    break
                if title not in broad:
                    broad.append(title)
        return broad[:30]

    found_disc = next(
        (d for d in _ENGINEERING_DISCIPLINES if d in ql and "engineer" in ql),
        None,
    )
    found_sen = next(
        (s for s in _SENIORITY_PREFIXES if re.search(rf"\b{re.escape(s)}\b", ql)),
        None,
    )

    if found_disc:
        cap = found_disc.capitalize()
        base = f"{cap} Engineer"
        if found_sen in _ENTRY_SENIORITY:
            titles = [query, base, f"Graduate {base}", f"{cap} Design Engineer"]
        elif found_sen in ("senior", "sr.", "sr", "lead", "principal", "staff"):
            titles = [query, base, f"Senior {base}", f"Lead {base}"]
        else:
            titles = [query, f"{cap} Design Engineer", f"Graduate {base}", f"Junior {base}"]
        return list(dict.fromkeys(t.strip() for t in titles if t.strip()))

    if found_sen:
        pattern = rf"\b{re.escape(found_sen)}\b"
        base = " ".join(re.sub(pattern, "", query, flags=re.IGNORECASE).split())
        if base:
            if found_sen in _ENTRY_SENIORITY:
                titles = [query, base, f"Graduate {base}", f"Associate {base}"]
            else:
                titles = [query, base, f"Senior {base}", f"Lead {base}"]
            return list(dict.fromkeys(t.strip() for t in titles if t.strip()))

    return [query]

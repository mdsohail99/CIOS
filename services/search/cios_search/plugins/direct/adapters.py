"""Direct portal adapter registry — loads ``cios_search/plugins/direct/adapters.yaml``.

Maps a canonical company name or alias to its portal URL and strategy so the
direct plugin and router can dispatch official JSON APIs (Amazon search.json,
Workday CXS tenants like Nvidia / Stryker) cleanly.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from cios_search.plugins.sdk.intent import canonical_company_alias, strip_company_noise

logger = logging.getLogger(__name__)

_PATH = Path(__file__).with_name("adapters.yaml")
_cache: dict[str, dict[str, Any]] | None = None


def _load() -> dict[str, dict[str, Any]]:
    global _cache
    if _cache is not None:
        return _cache
    try:
        data = yaml.safe_load(_PATH.read_text(encoding="utf-8")) or {}
        raw = data.get("direct_portals") or {}
        _cache = {
            str(k): dict(v)
            for k, v in raw.items()
            if isinstance(v, dict)
        }
    except Exception as exc:  # noqa: BLE001 — missing/corrupt YAML degrades to empty map
        logger.warning("Failed to load adapters.yaml: %s", type(exc).__name__)
        _cache = {}
    return _cache


def get_adapter(company: str) -> dict[str, Any] | None:
    """Return the adapter dict for a canonical company name or alias.

    Strips legal/regional noise (pty, ltd, inc, llc, corp, group, technologies,
    australia, india, uk, us) and matches configured aliases cleanly.
    """
    data = _load()
    raw_key = (company or "").strip().lower()
    if not raw_key:
        return None
    alias_target = canonical_company_alias(company)
    candidate_keys = {raw_key}
    stripped = strip_company_noise(company)
    if stripped:
        candidate_keys.add(stripped)
        candidate_keys.add(stripped.replace(" ", ""))
    if alias_target:
        alias_norm = strip_company_noise(alias_target) or alias_target.lower()
        candidate_keys.add(alias_target.lower())
        candidate_keys.add(alias_norm)
        candidate_keys.add(alias_norm.replace(" ", ""))

    for canonical, entry in data.items():
        name = entry.get("name", canonical)
        names_to_check = [canonical, name, *(entry.get("aliases") or [])]
        for target in names_to_check:
            t_str = str(target or "").strip().lower()
            if not t_str:
                continue
            t_stripped = strip_company_noise(t_str)
            if t_str in candidate_keys or (
                t_stripped
                and (
                    t_stripped in candidate_keys
                    or t_stripped.replace(" ", "") in candidate_keys
                )
            ):
                return {**entry, "canonical": canonical}
    return None


def all_adapters() -> list[dict[str, Any]]:
    """All configured adapters, each with its canonical key."""
    return [{**entry, "canonical": canonical} for canonical, entry in _load().items()]


def strategy_for(company: str) -> str | None:
    """Return the strategy for a company, or None if not a known direct portal."""
    adapter = get_adapter(company)
    return str(adapter["strategy"]) if adapter and adapter.get("strategy") else None


def reload() -> None:
    """Clear the cached adapter registry and reload from disk."""
    global _cache
    _cache = None
    _load()

"""Company registry for ATS-board plugins.

``companies.yaml`` lists employers with public Greenhouse / Lever /
Ashby / SmartRecruiters boards. A board is listed as live only after
the probe script (scripts/update_companies.py) has verified it returns
jobs; unverified entries stay out of the live list.

Slug fallbacks: ``match_company_entries`` generates normalised slug
variants (e.g. "atlassian" -> ["atlassian"], "Canva Pty Ltd" ->
["canva-pty-ltd", "canva"]) so a company search can probe boards
without an exact registry hit.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "companies.yaml"


def slug_variants(name: str) -> list[str]:
    """Normalised slug variants for a company name, longest first."""
    base = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    if not base:
        return []
    variants = [base]
    # Drop common legal suffixes.
    for suffix in ("-pty-ltd", "-ltd", "-inc", "-llc", "-pty", "-co", "-group",
                   "-holdings", "-australia", "-au"):
        if base.endswith(suffix) and len(base) > len(suffix) + 1:
            variants.append(base[: -len(suffix)])
    # First token only ("canva pty ltd" -> "canva").
    first = base.split("-")[0]
    if first and first not in variants:
        variants.append(first)
    return variants


def match_company_entries(name: str, companies: list[dict]) -> list[dict]:
    """Return registry entries whose name or any board slug matches
    a slug variant of ``name``."""
    variants = set(slug_variants(name))
    hits = []
    for entry in companies:
        slugs = {str(v).lower() for v in entry.values()
                 if isinstance(v, str) and v}
        slugs.add(slug_variants(str(entry.get("name", "")))[0]
                  if slug_variants(str(entry.get("name", ""))) else "")
        if variants & slugs or slug_variants(str(entry.get("name", ""))) == variants:
            hits.append(entry)
    return hits


def load_companies(path: Path | str | None = None) -> list[dict]:
    """Load companies.yaml. Returns [] when the file is absent."""
    path = Path(path) if path else DEFAULT_PATH
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    companies = data.get("companies", [])
    return [c for c in companies if isinstance(c, dict) and c.get("name")]


def boards_for_company(entry: dict) -> dict:
    """{ats_name: slug} for the boards an entry actually has."""
    boards = {}
    for ats in ("greenhouse", "ashby", "lever", "smartrecruiters"):
        slug = entry.get(ats)
        if slug:
            boards[ats] = str(slug)
    return boards

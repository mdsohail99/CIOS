"""Search-intent normalisation.

Turns a raw (query, location, company, work_mode) search into a canonical
intent the router and plugins share: cleaned query words, expanded title
variants (via ``industry_titles.py``), resolved region (via ``geo.py``),
optional company slug, and remote flag.

Zero hardcoded default location or city; zero torch/sentence-transformers.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from .geo import is_remote_location, resolve_region
from .industry_titles import expand_titles

_KNOWN_COMPANIES_PATH = Path(__file__).resolve().parent / "known_companies.yaml"

_COMPANY_NOISE_TOKENS = frozenset({
    "pty", "ltd", "inc", "llc", "corp", "corporation", "limited",
    "company", "co", "group", "technologies", "technology",
    "australia", "india", "uk", "us", "usa", "pvt",
})

_COMPANY_ALIASES: dict[str, str] = {
    "facebook": "Meta",
    "fb": "Meta",
    "instagram": "Meta",
    "whatsapp": "Meta",
    "alphabet": "Google",
    "deepmind": "Google",
    "google deepmind": "Google",
    "youtube": "Google",
    "aws": "Amazon",
    "amazon web services": "Amazon",
    "github": "Microsoft",
    "bosch": "BoschGroup",
    "robert bosch": "BoschGroup",
    "bosch group": "BoschGroup",
    "weights biases": "CoreWeave",
    "weights and biases": "CoreWeave",
    "wandb": "CoreWeave",
}

_AMBIGUOUS_COMPANY_WORDS = frozenset({
    "target", "block", "linear", "square", "wise", "later", "faculty", "snap",
})

_AMBIGUOUS_SAFE_CONTEXT = frozenset({
    "jobs", "careers", "hiring", "openings", "roles", "positions", "company",
    "inc", "llc", "corp", "ltd", "pty", "co", "australia", "india", "uk", "us",
    "engineer", "developer", "designer", "manager", "recruiter", "intern",
    "internship", "software", "frontend", "backend", "fullstack", "senior",
    "junior", "staff", "principal", "lead", "at",
})


def normalize_company(query: str) -> str:
    """Return a normalized company key from a raw company input."""
    return re.sub(r"[^a-z0-9 ]", "", (query or "").lower()).strip()


def strip_company_noise(query: str) -> str:
    """Normalize a company string and strip legal/regional suffix noise."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", (query or "").lower()).strip()
    if not cleaned:
        return ""
    tokens = [t for t in cleaned.split() if t not in _COMPANY_NOISE_TOKENS]
    return " ".join(tokens)


def canonical_company_alias(query: str) -> str | None:
    """Return canonical brand/parent company for a known alias, or None."""
    raw_norm = re.sub(r"[^a-z0-9]+", " ", (query or "").lower()).strip()
    if raw_norm in _COMPANY_ALIASES:
        return _COMPANY_ALIASES[raw_norm]
    stripped = strip_company_noise(query)
    if stripped in _COMPANY_ALIASES:
        return _COMPANY_ALIASES[stripped]
    return None


@lru_cache(maxsize=1)
def _load_known_companies() -> list[dict]:
    """Known companies (slug/name/aliases) for query extraction.

    Returns [] when the file is absent — extraction then falls back
    to the "at <company>" pattern only."""
    try:
        data = yaml.safe_load(_KNOWN_COMPANIES_PATH.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return []
    companies = data.get("companies", [])
    return [c for c in companies
            if isinstance(c, dict) and c.get("slug") and c.get("name")]


def _strip_company_tokens(query: str, company_slug: str) -> str:
    """Remove a company name/alias mention from the query."""
    company = next((c for c in _load_known_companies()
                    if c["slug"] == company_slug), None)
    if company is None:
        return query
    tokens = [company["name"]] + list(company.get("aliases") or [])
    result = query
    for token in sorted(tokens, key=len, reverse=True):
        if not token:
            continue
        pattern = rf"\b{re.escape(str(token))}\b"
        if re.search(pattern, result, flags=re.IGNORECASE):
            result = re.sub(pattern, " ", result, flags=re.IGNORECASE)
    result = re.sub(r"\bat\b", " ", result, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", result).strip()


def _ambiguous_match_allowed(name: str, query: str) -> bool:
    low_name = name.strip().lower()
    if low_name not in _AMBIGUOUS_COMPANY_WORDS:
        return True
    if re.search(rf"\bat\s+{re.escape(low_name)}\b", query, flags=re.IGNORECASE):
        return True
    tokens = re.findall(r"[a-z0-9]+", query.lower())
    if len(tokens) == 1:
        return True
    return all(tok in _AMBIGUOUS_SAFE_CONTEXT or tok == low_name for tok in tokens)


def extract_company_from_query(query: str) -> str:
    """Company slug from a query, or "" when none is mentioned.

    Checks the known-companies table (name + aliases, word-boundary,
    case-insensitive; longest match wins), then the generic
    "at <word>" pattern as a fallback. Never invents a company.
    """
    q = (query or "").strip()
    if not q:
        return ""
    best_slug = ""
    best_len = 0
    for company in _load_known_companies():
        names = [company["name"]] + list(company.get("aliases") or [])
        for name in names:
            name_str = str(name or "").strip()
            if not name_str:
                continue
            if re.search(rf"\b{re.escape(name_str)}\b", q, flags=re.IGNORECASE):
                if not _ambiguous_match_allowed(name_str, q):
                    continue
                if len(name_str) > best_len:
                    best_slug, best_len = company["slug"], len(name_str)
    if best_slug:
        return best_slug
    match = re.search(r"\bat\s+([A-Za-z][A-Za-z0-9 .&-]{1,40})\s*$",
                      q, flags=re.IGNORECASE)
    if match:
        candidate = match.group(1).strip()
        return re.sub(r"[^a-z0-9]+", "", candidate.lower())
    return ""


@dataclass
class SearchIntent:
    query: str
    query_words: list[str] = field(default_factory=list)
    expanded_titles: list[str] = field(default_factory=list)
    location: str = ""
    country: str = ""
    region: str = "global"
    company: str = ""
    remote: bool = False
    work_mode: str = ""  # "remote" | "hybrid" | "onsite" | ""

    def title_matches(self, title: str) -> bool:
        """True when any query word (>= 2 chars) appears in the title.

        Any-word, not all-word: "software developer" must still match a
        "Software Engineer" posting — the words are near-synonyms in
        job titles, and every plugin's own local filter uses any-word
        matching. The pipeline must not be stricter than the plugins."""
        low = (title or "").lower()
        words = [w for w in self.query_words if len(w) >= 2]
        if not words:
            return True
        return any(word in low for word in words)


def normalize_query(query: str) -> list[str]:
    words = re.findall(r"[a-z0-9+#.]+", (query or "").lower())
    stopwords = {"and", "or", "the", "a", "an", "for", "in", "of", "job", "jobs"}
    return [w for w in words if w not in stopwords]


def slugify_company(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


def build_intent(query: str, location: str = "", company: str = "",
                 work_mode: str = "") -> SearchIntent:
    query = (query or "").strip()
    if not company:
        company = extract_company_from_query(query)
        if company:
            query = _strip_company_tokens(query, company)
    country, region = resolve_region(location)
    remote = is_remote_location(location) or work_mode.lower() == "remote"
    return SearchIntent(
        query=query,
        query_words=normalize_query(query),
        expanded_titles=expand_titles(query) if query else [],
        location=(location or "").strip(),
        country=country,
        region=region,
        company=slugify_company(company) if company else "",
        remote=remote,
        work_mode=(work_mode or "").lower(),
    )

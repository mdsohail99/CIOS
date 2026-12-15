"""Adzuna parser + shared salary / posted-date / block-detection parsing.

Canonical identity: (source, external_id, content_hash) where content_hash
is SHA-256 of (title, company, location, description, salary)
(docs/data/schema.md §5).

Parser status (docs/scraping/sources.md):
- Adzuna: official API adapter. Live whenever user/vault credentials exist.

NO CAPTCHA solving, NO credentialed access, NO bot-control bypass.
Parsers only ever see public, unauthenticated HTML / API JSON.
"""
from __future__ import annotations

import hashlib
import json
import re
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Canonical identity
# ---------------------------------------------------------------------------

def content_hash(title: str, company: str, location: str, description: str, salary: str = "") -> str:
    canonical = f"{title.strip()}|{company.strip()}|{location.strip()}|{description.strip()}|{salary.strip()}"
    return hashlib.sha256(canonical.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Salary currency: from the listing's own country, never assumed
# ---------------------------------------------------------------------------

# ISO 3166 country -> ISO 4217 currency, for the countries these
# parsers can see (Adzuna's country list + the geo lookup's
# coverage). A currency is only ever reported when the listing's
# country is known; unknown stays None ("never guessed", as in the
# plugin SDK). No country's currency is a default.
COUNTRY_CURRENCY: dict[str, str] = {
    "AU": "AUD", "NZ": "NZD", "GB": "GBP", "US": "USD", "CA": "CAD",
    "DE": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR", "NL": "EUR",
    "BE": "EUR", "AT": "EUR", "PT": "EUR", "PL": "PLN", "DK": "DKK",
    "CH": "CHF", "SE": "SEK", "NO": "NOK", "IN": "INR", "SG": "SGD",
    "MX": "MXN", "BR": "BRL", "ZA": "ZAR", "AE": "AED", "SA": "SAR",
    "QA": "QAR", "KW": "KWD",
}


def _load_resolve_region():
    """``resolve_region`` from the geo module. None when unavailable —
    callers then report no country rather than guessing one."""
    try:
        from cios_search.plugins.sdk.geo import resolve_region
        return resolve_region
    except ImportError:
        return None


def resolve_country(location: str | None) -> str | None:
    """ISO country code for a free-text location, or None when it
    resolves to no known country (remote / unknown)."""
    if not location:
        return None
    fn = _load_resolve_region()
    if fn is None:
        return None
    country, _region = fn(location)
    return country or None


def currency_for_location(location: str | None) -> str | None:
    """Currency for a free-text location, via the geo lookup
    (city/state/country -> ISO country -> currency). None when the
    location resolves to no known country (remote / unknown)."""
    country = resolve_country(location)
    return COUNTRY_CURRENCY.get(country.upper()) if country else None


def currency_for_country(country: str | None) -> str | None:
    """Currency for an ISO country code (e.g. "gb" -> GBP). None when
    the code is not a known country in the table."""
    if not country:
        return None
    return COUNTRY_CURRENCY.get(str(country).strip().upper())


_NON_USD_CODE_RE = re.compile(
    r"\b(?:CAD|AUD|NZD|HKD|SGD|MXN|BRL|TWD|CLP|ARS|COP|BBD|JMD|BND|FJD|TTD|XCD)\b",
    re.IGNORECASE,
)
_EXPLICIT_USD_RE = re.compile(r"\bUSD\b|(?<![A-Za-z])US\$|(?<![A-Za-z])\$", re.IGNORECASE)


def has_explicit_usd(text: str | None) -> bool:
    """True only when ``text`` carries an explicit USD / US$ / bare-$ marker.

    Rejects non-USD dollar prefixes (CA$, A$, NZ$, AU$, HK$, S$, etc.) and
    non-USD currency codes (CAD, AUD, NZD, ...) when no explicit USD/US$ is present.
    """
    if not text:
        return False
    if re.search(r"\bUSD\b|(?<![A-Za-z])US\$", text, re.IGNORECASE):
        return True
    if _NON_USD_CODE_RE.search(text):
        return False
    return bool(_EXPLICIT_USD_RE.search(text))


# ---------------------------------------------------------------------------
# Shared field parsing
# ---------------------------------------------------------------------------

_JOB_TYPES = {"full-time", "part-time", "contract", "casual", "internship"}
_JOB_TYPE_ALIASES = {
    "full time": "full-time", "full-time": "full-time", "full_time": "full-time",
    "part time": "part-time", "part-time": "part-time", "part_time": "part-time",
    "contract": "contract", "casual": "casual", "internship": "internship",
    "temporary": "contract", "temp": "contract",
}

# $120,000 - $140,000 per year | $60/hr | $1,500 per week | $90k p.a.
_SALARY_RE = re.compile(
    r"\$?\s*([\d,]+(?:\.\d+)?)\s*([kK])?\s*"
    r"(?:[-–—to]+\s*\$?\s*([\d,]+(?:\.\d+)?)\s*([kK])?)?\s*"
    r"(?:per|/|p\.?a\.?|a year|an hour)?\s*"
    r"(hour|hr|day|week|fortnight|month|year|annum|p\.?a\.?)?",
    re.IGNORECASE)
_PERIOD_ALIASES = {
    "hour": "hour", "hr": "hour", "day": "day", "week": "week",
    "fortnight": "week",  # schema has no fortnight; closest is week (see note below)
    "month": "month", "year": "year", "annum": "year", "p.a.": "year", "pa": "year",
}
# NOTE: schema pay_period enum is hour|day|week|month|year only. A fortnightly
# figure is converted to its weekly equivalent (value / 2) so the stored
# pay_period is always a schema value and the amount stays comparable.


def _amount(raw: str, kilo: str | None) -> float:
    value = float(raw.replace(",", ""))
    return value * 1000 if kilo else value


def parse_salary(text: str | None) -> tuple[float | None, float | None, str | None]:
    """Parse a salary string -> (min, max, pay_period).

    Returns (None, None, None) when no salary is present. A single figure
    is returned as both min and max. Amounts are returned as stated (the
    caller normalises fortnight -> weekly); pay_period is always one of
    hour|day|week|month|year, or None.
    """
    if not text:
        return None, None, None
    match = _SALARY_RE.search(text.replace("\u00a0", " "))
    if not match:
        return None, None, None
    low_raw, low_k, high_raw, high_k, period_raw = match.groups()
    low = _amount(low_raw, low_k)
    high = _amount(high_raw, high_k) if high_raw else low
    period = None
    if period_raw:
        key = period_raw.lower().rstrip(".")
        period = _PERIOD_ALIASES.get(key)
        if key == "fortnight":
            low, high = low / 2, high / 2
            period = "week"
    if period is None:
        # A bare "$120,000" with no period is an annual salary.
        period = "year" if low >= 1000 else None
        if period is None:
            return None, None, None
    return low, high, period


_RELATIVE_RE = re.compile(
    r"(?:(\d+)\+?\s*(minute|hour|day|week|month)s?\s*ago|just (?:now|posted)|today|yesterday)",
    re.IGNORECASE)


def parse_posted_at(text: str | None, now: datetime | None = None) -> datetime | None:
    """Parse a posted date: ISO-8601, or relative text ('2 days ago',
    '30d+', 'Just posted', 'Today', 'Yesterday'). Returns UTC or None."""
    if not text:
        return None
    now = now or datetime.now(UTC)
    cleaned = text.strip()
    if not cleaned:
        return None
    # ISO-8601 / YYYY-MM-DD (Adzuna `created`, JSON-LD datePosted).
    iso = cleaned.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        pass
    lowered = cleaned.lower()
    if lowered in {"just posted", "just now", "today"}:
        return now
    if lowered == "yesterday":
        return now - timedelta(days=1)
    match = re.match(r"(\d+)\s*d\+?", lowered)  # Indeed-style "30d+"
    if match:
        return now - timedelta(days=int(match.group(1)))
    match = _RELATIVE_RE.search(lowered)
    if match:
        amount, unit = match.groups()
        if amount is None:
            return now
        delta = {"minute": timedelta(minutes=int(amount)), "hour": timedelta(hours=int(amount)),
                 "day": timedelta(days=int(amount)), "week": timedelta(weeks=int(amount)),
                 "month": timedelta(days=30 * int(amount))}[unit.lower()]
        return now - delta
    return None


def parse_job_type(text: str | None) -> str | None:
    if not text:
        return None
    lowered = text.strip().lower()
    if lowered in _JOB_TYPES:
        return lowered
    return _JOB_TYPE_ALIASES.get(lowered)


def is_remote(title: str, location: str, description: str = "") -> bool:
    loc = (location or "").lower()
    if "remote" in loc or "work from home" in loc or "wfh" in loc:
        return True
    text = f"{title} {description}".lower()
    return "remote work" in text or "work from home" in text or "wfh" in text


def normalise_location(location: str) -> str:
    return " ".join((location or "").split())


# ---------------------------------------------------------------------------
# Block / CAPTCHA detection — never solve, just stop.
# ---------------------------------------------------------------------------

_BLOCK_MARKERS = ("captcha", "verify you are human", "unusual traffic",
                  "access denied", "are you a robot", "please verify",
                  "blocked", "robot check", "enable javascript and cookies")


class BlockedError(RuntimeError):
    """The source blocked automated access (CAPTCHA / 403 / bot check)."""


class ParserError(RuntimeError):
    """The page changed shape or carried no parseable listings."""


def detect_block(html: str, status: int | None = None) -> None:
    if status in (403, 429):
        raise BlockedError(f"Source returned HTTP {status} — backing off, not retrying past the limit")
    lowered = html.lower()
    if any(marker in lowered for marker in _BLOCK_MARKERS):
        raise BlockedError("Block/CAPTCHA marker found in page — stopping, never solving")


def _json_ld_job_postings(html: str) -> list[dict]:
    """schema.org JobPosting blocks — the most stable signal on all three
    HTML sources, tried before any site-specific CSS selector."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    out: list[dict] = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or "")
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("@type") == "JobPosting":
                out.append(item)
            graph = item.get("@graph")
            if isinstance(graph, list):
                out.extend(i for i in graph
                           if isinstance(i, dict) and i.get("@type") == "JobPosting")
    return out


def _job_from_json_ld(source: str, item: dict) -> dict:
    def _name(value):
        if isinstance(value, dict):
            return str(value.get("name") or "")
        return str(value or "")

    title = str(item.get("title") or "")
    company = _name(item.get("hiringOrganization"))
    location = item.get("jobLocation")
    if isinstance(location, list):
        location = location[0] if location else {}
    loc_text = ""
    if isinstance(location, dict):
        address = location.get("address") or {}
        loc_text = _name(address) if isinstance(address, str) else " ".join(
            str(address.get(k) or "") for k in ("addressLocality", "addressRegion", "addressCountry")
            if address.get(k))
        loc_text = loc_text or _name(location.get("name"))
    elif isinstance(location, str):
        loc_text = location
    salary_min = salary_max = pay_period = None
    base_salary = item.get("baseSalary") or {}
    salary_currency = None
    if isinstance(base_salary, dict):
        value = base_salary.get("value") or {}
        if isinstance(value, dict):
            salary_min = value.get("minValue")
            salary_max = value.get("maxValue") or salary_min
            unit = str(value.get("unitText") or "").lower()
            pay_period = {"hour": "hour", "day": "day", "week": "week",
                          "month": "month", "year": "year"}.get(unit)
            # schema.org MonetaryAmount may state its own currency.
            raw_currency = str(value.get("currency") or "").strip().upper()
            if len(raw_currency) == 3 and raw_currency.isalpha():
                salary_currency = raw_currency
    if salary_currency is None:
        salary_currency = currency_for_location(loc_text)
    url = str(item.get("url") or "").strip()
    if url and not url.lower().startswith(("http://", "https://")):
        url = ""
    external_id = ""
    if url:
        external_id = urlparse(url).path.rstrip("/").split("/")[-1]
    description = str(item.get("description") or "")
    posted = parse_posted_at(str(item.get("datePosted") or "") or None)
    job_type_raw = item.get("employmentType")
    if isinstance(job_type_raw, list):
        job_type_raw = job_type_raw[0] if job_type_raw else None
    job_type = parse_job_type(str(job_type_raw or "").replace("FULL_TIME", "full-time")
                              .replace("PART_TIME", "part-time").replace("_", "-").lower()
                              or None)
    salary_text = f"{salary_min or ''} {salary_max or ''}"
    return {"source": source, "external_id": external_id or url,
            "title": title, "company": company, "location": normalise_location(loc_text),
            "description": description, "url": url,
            "salary_currency": salary_currency, "salary_min": salary_min, "salary_max": salary_max,
            "pay_period": pay_period, "posted_at": posted,
            "job_type": job_type, "remote": is_remote(title, loc_text, description),
            "industry": None,
            "content_hash": content_hash(title, company, loc_text, description, salary_text)}


def _require_fields(job: dict) -> dict | None:
    """Drop listings with no usable title/company/url — they cannot be deduped."""
    if not job.get("title") or not job.get("url"):
        return None
    return job


# ---------------------------------------------------------------------------
# Parser interface
# ---------------------------------------------------------------------------

class BaseParser(ABC):
    source: str = ""

    @abstractmethod
    def parse_listing(self, raw: dict) -> dict:
        """Parse one structured record (API JSON / feed item) -> canonical dict."""

    def parse_list_page(self, html: str, base_url: str = "") -> list[dict]:
        """Parse a public search-results HTML page -> canonical dicts."""
        raise NotImplementedError("List-page parsing is per-site")


class AdzunaParser(BaseParser):
    """Adzuna official API adapter (public API where available).

    API salaries are ANNUAL amounts in the country's currency;
    ``salary_is_predicted`` flags Adzuna-estimated pay. ``created``
    is ISO-8601. ``redirect_url`` is the canonical apply URL.
    ``country`` is the Adzuna country code the search ran in (e.g.
    "gb") — the salary currency follows it, never an assumed one.
    """
    source = "adzuna"

    def parse_listing(self, raw: dict, country: str | None = None) -> dict:
        company = (raw.get("company") or {}).get("display_name", "")
        location = (raw.get("location") or {}).get("display_name", "")
        title = raw.get("title", "")
        description = raw.get("description", "")
        salary_min = raw.get("salary_min")
        salary_max = raw.get("salary_max")
        salary_text = " ".join(str(v) for v in (salary_min, salary_max) if v is not None)
        contract_time = str(raw.get("contract_time") or "").lower()
        contract_type = str(raw.get("contract_type") or "").lower()
        job_type = parse_job_type(contract_time.replace("_", "-")) or \
            ("contract" if contract_type == "contract" else None)
        posted = parse_posted_at(str(raw.get("created") or "") or None)
        category = (raw.get("category") or {}).get("label")
        raw_url = str(raw.get("redirect_url") or "").strip()
        safe_url = raw_url if raw_url.lower().startswith(("http://", "https://")) else ""
        return {"source": "adzuna", "external_id": str(raw.get("id")),
                "title": title, "company": company,
                "location": normalise_location(location),
                "description": description, "url": safe_url,
                "salary_currency": currency_for_country(country) or currency_for_location(location),
                "salary_min": float(salary_min) if salary_min is not None else None,
                "salary_max": float(salary_max) if salary_max is not None else None,
                "pay_period": "year" if (salary_min is not None or salary_max is not None) else None,
                "salary_is_predicted": bool(raw.get("salary_is_predicted")),
                "posted_at": posted, "job_type": job_type,
                "remote": is_remote(title, location, description),
                "industry": category,
                "content_hash": content_hash(title, company, location, description, salary_text)}


PARSERS = {"adzuna": AdzunaParser()}

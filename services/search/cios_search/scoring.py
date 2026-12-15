"""Job quality & posting legitimacy scoring for ingested listings.

Self-contained mirror of ``apps/api/src/plugins/jobs/services/job_quality.py``
(12 canonical lowercase kebab-case signals, 4 quality statuses, zero
imports from ``apps/api``).
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Any

CANONICAL_QUALITY_SIGNALS: tuple[str, ...] = (
    "no-company-info",
    "pay-to-apply",
    "vague-description",
    "duplicate-posting",
    "suspicious-contact",
    "unrealistic-salary",
    "missing-location",
    "expired-posting",
    "repost-spam",
    "ghost-job",
    "boilerplate-description",
    "visa-mismatch",
)
CANONICAL_QUALITY_SIGNAL_SET: frozenset[str] = frozenset(CANONICAL_QUALITY_SIGNALS)
SCORE_PER_SIGNAL = 15

PAY_TO_APPLY = re.compile(
    r"pay (to apply|a fee|for (training|equipment|placement))|upfront (fee|payment)|send money",
    re.IGNORECASE,
)
VAGUE = re.compile(
    r"earn (up to )?\$?\d+[k,]? ?(a )?(day|week) (from home|no experience)",
    re.IGNORECASE,
)
EXPIRED_PHRASES = re.compile(
    r"no longer accepting applications"
    r"|this position has been filled"
    r"|position has been filled"
    r"|job is closed"
    r"|application deadline has passed"
    r"|posting has expired"
    r"|job has expired",
    re.IGNORECASE,
)

MIN_DESCRIPTION_CHARS = 150
GENERIC_BOILERPLATE_PHRASES = (
    "seeking a dynamic",
    "fast-paced environment",
    "hiring immediately",
    "join our team",
    "we are looking for",
    "exciting opportunity",
    "we offer competitive",
    "great opportunity",
)
GENERIC_BOILERPLATE_RATIO = 0.25

MIN_PLAUSIBLE_ANNUAL_SALARY = 1000
MAX_PLAUSIBLE_ANNUAL_SALARY = 500_000
MAX_PLAUSIBLE_HOURLY_RATE = 500
STALE_AFTER_DAYS = 30
DEFAULT_REPOST_WINDOW_DAYS = 90

TRUSTED_JOB_SOURCES: tuple[str, ...] = (
    "linkedin",
    "greenhouse",
    "ashby",
    "lever",
    "smartrecruiters",
    "workday",
    "builtin",
    "themuse",
    "ycombinator",
    "hackernews",
)

MIDDLE_EAST_LOCATION_TERMS = (
    "uae", "united arab emirates", "dubai", "abu dhabi", "sharjah",
    "saudi", "riyadh", "jeddah", "qatar", "doha", "kuwait", "bahrain",
    "oman", "muscat", "jordan", "amman", "lebanon", "beirut",
    "middle east", "mideast",
)

SPONSORSHIP_PATTERNS = (
    (r"\bno sponsorship\b", "JD explicitly states no sponsorship"),
    (r"\bsponsorship not available\b", "JD states sponsorship is not available"),
    (r"\bcannot provide sponsorship\b", "JD states employer cannot provide sponsorship"),
    (r"\bno visa sponsorship\b", "JD explicitly states no visa sponsorship"),
    (r"\bno work visa\b", "JD states no work visa support"),
    (r"\bmust be authorized to work\b", "JD requires existing work authorization"),
    (r"\bus citizens only\b", "JD is restricted to US citizens only"),
    (r"\bno h[- ]?1b\b", "JD states no H-1B sponsorship"),
    (r"\bnot offering visa\b", "JD states visa sponsorship is not offered"),
    (r"\bwill not sponsor\b", "JD states employer will not sponsor"),
    (r"\b(?:do|does) not offer (?:visa )?sponsorship\b", "JD states visa sponsorship is not offered"),
    (r"\bdon'?t offer (?:visa )?sponsorship\b", "JD states visa sponsorship is not offered"),
)

SENIORITY_TOKENS = frozenset({
    "junior", "mid", "middle", "senior", "staff", "principal", "lead", "head",
    "chief", "associate", "intern", "entry",
})
SUB_BASELINE_SENIORITY = frozenset({"associate", "junior", "entry", "intern"})
ROLE_STOPWORDS = frozenset({
    "junior", "mid", "middle", "senior", "staff", "principal", "lead", "head",
    "chief", "associate", "intern", "entry", "level",
    "remote", "hybrid", "onsite", "contract", "contractor", "freelance",
    "fulltime", "parttime", "permanent", "temporary", "internship",
    "role", "position", "opportunity", "team", "based",
    "repost", "reposted", "relisted",
    "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad", "pune", "chennai",
    "london", "berlin", "paris", "madrid", "barcelona", "amsterdam", "dublin",
    "york", "francisco", "seattle", "boston", "austin", "chicago", "toronto",
    "tokyo", "singapore", "sydney", "melbourne", "lisbon", "warsaw",
    "europe", "emea", "apac", "latam", "americas", "india", "spain", "germany",
    "france", "italy", "canada", "brazil", "mexico", "japan",
    "with", "from", "into", "over", "this", "that",
})
SHORT_SPECIALTY = frozenset({
    "api", "sre", "sdk", "cli", "gpu", "cpu",
    "ios", "qa", "ux", "ui", "ar", "vr",
    "ocr", "crm", "erp",
})
BASELINE_TOKENS = frozenset({
    "software", "engineer", "developer", "manager", "architect", "analyst",
    "designer", "consultant", "specialist", "platform", "systems", "services",
    "backend", "frontend", "full", "stack", "fullstack", "product",
})
_MTS_PREFIX = re.compile(r"\bmember\s+of\s+technical\s+staff\b")
LEGAL_SUFFIXES = (
    "incorporated", "inc", "corporation", "corp", "company", "co",
    "limited", "ltd", "llc", "llp", "lp", "plc",
)
GENERIC_DESCRIPTORS = (
    "group", "holdings", "technologies", "technology", "solutions",
    "canada", "international",
)


def _normalize_title(value: Any) -> str:
    text = unicodedata.normalize("NFD", str(value if value is not None else "").lower())
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def _role_tokens(role: str | None) -> list[str]:
    text = _normalize_title(role)
    text = re.sub(r"\b([a-z0-9]{1,3})/([a-z0-9]{1,3})\b", r"\1\2", text)
    text = _MTS_PREFIX.sub(" engineer ", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return [w for w in text.split() if (len(w) > 3 or w in SHORT_SPECIALTY) and w not in ROLE_STOPWORDS]


def _role_fuzzy_match(a: str | None, b: str | None) -> bool:
    ta = str(a or "").strip().lower()
    tb = str(b or "").strip().lower()
    if ta and ta == tb:
        return True
    sen_a = {w for w in re.sub(r"[^a-z0-9\s]", " ", _normalize_title(a)).split() if w in SENIORITY_TOKENS}
    sen_b = {w for w in re.sub(r"[^a-z0-9\s]", " ", _normalize_title(b)).split() if w in SENIORITY_TOKENS}
    if sen_a and sen_b and not (sen_a & sen_b):
        return False
    if (sen_a ^ sen_b) and any(s in SUB_BASELINE_SENIORITY for s in (sen_a or sen_b)):
        return False
    wa, wb = list(set(_role_tokens(a))), list(set(_role_tokens(b)))
    if not wa or not wb:
        return False
    overlap = [w for w in wa if w in set(wb)]
    if len(overlap) < 2 or not any(w not in BASELINE_TOKENS for w in overlap):
        return False
    smaller, larger = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    is_proper_subset = len(larger) > len(smaller) and len(overlap) == len(smaller)
    if is_proper_subset:
        smaller_set = set(smaller)
        if any(w not in BASELINE_TOKENS for w in larger if w not in smaller_set):
            return False
    return len(overlap) / len(set(wa + wb)) >= 0.6


def _normalize_company_name(name: Any) -> str:
    key = re.sub(r"\([^)]*\)", " ", str(name or "").lower()).replace("&", " and ")
    key = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", key)).strip()
    changed = True
    while changed:
        changed = False
        for suffix in LEGAL_SUFFIXES:
            pat = re.compile(rf"\s{re.escape(suffix)}$")
            if pat.search(key):
                key = pat.sub("", key).strip()
                changed = True
    for word in GENERIC_DESCRIPTORS:
        pat = re.compile(rf"\s{re.escape(word)}$")
        if pat.search(key):
            key = pat.sub("", key).strip()
            break
    return key


def _to_utc_datetime(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _parse_salary_amount(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    text = str(value).strip().lower().replace(",", "")
    if not text:
        return None
    try:
        parsed = float(text)
        return parsed if math.isfinite(parsed) else None
    except ValueError:
        pass
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*([kmb]?)", text)
    if not m:
        return None
    amount = float(m.group(1))
    suffix = m.group(2)
    if suffix == "k":
        amount *= 1000
    elif suffix == "m":
        amount *= 1_000_000
    elif suffix == "b":
        amount *= 1_000_000_000
    return amount if math.isfinite(amount) else None


def _attr(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def assess_job_quality(
    job: Any,
    *,
    profile: Any = None,
    history: Iterable[Any] | None = None,
    is_duplicate: bool = False,
    now: datetime | date | str | None = None,
) -> dict[str, Any]:
    """Evaluate the 12 canonical job-quality signals, score (0..100), and status."""
    if job is None:
        job = {}
    now_dt = _to_utc_datetime(now) or datetime.now(UTC)

    title = str(_attr(job, "title", None) or _attr(job, "role_title", "") or "")
    company = str(_attr(job, "company", None) or _attr(job, "company_name", "") or "")
    desc = str(_attr(job, "description", "") or "")
    location = str(_attr(job, "location", "") or "")
    scam_override = bool(_attr(job, "scam_override", False))

    reasons: dict[str, str] = {}
    if not company.strip():
        reasons["no-company-info"] = "Missing company name"
    if PAY_TO_APPLY.search(desc):
        reasons["pay-to-apply"] = "Posting asks candidate to pay a fee or send money"
    desc_stripped = desc.strip()
    if len(desc_stripped) < 80 or VAGUE.search(desc):
        reasons["vague-description"] = "Description is too short (< 80 chars) or uses vague income claims"
    if is_duplicate or _attr(job, "duplicate_of_job_id", None) is not None:
        reasons["duplicate-posting"] = "Cross-source duplicate posting"
    if "whatsapp" in desc.lower() and "telegram" in desc.lower():
        reasons["suspicious-contact"] = "Requests off-platform contact via WhatsApp and Telegram"

    min_v = _parse_salary_amount(_attr(job, "salary_min", None))
    max_v = _parse_salary_amount(_attr(job, "salary_max", None))
    currency = str(_attr(job, "salary_currency", "") or "").upper().strip()
    period = str(_attr(job, "pay_period", None) or _attr(job, "salary_period", None) or "").lower().strip()
    hourly = period in ("hour", "hourly", "hr", "hrs", "/hr", "per hour") or "hour" in period or "/hr" in period
    if max_v is not None and (
        (hourly and max_v > MAX_PLAUSIBLE_HOURLY_RATE)
        or (not hourly and max_v > MAX_PLAUSIBLE_ANNUAL_SALARY)
        or (not hourly and min_v is not None and min_v > 0 and max_v < MIN_PLAUSIBLE_ANNUAL_SALARY)
    ):
        reasons["unrealistic-salary"] = "Salary range outside plausible bounds"
    elif currency in ("USD", "$", "US DOLLARS", "DOLLAR", "US$") and any(
        term in location.lower() for term in MIDDLE_EAST_LOCATION_TERMS
    ):
        reasons["unrealistic-salary"] = "USD-denominated salary listed for a Middle-East location"

    if not location.strip():
        reasons["missing-location"] = "Missing job location"

    posted_dt = _to_utc_datetime(_attr(job, "posted_at", None))
    expires_dt = _to_utc_datetime(_attr(job, "expires_at", None))
    posted_known_old = posted_dt is not None and (now_dt - posted_dt).days > STALE_AFTER_DAYS
    if (
        (expires_dt is not None and expires_dt < now_dt)
        or posted_known_old
        or EXPIRED_PHRASES.search(f"{title}\n{desc}")
    ):
        reasons["expired-posting"] = "Posting has expired or is older than 30 days"

    reposted = False
    if history is not None:
        norm_co = _normalize_company_name(company) or company.strip().lower()
        urls: dict[str, datetime] = {}
        for item in history:
            item_status = str(_attr(item, "status", "added") if isinstance(item, Mapping) else getattr(item, "status", "added") or "").strip()
            if item_status != "added":
                continue
            item_url = str(_attr(item, "url", "") or "").strip()
            item_co = _normalize_company_name(_attr(item, "company", None) or _attr(item, "company_name", ""))
            item_title = str(_attr(item, "title", None) or _attr(item, "role_title", "") or "")
            item_dt = _to_utc_datetime(_attr(item, "first_seen_at", None) or _attr(item, "posted_at", None))
            if not item_url or item_dt is None:
                continue
            if norm_co and item_co and item_co != norm_co:
                continue
            if title.strip() and not (item_title.lower() == title.strip().lower() or _role_fuzzy_match(title, item_title)):
                continue
            if item_url not in urls or item_dt < urls[item_url]:
                urls[item_url] = item_dt
        if len(urls) >= 2:
            dates = sorted(urls.values())
            # 90-day sliding window: any 2 distinct URLs appearing within window days.
            if any((dates[i + 1] - dates[i]).days <= DEFAULT_REPOST_WINDOW_DAYS for i in range(len(dates) - 1)):
                reposted = True
                reasons["repost-spam"] = "Role re-listed across distinct URLs within 90 days"

    if reposted and (posted_dt is None or posted_known_old):
        reasons["ghost-job"] = "Same role re-listed across URLs with stale or missing posting date"

    if desc_stripped:
        lowered_desc = desc_stripped.lower()
        matched_bp = [p for p in GENERIC_BOILERPLATE_PHRASES if p in lowered_desc]
        if (
            len(matched_bp) / len(GENERIC_BOILERPLATE_PHRASES) >= GENERIC_BOILERPLATE_RATIO
            or (len(desc_stripped) < MIN_DESCRIPTION_CHARS and len(matched_bp) >= 1)
        ):
            reasons["boilerplate-description"] = f"Description uses {len(matched_bp)} generic boilerplate phrase(s)"

    req_spons = _attr(profile, "requires_sponsorship", None) if profile is not None else None
    spons_waived = (
        req_spons is False
        or (isinstance(req_spons, str) and req_spons.strip().lower() in ("false", "no", "0", "n"))
    )
    if not spons_waived:
        spons_text = f"{desc}\n{title}".lower()
        for pattern, reason in SPONSORSHIP_PATTERNS:
            if re.search(pattern, spons_text):
                reasons["visa-mismatch"] = reason
                break

    source = str(_attr(job, "source", "") or _attr(job, "source_plugin", "") or "").lower()
    url = str(_attr(job, "url", "") or _attr(job, "apply_url", "") or "").lower()
    is_trusted_source = any(ts in source or ts in url for ts in TRUSTED_JOB_SOURCES)

    signals = [s for s in CANONICAL_QUALITY_SIGNALS if s in reasons]
    # V2 trusted-source exemption: missing company alone on a verified board with a full JD.
    if is_trusted_source and signals == ["no-company-info"] and len(desc_stripped) >= MIN_DESCRIPTION_CHARS:
        signals = []
        reasons.pop("no-company-info", None)
    score = min(100, len(signals) * SCORE_PER_SIGNAL)
    if scam_override:
        status = "clean"
    elif "expired-posting" in signals:
        status = "expired"
    elif (
        score >= 60
        or "pay-to-apply" in signals
        or "ghost-job" in signals
        or "suspicious-contact" in signals
    ):
        status = "flagged"
    elif signals:
        status = "warning"
    else:
        status = "clean"

    return {
        "signals": signals,
        "score": score,
        "quality_status": status,
        "reasons": reasons,
    }


def scam_signals_for(
    title: str,
    company: str,
    description: str,
    location: str,
    salary_max: Any = None,
    is_duplicate: bool = False,
    *,
    salary_min: Any = None,
    salary_currency: str | None = None,
    pay_period: str | None = None,
    posted_at: Any = None,
    expires_at: Any = None,
    profile: Any = None,
    history: Iterable[Any] | None = None,
) -> tuple[list[str], int]:
    """Backwards-compatible quality scoring helper returning ``(signals, score)``."""
    result = assess_job_quality(
        {
            "title": title,
            "company": company,
            "description": description,
            "location": location,
            "salary_min": salary_min,
            "salary_max": salary_max,
            "salary_currency": salary_currency,
            "pay_period": pay_period,
            "posted_at": posted_at,
            "expires_at": expires_at,
        },
        profile=profile,
        history=history,
        is_duplicate=is_duplicate,
    )
    return result["signals"], result["score"]

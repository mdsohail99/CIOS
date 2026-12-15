"""Job quality & posting legitimacy intelligence engine (V2 parity).

Replaces ``scam.py`` with the full V2 ``posting_legitimacy.py`` signal matrix
mapped strictly onto the 12 canonical lowercase kebab-case signals and 4
quality statuses (``clean | warning | flagged | expired``). Pure, deterministic,
zero-LLM, Unicode-safe, and dependency-free.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Any

# ============================================================================
# Canonical signal & status taxonomy (lowercase kebab-case ONLY)
# ============================================================================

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
QUALITY_STATUSES: frozenset[str] = frozenset({"clean", "warning", "flagged", "expired"})
SCORE_PER_SIGNAL = 15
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
_CONFIDENCE_BY_SIGNAL_COUNT: dict[int, float] = {1: 0.5, 2: 0.7, 3: 0.85}

# ============================================================================
# Role title fuzzy token matcher (ported from V2 posting_legitimacy.py)
# ============================================================================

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
    "software", "engineer", "developer", "manager", "architect",
    "analyst", "designer", "consultant", "specialist",
    "platform", "systems", "services",
    "backend", "frontend", "full", "stack", "fullstack",
    "product",
})

_MTS_PREFIX = re.compile(r"\bmember\s+of\s+technical\s+staff\b")
JACCARD_MIN_OVERLAP = 0.6
MIN_SHARED_TOKENS = 2


def _normalize_title(value: Any) -> str:
    text = str(value if value is not None else "").lower()
    text = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def role_tokens(role: str | None) -> list[str]:
    """Convert a role title into content tokens for fuzzy repost matching."""
    text = _normalize_title(role)
    text = re.sub(r"\b([a-z0-9]{1,3})/([a-z0-9]{1,3})\b", r"\1\2", text)
    text = _MTS_PREFIX.sub(" engineer ", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return [
        w
        for w in text.split()
        if (len(w) > 3 or w in SHORT_SPECIALTY) and w not in ROLE_STOPWORDS
    ]


def _extract_seniorities(title: Any) -> set[str]:
    text = _normalize_title(title)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return {w for w in text.split() if w in SENIORITY_TOKENS}


def role_fuzzy_match(a: str | None, b: str | None) -> bool:
    """Decide whether two role titles represent the same opening."""
    text_a = str(a if a is not None else "").strip().lower()
    text_b = str(b if b is not None else "").strip().lower()
    if text_a and text_a == text_b:
        return True

    sen_a = _extract_seniorities(a)
    sen_b = _extract_seniorities(b)
    if sen_a and sen_b:
        if not (sen_a & sen_b):
            return False
    elif sen_a or sen_b:
        lone = sen_a or sen_b
        if any(s in SUB_BASELINE_SENIORITY for s in lone):
            return False

    words_a = list(set(role_tokens(a)))
    words_b = list(set(role_tokens(b)))
    if not words_a or not words_b:
        return False

    set_b = set(words_b)
    overlap = [w for w in words_a if w in set_b]
    if len(overlap) < MIN_SHARED_TOKENS:
        return False
    if not any(w not in BASELINE_TOKENS for w in overlap):
        return False

    smaller, larger = (words_a, words_b) if len(words_a) <= len(words_b) else (words_b, words_a)
    if len(larger) > len(smaller) and len(overlap) == len(smaller):
        smaller_set = set(smaller)
        extra_tokens = [w for w in larger if w not in smaller_set]
        if any(w not in BASELINE_TOKENS for w in extra_tokens):
            return False

    union = len(set(words_a + words_b))
    return len(overlap) / union >= JACCARD_MIN_OVERLAP


# ============================================================================
# Date helpers (UTC-safe normalization)
# ============================================================================

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATE_FORMATS = ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y")


def parse_date(value: Any) -> date | None:
    """Parse date, datetime, ISO-8601 string, or common date variant to ``date``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    m = _ISO_DATE_RE.match(text[:10])
    if m and (len(text) == 10 or text[10] in ("T", "t", " ")):
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _to_utc_datetime(value: Any) -> datetime | None:
    """Normalize datetime / date / ISO string to UTC-aware ``datetime``."""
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
        d = parse_date(text)
        return datetime(d.year, d.month, d.day, tzinfo=UTC) if d is not None else None


# ============================================================================
# Company-name normalization & repost detection
# ============================================================================

LEGAL_SUFFIXES = (
    "incorporated", "inc", "corporation", "corp", "company", "co",
    "limited", "ltd", "llc", "llp", "lp", "plc",
)

GENERIC_DESCRIPTORS = (
    "group", "holdings", "technologies", "technology", "solutions",
    "canada", "international",
)

DEFAULT_REPOST_WINDOW_DAYS = 90
STALE_AFTER_DAYS = 30


def normalize_company_name(name: Any) -> str:
    """Lowercase, strip punctuation/parentheticals, legal suffixes & trailing descriptor."""
    key = re.sub(r"\([^)]*\)", " ", str(name if name is not None else "").lower())
    key = key.replace("&", " and ")
    key = re.sub(r"[^a-z0-9 ]", " ", key)
    key = re.sub(r"\s+", " ", key).strip()

    changed = True
    while changed:
        changed = False
        for suffix in LEGAL_SUFFIXES:
            pattern = re.compile(rf"\s{re.escape(suffix)}$")
            if pattern.search(key):
                key = pattern.sub("", key).strip()
                changed = True

    for word in GENERIC_DESCRIPTORS:
        pattern = re.compile(rf"\s{re.escape(word)}$")
        if pattern.search(key):
            key = pattern.sub("", key).strip()
            break

    return key


def _attr(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _company_key(row: Mapping[str, Any]) -> str:
    stored = str(row.get("normCompany") or "").strip()
    raw = str(row.get("company") or "").strip()
    return stored or normalize_company_name(raw) or raw.lower()


def _expand_job(job: Any) -> Iterable[dict[str, Any]]:
    if isinstance(job, Mapping):
        title = job.get("title") or job.get("role_title") or ""
        company = job.get("company_name") or job.get("company") or ""
        status = job.get("status")
        date_value = job.get("first_seen_at")
        if date_value is None:
            date_value = job.get("posted_at")
        url_value = job.get("url")
        if url_value is None:
            url_value = job.get("source_urls")
        norm_company = job.get("normCompany")
    else:
        # ORM Job instance support
        title = getattr(job, "title", "") or ""
        company = getattr(job, "company", "") or ""
        status = getattr(job, "status", "added")
        date_value = (
            getattr(job, "first_seen_at", None)
            or getattr(job, "posted_at", None)
            or getattr(job, "fetched_at", None)
            or getattr(job, "created_at", None)
        )
        url_value = getattr(job, "url", "")
        norm_company = getattr(job, "normCompany", None)

    urls = url_value if isinstance(url_value, list) else [url_value]
    for u in urls:
        yield {
            "title": title,
            "company": company,
            "url": u,
            "date_value": date_value,
            "status": status,
            "normCompany": norm_company,
        }


def _valid_repost_row(row: dict[str, Any]) -> bool:
    status = str(row.get("status") or "").strip()
    url = str(row.get("url") or "").strip()
    company = str(row.get("company") or "").strip()
    title = str(row.get("title") or "").strip()
    if status != "added" or not url or not company or not title:
        return False
    parsed = parse_date(row.get("date_value"))
    if parsed is None:
        return False
    row["date"] = parsed
    return True


def _build_repost_cluster(cluster_rows: list[dict[str, Any]], window_days: int) -> dict[str, Any] | None:
    by_url: dict[str, dict[str, Any]] = {}
    for row in cluster_rows:
        url = str(row["url"])
        if url not in by_url or row["date"] < by_url[url]["date"]:
            by_url[url] = row
    deduped = list(by_url.values())
    if len(deduped) < 2:
        return None

    sorted_rows = sorted(deduped, key=lambda r: r["date"])
    first = sorted_rows[0]
    last = sorted_rows[-1]
    span = (last["date"] - first["date"]).days
    if span > window_days:
        return None

    appearances = [
        {"url": r["url"], "date": r["date"].isoformat(), "title": r["title"]}
        for r in sorted_rows
    ]
    seen_titles: list[str] = []
    for a in appearances:
        if a["title"] not in seen_titles:
            seen_titles.append(a["title"])
    return {
        "company_name": cluster_rows[0]["company"],
        "norm_company": _company_key(cluster_rows[0]),
        "titles": seen_titles,
        "urls": [a["url"] for a in appearances],
        "first_seen_range": f"{first['date'].isoformat()}..{last['date'].isoformat()}",
        "repost_count": len(appearances),
        "verdict": "repost",
        "reason": (
            f"Role re-listed {len(appearances)} time(s) across {span} days "
            f"within a {window_days}-day window"
        ),
        "days_span": span,
        "first_seen": first["date"].isoformat(),
        "last_seen": last["date"].isoformat(),
        "appearances": appearances,
    }


def _detect_reposts_in_group(rows: list[dict[str, Any]], window_days: int) -> list[dict[str, Any]]:
    title_groups: list[list[dict[str, Any]]] = []
    used: set[int] = set()
    for i, row in enumerate(rows):
        if i in used:
            continue
        group = [row]
        used.add(i)
        for j, other in enumerate(rows):
            if j in used:
                continue
            if str(row["title"]).lower() == str(other["title"]).lower() or role_fuzzy_match(
                row["title"], other["title"]
            ):
                group.append(other)
                used.add(j)
        title_groups.append(group)

    results: list[dict[str, Any]] = []
    for group in title_groups:
        if len(group) < 2:
            continue
        sorted_rows = sorted(group, key=lambda r: r["date"])
        cluster: list[dict[str, Any]] = []
        for row in sorted_rows:
            if not cluster:
                cluster = [row]
                continue
            span = (row["date"] - cluster[0]["date"]).days
            if span <= window_days:
                cluster.append(row)
            else:
                if len(cluster) >= 2:
                    built = _build_repost_cluster(cluster, window_days)
                    if built:
                        results.append(built)
                cluster = [c for c in cluster if (row["date"] - c["date"]).days <= window_days]
                cluster.append(row)
        if len(cluster) >= 2:
            built = _build_repost_cluster(cluster, window_days)
            if built:
                results.append(built)
    return results


def detect_reposts(
    jobs: Iterable[Any] | None,
    window_days: int = DEFAULT_REPOST_WINDOW_DAYS,
) -> list[dict[str, Any]]:
    """Detect repost clusters: same company+role across 2+ distinct URLs within ``window_days``."""
    if jobs is None:
        return []

    valid: list[dict[str, Any]] = []
    for job in jobs:
        if not isinstance(job, Mapping) and not hasattr(job, "title"):
            continue
        for row in _expand_job(job):
            if _valid_repost_row(row):
                valid.append(row)
    if len(valid) < 2:
        return []

    by_company: dict[str, list[dict[str, Any]]] = {}
    for row in valid:
        by_company.setdefault(_company_key(row), []).append(row)

    clusters: list[dict[str, Any]] = []
    for group_rows in by_company.values():
        if len(group_rows) < 2:
            continue
        clusters.extend(_detect_reposts_in_group(group_rows, window_days))

    clusters.sort(key=lambda c: c["last_seen"], reverse=True)
    return clusters


# ============================================================================
# Detectors: Scam, Boilerplate, Salary, Expiry, Sponsorship
# ============================================================================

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


def _is_middle_east_location(location: Any) -> bool:
    loc = str(location if location is not None else "").lower()
    return any(term in loc for term in MIDDLE_EAST_LOCATION_TERMS)


def _unrealistic_salary_reason(job: Any) -> str | None:
    min_v = _parse_salary_amount(_attr(job, "salary_min", None))
    max_v = _parse_salary_amount(_attr(job, "salary_max", None))
    currency = str(_attr(job, "salary_currency", "") or "").upper().strip()
    period = str(
        _attr(job, "pay_period", None)
        or _attr(job, "salary_period", None)
        or _attr(job, "salary_unit", None)
        or ""
    ).lower().strip()
    hourly = period in ("hour", "hourly", "hr", "hrs", "/hr", "per hour", "hourly rate") or "hour" in period or "/hr" in period

    if max_v is not None:
        if hourly and max_v > MAX_PLAUSIBLE_HOURLY_RATE:
            return f"Hourly rate of {max_v:g} exceeds ${MAX_PLAUSIBLE_HOURLY_RATE}/hr"
        if not hourly and max_v > MAX_PLAUSIBLE_ANNUAL_SALARY:
            return f"Annual salary max of {max_v:g} exceeds ${MAX_PLAUSIBLE_ANNUAL_SALARY:,}"
        if not hourly and min_v is not None and min_v > 0 and max_v < MIN_PLAUSIBLE_ANNUAL_SALARY:
            return f"Annual salary max of {max_v:g} is below ${MIN_PLAUSIBLE_ANNUAL_SALARY}"

    location = _attr(job, "location", "")
    if currency in ("USD", "$", "US DOLLARS", "DOLLAR", "US$") and _is_middle_east_location(location):
        return "USD-denominated salary listed for a Middle-East location"
    return None


def _sponsorship_disabled(profile: Any) -> bool:
    if profile is None:
        return False
    value = _attr(profile, "requires_sponsorship", None)
    if value is None:
        return False
    if isinstance(value, bool):
        return value is False
    if isinstance(value, str):
        return value.strip().lower() in ("false", "no", "0", "n")
    return not bool(value)


def classify_sponsorship(job: Any, profile: Any = None) -> dict[str, str]:
    """Detect no-sponsorship blockers unless ``profile.requires_sponsorship`` is False."""
    if _sponsorship_disabled(profile):
        return {}
    if job is None:
        return {}
    parts = [
        str(_attr(job, key, "") or "")
        for key in ("description", "title", "employment_notes", "notes")
        if _attr(job, key, None)
    ]
    text = "\n".join(parts).lower()
    for pattern, reason in SPONSORSHIP_PATTERNS:
        if re.search(pattern, text):
            return {"visa-mismatch": reason}
    return {}


def _matching_repost_cluster(
    job_title: str,
    job_company: str,
    clusters: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not clusters:
        return None
    norm_co = normalize_company_name(job_company) or job_company.strip().lower()
    for cluster in clusters:
        if norm_co and cluster.get("norm_company") and cluster["norm_company"] != norm_co:
            continue
        if job_title.strip():
            if any(
                t.lower() == job_title.strip().lower() or role_fuzzy_match(job_title, t)
                for t in cluster.get("titles", [])
            ):
                return cluster
        elif not job_company.strip():
            return cluster
    return None


# ============================================================================
# Public assessment & backwards-compatible scam_signals_for
# ============================================================================

def assess_job_quality(
    job: Any,
    *,
    profile: Any = None,
    history: Iterable[Any] | None = None,
    is_duplicate: bool = False,
    now: datetime | date | str | None = None,
) -> dict[str, Any]:
    """Evaluate all 12 canonical job-quality signals, score (0..100), status, and reasons."""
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

    sal_reason = _unrealistic_salary_reason(job)
    if sal_reason:
        reasons["unrealistic-salary"] = sal_reason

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
        clusters = detect_reposts(history, DEFAULT_REPOST_WINDOW_DAYS)
        matched_cluster = _matching_repost_cluster(title, company, clusters)
        if matched_cluster is not None:
            reposted = True
            reasons["repost-spam"] = str(matched_cluster["reason"])

    if reposted and (posted_dt is None or posted_known_old):
        reasons["ghost-job"] = "Same role re-listed across URLs with stale or missing posting date"

    if desc_stripped:
        lowered_desc = desc_stripped.lower()
        matched_bp = [p for p in GENERIC_BOILERPLATE_PHRASES if p in lowered_desc]
        if (
            len(matched_bp) / len(GENERIC_BOILERPLATE_PHRASES) >= GENERIC_BOILERPLATE_RATIO
            or (len(desc_stripped) < MIN_DESCRIPTION_CHARS and len(matched_bp) >= 1)
        ):
            reasons["boilerplate-description"] = (
                f"Description uses {len(matched_bp)} generic boilerplate phrase(s)"
            )

    reasons.update(classify_sponsorship(job, profile))

    source = str(_attr(job, "source", "") or _attr(job, "source_plugin", "") or "").lower()
    url = str(_attr(job, "url", "") or _attr(job, "apply_url", "") or "").lower()
    is_trusted_source = any(ts in source or ts in url for ts in TRUSTED_JOB_SOURCES)

    signals = [sig for sig in CANONICAL_QUALITY_SIGNALS if sig in reasons]
    # V2 trusted-source exemption: a missing company field alone on a verified ATS board
    # (Greenhouse/Lever/Ashby/LinkedIn/etc.) with a substantive description is not suspicious.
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

    if not signals and not desc_stripped and posted_dt is None:
        confidence = 0.1
    elif not signals:
        confidence = 0.9
    else:
        confidence = _CONFIDENCE_BY_SIGNAL_COUNT.get(min(len(signals), 3), 0.85)

    return {
        "signals": signals,
        "score": score,
        "quality_status": status,
        "confidence": confidence,
        "reasons": reasons,
    }


def scam_signals_for(
    title: str,
    company: str,
    description: str,
    location: str,
    salary_max: Any = None,
    *,
    salary_min: Any = None,
    salary_currency: str | None = None,
    pay_period: str | None = None,
    posted_at: Any = None,
    expires_at: Any = None,
    is_duplicate: bool = False,
    profile: Any = None,
    history: Iterable[Any] | None = None,
) -> tuple[list[str], int]:
    """Backwards-compatible wrapper returning ``(signals, score)``."""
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

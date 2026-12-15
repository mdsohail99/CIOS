"""Extract work mode, employment type, and numeric salary signals from job text.

Currency honesty invariant: this module NEVER invents or defaults
``salary_currency``. If a listing does not state a currency, ``salary_currency``
remains ``None``.
"""
from __future__ import annotations

import re
from typing import Any


def detect_work_mode(title: str = "", description: str = "", location: str = "") -> str:
    """Detect work mode (``remote`` | ``hybrid`` | ``onsite``) from listing text."""
    text = f"{title} {description}".lower()
    loc = (location or "").lower()

    remote_markers = (
        r"\bremote\b", r"\bwork from home\b", r"\bwfh\b", r"\bfully remote\b",
        r"\b100% remote\b", r"\bremote-first\b", r"\bremote role\b",
        r"\bwork remotely\b", r"\banywhere\b", r"\bdistributed team\b",
    )
    hybrid_markers = (
        r"\bhybrid\b", r"\bflexible(?: work| schedule)?\b", r"\bhybrid role\b",
        r"\bon-site/remote\b", r"\bmix of remote\b", r"\bpartial remote\b",
    )
    onsite_markers = (
        r"\bonsite\b", r"\bon site\b", r"\bin office\b", r"\boffice-based\b",
        r"\bwork from office\b", r"\bin person\b",
    )

    for marker in remote_markers:
        if re.search(marker, text):
            return "remote"
    for marker in hybrid_markers:
        if re.search(marker, text):
            return "hybrid"

    if re.search(r"\bremote\b", loc) or "work from home" in loc or loc.strip() == "remote":
        return "remote"
    if "hybrid" in loc or "flexible" in loc:
        return "hybrid"
    for marker in onsite_markers:
        if re.search(marker, text):
            return "onsite"

    return "onsite"


def detect_employment_type(title: str = "", description: str = "") -> str:
    """Detect employment type: full-time | part-time | contract | internship | temporary."""
    text = f"{title} {description}".lower()
    if re.search(r"\bintern(?:ship)?\b|\bgraduate program\b|\btrainee\b", text):
        return "internship"
    if re.search(r"\bfreelance\b|\bcontract(?:ual)?\b|\b6[- ]?month\b|\b12[- ]?month\b", text):
        return "contract"
    if re.search(r"\bpart[- ]?time\b|\bfewer hours\b", text):
        return "part-time"
    if re.search(r"\btemporary\b|\bseasonal\b|\bcasual\b|\btemp\b", text):
        return "temporary"
    return "full-time"


_ANNUAL_SUFFIX_RE = re.compile(
    r"^\s*(?:per\s+year|per\s+annum|annually|/yr|/year|/annum)\b", re.IGNORECASE
)
_NON_ANNUAL_SUFFIX_RE = re.compile(
    r"^\s*(?:per\s+(?:hour|month|week|day)|hourly|monthly|weekly|daily|/(?:hr|hour|mo|month|wk|week|day))\b",
    re.IGNORECASE,
)


def _detect_salary_with_period(
    title: str = "", description: str = ""
) -> tuple[int | None, int | None, str | None]:
    """Extract numeric salary range ``(min, max, pay_period)`` without inventing currency."""
    if not description:
        return None, None, None
    text = description
    patterns = (
        (r"[₹\s]*(\d[\d,.]*)\s*LPA\s*(?:-|to|–)\s*[₹\s]*(\d[\d,.]*)\s*LPA", "lpa"),
        (r"[₹\s]*(\d[\d,.]*)\s*(?:-|to|–)\s*(\d[\d,.]*)\s*LPA", "lpa"),
        (
            r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*([kK])?\s*(?:-|to|–)\s*\$?\s?(\d[\d,]*(?:\.\d+)?)\s*([kK])?",
            "dollar",
        ),
        (r"(\d[\d,]*)\s*(?:k|K)\s*(?:-|to|–)\s*(\d[\d,]*)\s*(?:k|K)", "k"),
        (r"(\d[\d,]*)\s*(?:-|to|–)\s*(\d[\d,]*)\s*(?:per year|per annum|annually|/yr|/year|/annum)", "num"),
    )

    for pattern, kind in patterns:
        m = re.search(pattern, text, re.IGNORECASE)
        if not m:
            continue
        try:
            period: str | None = None
            if kind == "dollar":
                lo_base = float(m.group(1).replace(",", ""))
                lo_k = bool(m.group(2))
                hi_base = float(m.group(3).replace(",", ""))
                hi_k = bool(m.group(4))
                lo = lo_base * 1000 if (lo_k or (hi_k and lo_base <= hi_base)) and lo_base < 1000 else lo_base
                hi = hi_base * 1000 if hi_k and hi_base < 1000 else hi_base
                trailing = text[m.end() : m.end() + 25]
                if (
                    lo_k
                    or hi_k
                    or _ANNUAL_SUFFIX_RE.search(trailing)
                    or (not _NON_ANNUAL_SUFFIX_RE.search(trailing) and int(lo) >= 20_000)
                ):
                    period = "year"
            else:
                lo = float(m.group(1).replace(",", ""))
                hi = float(m.group(2).replace(",", ""))
                period = "year"
                if kind == "lpa":
                    lo *= 100_000
                    hi *= 100_000
                elif kind == "k":
                    if lo < 1000:
                        lo *= 1000
                    if hi < 1000:
                        hi *= 1000
            lo_i, hi_i = int(lo), int(hi)
            if hi_i > 0 and lo_i > 0 and hi_i >= lo_i and hi_i < 10_000_000:
                return lo_i, hi_i, period
        except (ValueError, TypeError):
            continue
    return None, None, None


def detect_salary(title: str = "", description: str = "") -> tuple[int | None, int | None]:
    """Extract numeric salary range ``(min, max)`` from description text without inventing currency."""
    lo, hi, _period = _detect_salary_with_period(title, description)
    return lo, hi


def enrich_job_fields(job: dict[str, Any]) -> dict[str, Any]:
    """Fill work_mode, employment_type/job_type, and numeric salary on a job dict.

    Sets ``pay_period = "year"`` when an annual salary range is extracted and
    ``pay_period`` is unset. Never invents or overwrites ``salary_currency``.
    """
    title = str(job.get("title") or "")
    description = str(job.get("description") or "")
    location = str(job.get("location") or "")

    if not job.get("work_mode"):
        mode = detect_work_mode(title, description, location)
        job["work_mode"] = mode
        if mode == "remote":
            job["remote"] = True

    if not job.get("employment_type"):
        emp_type = str(job.get("job_type") or "") or detect_employment_type(title, description)
        job["employment_type"] = emp_type
        if not job.get("job_type"):
            job["job_type"] = emp_type

    if job.get("salary_min") is None or job.get("salary_max") is None:
        lo, hi, period = _detect_salary_with_period(title, description)
        if lo is not None and job.get("salary_min") is None:
            job["salary_min"] = lo
        if hi is not None and job.get("salary_max") is None:
            job["salary_max"] = hi
        if lo is not None and hi is not None:
            job["salary_range"] = f"{lo}-{hi}"
            if period and not job.get("pay_period"):
                job["pay_period"] = period

    return job

"""Salary insights from live jobs in the DB (pay_period aware).

Location-agnostic: the role and location are always caller-supplied
(from the job being viewed or the user's query) — never a hardcoded
default location. An insight is only "reliable" when at least
``MIN_RELIABLE_JOBS`` live listings with disclosed salary back it;
below that the numbers are None and the caller must say so instead
of showing an invented range.

Currency: an insight's currency is the currency of the listings in
its cohort (the most common one when a cohort mixes currencies) —
never assumed. When the cohort is empty the caller passes the
viewing user's currency as the fallback, so the stored row always
has a currency but never invents one for the numbers (which are
null then anyway). Pay conversion uses the user's hours per week
(default 40): an hourly rate annualises at hours*52, never at one
country's standard working week.
"""
from __future__ import annotations

import re
import statistics
from collections import Counter
from datetime import UTC, datetime

# Minimum live listings with disclosed salary for a publishable
# median/range. Below this, salary_insight() returns nulls.
MIN_RELIABLE_JOBS = 3

_STOPWORDS = {"and", "or", "the", "a", "an", "of", "for", "in", "on", "with", "senior", "junior", "lead"}


def _to_yearly(value, pay_period: str | None, hours_per_week: int = 40) -> float | None:
    """Annualise one pay figure. Hourly pay uses the user's working
    week (hours_per_week * 52); a day is one of 260 working days a
    year (5 days * 52 weeks), independent of hours per week."""
    if value is None:
        return None
    v = float(value)
    return {"hour": v * hours_per_week * 52, "day": v * 260, "week": v * 52,
            "month": v * 12, "year": v}.get(pay_period or "year", v)


def title_tokens(title: str) -> list[str]:
    """Significant words of a job title, for cohort matching.

    Short words and stopwords are dropped so "Software Engineer"
    matches "Software Engineer" and "Senior Software Engineer" but
    not every job that merely mentions "engineer" in passing. The
    caller decides how many tokens must match; this only tokenises.
    """
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return [w for w in words if len(w) >= 3 and w not in _STOPWORDS]


def salary_insight(role: str, location: str, jobs: list[dict], *,
                   currency: str | None = None, hours_per_week: int = 40) -> dict:
    """Compute an insight from live job dicts (salary_min/max +
    pay_period + salary_currency keys). ``sample_size`` is the number
    of LIVE LISTINGS with salary data — the number the UI quotes as
    its basis — not the count of salary endpoints.

    ``currency`` is the fallback for an empty cohort (the viewing
    user's currency); with contributing jobs the insight's currency
    is the most common currency among them. ``hours_per_week`` is
    the user's working week for hourly -> yearly conversion."""
    yearly: list[float] = []
    contributing_jobs = 0
    contributing_currencies: list[str] = []
    for job in jobs:
        values = [_to_yearly(job.get(key), job.get("pay_period"), hours_per_week)
                  for key in ("salary_min", "salary_max")]
        yearly_values = [v for v in values if v]
        if yearly_values:
            contributing_jobs += 1
            yearly.extend(yearly_values)
            if job.get("salary_currency"):
                contributing_currencies.append(job["salary_currency"])
    insight_currency = (Counter(contributing_currencies).most_common(1)[0][0]
                        if contributing_currencies else currency)
    reliable = contributing_jobs >= MIN_RELIABLE_JOBS
    if not reliable:
        return {"role": role, "location": location, "salary_currency": insight_currency,
                "salary_min": None, "salary_median": None, "salary_max": None,
                "pay_period": "year", "sample_size": contributing_jobs,
                "job_count": contributing_jobs, "salary_value_count": len(yearly),
                "reliable": False,
                "note": (f"Not enough jobs for a reliable salary insight — "
                         f"only {contributing_jobs} job{'s' if contributing_jobs != 1 else ''} with salary data "
                         f"for this role in this location (need {MIN_RELIABLE_JOBS}).")}
    return {"role": role, "location": location, "salary_currency": insight_currency,
            "salary_min": min(yearly), "salary_median": statistics.median(yearly),
            "salary_max": max(yearly), "pay_period": "year",
            "sample_size": contributing_jobs, "job_count": contributing_jobs,
            "salary_value_count": len(yearly), "reliable": True,
            "note": f"Based on {contributing_jobs} job{'s' if contributing_jobs != 1 else ''} with salary data."}


def store_salary_insight(db, insight: dict):
    """Upsert one SalaryInsight row per (role, location) so repeated
    views refresh the numbers instead of piling up stale rows. Even
    an unreliable insight is stored (with nulls) so the stored row
    never claims more than the live data supports. The row's currency
    comes from the insight; when the insight has none (empty cohort
    with no caller fallback) the existing row's currency is kept, and
    a brand-new row with no currency at all is refused rather than
    stored under an assumed currency."""
    from ....models.models import SalaryInsight

    row = (db.query(SalaryInsight)
           .filter(SalaryInsight.role == insight["role"],
                   SalaryInsight.location == insight["location"]).first())
    now = datetime.now(UTC)
    if row is None:
        import uuid

        row = SalaryInsight(id=str(uuid.uuid4()), role=insight["role"],
                            location=insight["location"])
        db.add(row)
    currency = insight.get("salary_currency") or row.salary_currency
    if not currency:
        raise ValueError("Cannot store a salary insight with no currency: "
                         "pass the cohort's currency or the viewing user's currency")
    row.salary_currency = currency
    row.salary_min = insight.get("salary_min")
    row.salary_median = insight.get("salary_median")
    row.salary_max = insight.get("salary_max")
    row.pay_period = insight.get("pay_period", "year")
    row.sample_size = int(insight.get("sample_size") or 0)
    row.observed_at = now
    db.commit()
    db.refresh(row)
    return row

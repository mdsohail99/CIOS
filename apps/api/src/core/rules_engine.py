"""Deterministic 2-pass hard automation rule engine (core, shared across plugins).

Lives in ``src/core/`` so ``core/apply.py``, ``plugins/applications``, and
``plugins/jobs`` can all evaluate user rules without cross-plugin imports.
Strictly server-side and deterministic — never bypassed by LLM prompts.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.orm import Session

from ..models.models import AutomationRule

RULE_TYPES: tuple[str, ...] = (
    "block_company",
    "block_keyword",
    "require_keyword",
    "min_salary",
    "auto_approve_company",
)

PassStage = Literal["listing", "detail"]


@dataclass
class RuleEvaluation:
    """Outcome of evaluating automation rules against a job."""

    blocked: bool = False
    blocked_reasons: list[str] = field(default_factory=list)
    auto_approved: bool = False
    matched_rule_ids: list[str] = field(default_factory=list)


def parse_min_salary(raw: Any) -> float | None:
    """Parse a non-negative finite number for ``min_salary`` rules, else None."""
    if isinstance(raw, bool) or raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text:
        return None
    try:
        val = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val < 0:
        return None
    return val


def _job_attr(job: Any, name: str, default: Any = None) -> Any:
    if isinstance(job, dict):
        return job.get(name, default)
    return getattr(job, name, default)


def _numeric_salary(job: Any, *, hours_per_week: float = 40) -> float | None:
    salary_max = _job_attr(job, "salary_max")
    salary_min = _job_attr(job, "salary_min")
    chosen = salary_max if salary_max is not None else salary_min
    if chosen is None:
        return None
    val = parse_min_salary(chosen)
    if val is None:
        return None
    period = str(_job_attr(job, "pay_period") or "").strip().lower()
    try:
        hpw_raw = 40.0 if isinstance(hours_per_week, bool) else float(hours_per_week)
    except (TypeError, ValueError):
        hpw_raw = 40.0
    hpw = hpw_raw if math.isfinite(hpw_raw) and hpw_raw > 0 else 40.0
    if period in ("hour", "hourly"):
        annual = val * hpw * 52.0
    elif period in ("day", "daily"):
        annual = val * 260.0
    elif period in ("week", "weekly"):
        annual = val * 52.0
    elif period in ("month", "monthly"):
        annual = val * 12.0
    else:
        annual = val
    return annual if math.isfinite(annual) else None


def _convert_salary_currency(
    amount: float,
    job_currency: str | None,
    user_currency: str | None,
    fx_rates: Any,
) -> float | None:
    user_ccy = str(user_currency or "").strip().upper()
    job_ccy = str(job_currency or "").strip().upper()
    if not user_ccy or job_ccy == user_ccy:
        return amount if math.isfinite(amount) else None
    if not job_ccy:
        # User currency is set, listing has no stated currency: skip raw comparison
        # rather than assuming the listing matches the user's currency.
        return None
    if fx_rates is None:
        return None
    if isinstance(fx_rates, dict):
        norm = {
            str(k).strip().upper(): float(v)
            for k, v in fx_rates.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and float(v) > 0
        }
        if user_ccy not in norm and job_ccy in norm:
            norm[user_ccy] = 1.0
        from_rate = norm.get(job_ccy)
        to_rate = norm.get(user_ccy)
        if from_rate is None or to_rate is None:
            return None
        converted = amount / from_rate * to_rate
        return converted if math.isfinite(converted) else None
    from .fx import convert

    fx_converted = convert(amount, job_ccy, user_ccy, fx_rates)
    return fx_converted if fx_converted is not None and math.isfinite(fx_converted) else None


def evaluate_rules(
    job: Any,
    rules: Iterable[AutomationRule],
    *,
    pass_stage: PassStage = "detail",
    user_currency: str | None = None,
    fx_rates: dict[str, float] | Any | None = None,
    hours_per_week: float = 40,
) -> RuleEvaluation:
    """Evaluate enabled user rules against ``job`` in two deterministic passes.

    - Pass 1 (``listing``): ``block_company`` (company), ``block_keyword`` (title),
      ``min_salary`` (annualized & FX-converted salary_max/salary_min),
      ``auto_approve_company`` (company).
    - Pass 2 (``detail``): Pass 1 + ``block_keyword`` & ``require_keyword`` over
      ``f"{job.title} {job.description}"``. All enabled ``require_keyword`` rules
      must match.
    """
    company_lower = str(_job_attr(job, "company", "") or "").lower()
    title_lower = str(_job_attr(job, "title", "") or "").lower()
    description_lower = str(_job_attr(job, "description", "") or "").lower()
    combined_lower = f"{title_lower} {description_lower}"
    annual_salary = _numeric_salary(job, hours_per_week=hours_per_week)
    salary_val = (
        _convert_salary_currency(
            annual_salary,
            _job_attr(job, "salary_currency"),
            user_currency,
            fx_rates,
        )
        if annual_salary is not None
        else None
    )
    has_salary = bool(_job_attr(job, "salary_disclosed", False)) or annual_salary is not None

    blocked_reasons: list[str] = []
    matched_rule_ids: list[str] = []
    matched_seen: set[str] = set()
    auto_approved = False

    def _record_match(rule_id: str) -> None:
        if rule_id and rule_id not in matched_seen:
            matched_seen.add(rule_id)
            matched_rule_ids.append(rule_id)

    for rule in rules:
        if not getattr(rule, "enabled", True):
            continue
        rule_id = str(getattr(rule, "id", "") or "")
        rule_name = str(getattr(rule, "name", "") or "").strip() or rule_id
        rule_type = str(getattr(rule, "rule_type", "") or "").strip()
        raw_value = str(getattr(rule, "value", "") or "").strip()
        if not raw_value:
            continue
        val_lower = raw_value.lower()

        if rule_type == "block_company":
            if val_lower in company_lower:
                blocked_reasons.append(f"Blocked company '{raw_value}' (rule: {rule_name})")
                _record_match(rule_id)
        elif rule_type == "auto_approve_company":
            if val_lower in company_lower:
                auto_approved = True
                _record_match(rule_id)
        elif rule_type == "min_salary":
            threshold = parse_min_salary(raw_value)
            if threshold is not None and has_salary and salary_val is not None and salary_val < threshold:
                blocked_reasons.append(
                    f"Salary {salary_val:g} below minimum {threshold:g} (rule: {rule_name})"
                )
                _record_match(rule_id)
        elif rule_type == "block_keyword":
            haystack = title_lower if pass_stage == "listing" else combined_lower
            if val_lower in haystack:
                blocked_reasons.append(f"Blocked keyword '{raw_value}' (rule: {rule_name})")
                _record_match(rule_id)
        elif rule_type == "require_keyword" and pass_stage == "detail" and val_lower not in combined_lower:
            blocked_reasons.append(f"Missing required keyword '{raw_value}' (rule: {rule_name})")
            _record_match(rule_id)

    return RuleEvaluation(
        blocked=bool(blocked_reasons),
        blocked_reasons=blocked_reasons,
        auto_approved=auto_approved,
        matched_rule_ids=matched_rule_ids,
    )


class RuleEngine:
    """Object wrapper around :func:`evaluate_rules` for two-pass callers."""

    def __init__(
        self,
        rules: Iterable[AutomationRule],
        *,
        user_currency: str | None = None,
        fx_rates: dict[str, float] | Any | None = None,
        hours_per_week: float = 40,
    ) -> None:
        self._rules = list(rules)
        self._user_currency = user_currency
        self._fx_rates = fx_rates
        self._hours_per_week = hours_per_week

    def evaluate_listing(self, job: Any) -> RuleEvaluation:
        return evaluate_rules(
            job,
            self._rules,
            pass_stage="listing",
            user_currency=self._user_currency,
            fx_rates=self._fx_rates,
            hours_per_week=self._hours_per_week,
        )

    def evaluate_detail(self, job: Any) -> RuleEvaluation:
        return evaluate_rules(
            job,
            self._rules,
            pass_stage="detail",
            user_currency=self._user_currency,
            fx_rates=self._fx_rates,
            hours_per_week=self._hours_per_week,
        )


def load_user_rules(
    db: Session,
    user_id: str,
    profile_id: str | None = None,
) -> list[AutomationRule]:
    """Load enabled automation rules scoped to ``user_id`` and global/active ``profile_id``."""
    q = db.query(AutomationRule).filter(
        AutomationRule.user_id == str(user_id),
        AutomationRule.enabled.is_(True),
    )
    if profile_id is not None:
        q = q.filter(
            (AutomationRule.profile_id == str(profile_id))
            | (AutomationRule.profile_id.is_(None))
        )
    else:
        q = q.filter(AutomationRule.profile_id.is_(None))
    return q.order_by(AutomationRule.created_at.asc(), AutomationRule.id.asc()).all()

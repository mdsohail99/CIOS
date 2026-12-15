"""Live job search over ingested jobs (docs/api/openapi.yaml: searchJobs).

Shared by the Jobs router and the agent runner so the agent's "Find
jobs" runs the exact same search — same profile rules, same 5-part match
scores — as the Jobs tab. Searches the DB of ingested (scraped / API)
jobs, never dev seed data.

Profile rules are enforced server-side BY DEFAULT: onlyDisclosed /
salary floor / minMatch come from the stored profile/settings, and
caller-supplied filters can only narrow, never widen them. Cursor
pagination (limit 1-100, default 20). Every listing returns its source
and fetched date (Job.fetchedAt).
"""
from __future__ import annotations

import base64
import importlib
import inspect
import json
import sys
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from rapidfuzz import fuzz
from sqlalchemy import exists, literal
from sqlalchemy.orm import Session

from ....core.fx import FxRates, FxUnavailable, convert, get_rates
from ....core.paths import repo_root
from ....core.profiles import get_active_master_resume, get_active_profile, list_profiles_for_user
from ....core.rules_engine import evaluate_rules, load_user_rules
from ....core.security import get_user_settings
from ....core.user_prefs import effective_currency
from ....models.models import ConfigEntry, Job, JobSkill, Profile, Resume, Skill
from ....schemas import ApplyStrategyOut, JobOut, JobPage, Pagination
from ....serializers import job_to_out
from ....services.matching import (
    detect_language,
    extract_skills_from_text,
    match_score,
    score_job_5part,
)
from .job_quality import assess_job_quality, normalize_company_name
from .strategy import compute_apply_strategy


def _salary_note(skipped_unavailable: bool, skipped_unpriced: bool,
                 user_currency: str) -> str | None:
    """Honest note for a search that left out jobs it could not price.

    Returns None when nothing was left out. The note says which jobs
    were left out and why — never a silent exclusion."""
    if skipped_unavailable:
        return ("Some salaries couldn't be compared against your salary filter — "
                "live exchange rates were unavailable — so only salaries already "
                f"in {user_currency} were compared.")
    if skipped_unpriced:
        return ("Some salaries are in currencies with no published exchange rate, "
                "so they couldn't be compared against your salary filter and "
                "were left out.")
    return None


class _SalaryFx:
    """Lazy FX conversion for one search's salary filter.

    Rates are fetched only when a job's currency actually differs
    from the user's — a same-currency search never touches the
    network. ``skipped_unavailable`` / ``skipped_unpriced`` record
    jobs the filter could not price, so the caller can say so
    instead of silently dropping them.
    """

    def __init__(self, user_currency: str) -> None:
        self.user_currency = (user_currency or "").strip().upper() or "USD"
        self._rates: FxRates | None = None
        self._rates_tried = False  # True once fetched (success or failure): do not refetch
        self.skipped_unavailable = False
        self.skipped_unpriced = False

    def _ensure_rates(self) -> FxRates | None:
        if not self._rates_tried:
            self._rates_tried = True
            try:
                self._rates = get_rates(self.user_currency)
            except FxUnavailable:
                self._rates = None
        return self._rates

    def amount_in_user_currency(self, amount: float, currency: str | None) -> float | None:
        """``amount`` in the user's currency, or None when it cannot
        be priced (unknown currency, unconvertible pair, or no live
        rates). Same-currency amounts are exact, no fetch needed."""
        norm_ccy = (currency or "").strip().upper() or None
        if norm_ccy is None:
            self.skipped_unpriced = True
            return None
        if norm_ccy == self.user_currency:
            return float(amount)
        rates = self._ensure_rates()
        if rates is None:
            self.skipped_unavailable = True
            return None
        converted = convert(amount, norm_ccy, self.user_currency, rates)
        if converted is None:
            self.skipped_unpriced = True
        return converted

    def meets_floor(self, job, floor: float) -> bool:
        """Whether the job's advertised range reaches the floor, in
        the user's currency. A job that cannot be priced does not
        meet the floor (it is left out, with a note)."""
        if job.salary_max is None:
            return False
        converted = self.amount_in_user_currency(float(job.salary_max), job.salary_currency)
        return converted is not None and converted >= floor

    def meets_cap(self, job, cap: float) -> bool:
        """Whether the job's advertised range tops out at or below
        the cap, in the user's currency. Unpriceable jobs are left
        out, with a note."""
        if job.salary_max is None:
            return False
        converted = self.amount_in_user_currency(float(job.salary_max), job.salary_currency)
        return converted is not None and converted <= cap

    def note(self) -> str | None:
        return _salary_note(self.skipped_unavailable, self.skipped_unpriced,
                            self.user_currency)


def cursor_encode(offset: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset}).encode()).decode()


def cursor_decode(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        return int(json.loads(base64.urlsafe_b64decode(cursor).decode())["o"])
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc


def parse_posted(value: str | None, name: str) -> datetime | None:
    """Accept an ISO date (2026-11-01) or datetime; naive values are UTC."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid {name}: expected ISO date/datetime") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def user_skills(db: Session, user) -> list[str]:
    master = get_active_master_resume(db, user.id)
    if not master:
        return []
    content = master.content or {}
    skills = content.get("skills") or []
    if isinstance(skills, list):
        return [str(s) for s in skills]
    return []


def _user_skills_for_profile(
    db: Session,
    user_id: str,
    profile: Profile | None,
    profiles: list[Profile],
) -> list[str]:
    """Fetch active master resume skills in 1 SQL query (avoids redundant profile lookups)."""
    uid = str(user_id)
    pid = profile.id if profile is not None else None
    is_primary = not profiles or (pid is not None and profiles[0].id == pid)
    q = db.query(Resume).filter(Resume.user_id == uid, Resume.kind == "master")
    if pid is not None and is_primary:
        master = (
            q.filter((Resume.profile_id == pid) | (Resume.profile_id.is_(None)))
            .order_by(Resume.profile_id.is_(None).asc(), Resume.version.desc(), Resume.created_at.desc())
            .first()
        )
    elif pid is not None:
        master = (
            q.filter(Resume.profile_id == pid)
            .order_by(Resume.version.desc(), Resume.created_at.desc())
            .first()
        )
    else:
        master = (
            q.filter(Resume.profile_id.is_(None))
            .order_by(Resume.version.desc(), Resume.created_at.desc())
            .first()
        )
    if not master:
        return []
    content = master.content or {}
    skills = content.get("skills") or []
    return [str(s) for s in skills] if isinstance(skills, list) else []


def job_required_skills(db: Session, job_id: str) -> list[str]:
    return [r[0] for r in db.query(Skill.name).join(JobSkill, JobSkill.skill_id == Skill.id)
            .filter(JobSkill.job_id == job_id).all()]


def _batch_job_skills(db: Session, job_ids: list[str]) -> dict[str, list[str]]:
    """Batch-load {job_id: [skill_name, ...]} in one query (chunked safely for SQLite)."""
    skills_by_job: dict[str, list[str]] = {}
    if not job_ids:
        return skills_by_job
    for start in range(0, len(job_ids), 500):
        chunk = job_ids[start:start + 500]
        rows = (
            db.query(JobSkill.job_id, Skill.name)
            .join(Skill, JobSkill.skill_id == Skill.id)
            .filter(JobSkill.job_id.in_(chunk))
            .all()
        )
        for jid, sname in rows:
            skills_by_job.setdefault(jid, []).append(sname)
    return skills_by_job


def skill_gap_and_coverage(
    job: Any,
    required_skills: list[str],
    candidate_skills: list[str],
) -> tuple[list[str], float | None]:
    """Return ``(missing_skills, evidence_coverage_pct)`` for strategy evaluation."""
    effective_req = (
        list(required_skills)
        if required_skills
        else extract_skills_from_text(
            f"{getattr(job, 'title', '') or ''} {getattr(job, 'description', '') or ''}"
        )
    )
    if not effective_req:
        return [], None
    pct, _matched, missing = match_score(effective_req, candidate_skills)
    return missing, float(pct)


def _load_search_geo() -> Any | None:
    """Lazily import ``cios_search.plugins.sdk.geo`` for radiusKm filtering."""
    try:
        return importlib.import_module("cios_search.plugins.sdk.geo")
    except ImportError:
        search_dir = repo_root() / "services" / "search"
        if (search_dir / "cios_search").is_dir():
            search_path = str(search_dir)
            if search_path not in sys.path:
                sys.path.append(search_path)
            try:
                return importlib.import_module("cios_search.plugins.sdk.geo")
            except ImportError:
                return None
        return None


def _matches_location_with_radius(
    geo: Any | None,
    intent_location: str,
    intent_parsed: Any | None,
    job_location: str | None,
    radius_km: float | None,
) -> bool:
    if (
        radius_km is not None
        and geo is not None
        and intent_parsed is not None
        and getattr(intent_parsed, "city", None) is not None
    ):
        job_parsed = geo.parse_location(job_location or "")
        if getattr(job_parsed, "city", None) is not None:
            dist = geo._haversine_km(
                intent_parsed.city.lat,
                intent_parsed.city.lon,
                job_parsed.city.lat,
                job_parsed.city.lon,
            )
            return dist <= radius_km
    return _fuzzy_text_match(intent_location, job_location)


def _fuzzy_text_match(needle: str, *haystacks: str | None, threshold: float = 74.0) -> bool:
    """Case-insensitive substring + rapidfuzz typo-tolerant match."""
    q_norm = (needle or "").strip().lower()
    if not q_norm:
        return True
    for h in haystacks:
        h_norm = (h or "").strip().lower()
        if not h_norm:
            continue
        if q_norm in h_norm:
            return True
        if len(q_norm) >= 4:
            if fuzz.token_set_ratio(q_norm, h_norm) >= threshold:
                return True
            if len(q_norm) >= 5 and fuzz.partial_ratio(q_norm, h_norm) >= threshold:
                return True
    return False


def _serialize_job_out(
    job: Job,
    *,
    required_skills: list[str],
    match_score_val: int,
    match_reasons: list[str],
    match_breakdown: dict[str, int | None],
    language: str,
    quality: dict[str, Any],
    strategy: dict[str, Any] | None,
    sig_params: Any,
    saved: bool = False,
) -> JobOut:
    """Call serializers.job_to_out safely without triggering extra N+1 queries."""
    kwargs: dict[str, Any] = {
        "match_score": match_score_val,
        "match_reasons": match_reasons,
    }
    if "required_skills" in sig_params:
        kwargs["required_skills"] = required_skills
    if "match_breakdown" in sig_params:
        kwargs["match_breakdown"] = match_breakdown
    if "language" in sig_params:
        kwargs["language"] = language
    if "scam_signals" in sig_params:
        kwargs["scam_signals"] = quality["signals"]
    if "scam_score" in sig_params:
        kwargs["scam_score"] = quality["score"]
    if "quality_status" in sig_params:
        kwargs["quality_status"] = quality["quality_status"]
    if "strategy" in sig_params:
        kwargs["strategy"] = strategy
    if "saved" in sig_params:
        kwargs["saved"] = saved
    out = job_to_out(job, None, **kwargs)
    updates: dict[str, Any] = {}
    if "required_skills" not in sig_params:
        updates["requiredSkills"] = list(required_skills)
    if "match_breakdown" not in sig_params and hasattr(out, "matchBreakdown"):
        updates["matchBreakdown"] = match_breakdown
    if "language" not in sig_params and hasattr(out, "language"):
        updates["language"] = language
    if "scam_signals" not in sig_params:
        updates["scamSignals"] = list(quality["signals"])
    if "scam_score" not in sig_params:
        updates["scamScore"] = int(quality["score"])
    if "quality_status" not in sig_params and hasattr(out, "qualityStatus"):
        updates["qualityStatus"] = quality["quality_status"]
    if "strategy" not in sig_params and hasattr(out, "strategy") and strategy is not None:
        updates["strategy"] = ApplyStrategyOut(**strategy)
    if "saved" not in sig_params:
        updates["saved"] = bool(saved)
    if updates:
        out = out.model_copy(update=updates)
    return out


def search_jobs(db: Session, user, *, query: str | None = None,
                min_match: int | None = None, only_disclosed: bool | None = None,
                salary_min: float | None = None, salary_max: float | None = None,
                location: str | None = None, radius_km: float | None = None,
                job_type: str | None = None, industry: str | None = None,
                company: str | None = None, source: str | None = None,
                posted_after: str | None = None, posted_before: str | None = None,
                remote: bool | None = None, language: str | None = None,
                saved: bool | None = None,
                limit: int = 20, cursor: str | None = None) -> JobPage:
    if radius_km is not None and not location:
        raise HTTPException(status_code=422, detail="radiusKm requires a location")
    offset = cursor_decode(cursor)

    # Stored profile/settings rules apply BY DEFAULT; caller filters only narrow.
    user_id = str(user.id)
    settings = get_user_settings(db, user_id)
    profiles = list_profiles_for_user(db, user_id)
    profile = next((p for p in profiles if p.is_active), profiles[0] if profiles else None)

    effective_only_disclosed = (
        bool(settings.salary_must_be_disclosed)
        or bool(profile.salary_must_be_disclosed if profile else False)
        or bool(only_disclosed)
    )
    effective_salary_min = max(
        float(settings.salary_min or 0),
        float(profile.salary_min or 0) if profile else 0.0,
        float(salary_min or 0),
    ) or None
    effective_min_match = max(
        int(settings.min_match or 0),
        int(profile.min_match or 0) if profile and profile.min_match is not None else 0,
        int(min_match or 0),
    ) or None

    saved_flag = exists().where(
        ConfigEntry.user_id == user_id,
        ConfigEntry.plugin_id == "jobs",
        ConfigEntry.key == literal("saved:") + Job.id,
    )

    # Structured non-text predicates run in SQL; text/location/industry/company
    # are evaluated in Python with rapidfuzz so typo queries are never dropped.
    # The saved flag rides along as a correlated EXISTS to keep search at the
    # same query budget (no per-user saved lookup query, no per-job N+1).
    q = db.query(Job, saved_flag.label("is_saved")).filter(Job.is_active.is_(True))
    if effective_only_disclosed:
        q = q.filter(Job.salary_disclosed.is_(True))
    if job_type:
        q = q.filter(Job.job_type == job_type)
    if source:
        q = q.filter(Job.source == source)
    posted_after_dt = parse_posted(posted_after, "postedAfter")
    if posted_after_dt is not None:
        q = q.filter(Job.posted_at.isnot(None), Job.posted_at >= posted_after_dt)
    posted_before_dt = parse_posted(posted_before, "postedBefore")
    if posted_before_dt is not None:
        q = q.filter(Job.posted_at.isnot(None), Job.posted_at <= posted_before_dt)
    if remote is not None:
        q = q.filter(Job.remote.is_(remote))
    q = q.order_by(Job.posted_at.desc().nullslast(), Job.created_at.desc())

    job_rows = q.all()
    total_rows = [row[0] for row in job_rows]
    saved_ids = {row[0].id for row in job_rows if row[1]}
    skills = _user_skills_for_profile(db, user_id, profile, profiles)
    skills_by_job = _batch_job_skills(db, [j.id for j in total_rows])

    user_currency = effective_currency(settings.currency, settings.locale)
    salary_fx = (
        _SalaryFx(user_currency)
        if effective_salary_min is not None or salary_max is not None
        else None
    )
    lang_filter = language.strip().lower() if language and language.strip() else None
    geo_mod = _load_search_geo() if (radius_km is not None and location) else None
    intent_loc_parsed = geo_mod.parse_location(location) if geo_mod is not None else None

    matched_rows: list[tuple[Job, list[str], dict[str, Any], str]] = []
    for job in total_rows:
        if saved is not None and (job.id in saved_ids) is not saved:
            continue
        if query and not _fuzzy_text_match(query, job.title, job.company, job.description):
            continue
        if location and not _matches_location_with_radius(
            geo_mod, location, intent_loc_parsed, job.location, radius_km
        ):
            continue
        if industry and not _fuzzy_text_match(industry, job.industry):
            continue
        if company and not _fuzzy_text_match(company, job.company):
            continue

        job_lang = (
            getattr(job, "language", None)
            or detect_language(f"{job.title} {job.description}")
        ).strip().lower()
        if lang_filter and job_lang != lang_filter:
            continue

        if salary_fx is not None:
            if effective_salary_min is not None and not salary_fx.meets_floor(job, effective_salary_min):
                continue
            if salary_max is not None and not salary_fx.meets_cap(job, salary_max):
                continue

        req = skills_by_job.get(job.id, [])
        scored = score_job_5part(
            job=job,
            required_skills=req,
            user_skills=skills,
            profile=profile,
            settings=settings,
            user_currency=user_currency,
            fx_converter=salary_fx,
            search_query=query or "",
        )
        if effective_min_match is not None and scored["score"] < effective_min_match:
            continue
        matched_rows.append((job, req, scored, job_lang))

    sig_params = inspect.signature(job_to_out).parameters
    page_rows = matched_rows[offset:offset + limit]
    # Load enabled automation rules ONCE per search request (no N+1).
    active_rules = load_user_rules(db, user_id, profile_id=profile.id if profile else None)
    by_company: dict[str, list[Job]] = {}
    if len(total_rows) >= 2:
        for row in total_rows:
            co_key = normalize_company_name(row.company) or (row.company or "").strip().lower()
            if co_key:
                by_company.setdefault(co_key, []).append(row)

    page: list[JobOut] = []
    has_salary_rule = any(
        getattr(r, "enabled", True) and getattr(r, "rule_type", None) == "min_salary"
        for r in active_rules
    )
    hours_per_week = int(settings.hours_per_week or 40)
    rule_fx: _SalaryFx | None = (
        salary_fx if salary_fx is not None else (_SalaryFx(user_currency) if has_salary_rule else None)
    )
    for job, req, scored, job_lang in page_rows:
        co_key = normalize_company_name(job.company) or (job.company or "").strip().lower()
        co_rows = by_company.get(co_key)
        quality = assess_job_quality(
            job,
            profile=profile,
            history=co_rows if co_rows and len(co_rows) >= 2 else None,
            is_duplicate=bool(job.duplicate_of_job_id) or (
                "duplicate-posting" in (job.scam_signals or [])
            ),
        )
        rule_fx_rates = None
        if active_rules and has_salary_rule and rule_fx is not None:
            job_ccy = (job.salary_currency or "").strip().upper()
            if job_ccy and job_ccy != user_currency:
                rule_fx_rates = rule_fx._ensure_rates()
        rule_eval = (
            evaluate_rules(
                job,
                active_rules,
                pass_stage="detail",
                user_currency=user_currency,
                fx_rates=rule_fx_rates,
                hours_per_week=hours_per_week,
            )
            if active_rules
            else None
        )
        missing_skills, evidence_coverage = skill_gap_and_coverage(job, req, skills)
        strategy = compute_apply_strategy(
            scored["score"],
            rule_eval,
            scam_score=int(quality["score"]),
            scam_override=bool(job.scam_override),
            missing_skills=missing_skills,
            evidence_coverage=evidence_coverage,
        )
        page.append(
            _serialize_job_out(
                job,
                required_skills=req,
                match_score_val=scored["score"],
                match_reasons=scored["reasons"],
                match_breakdown=scored["breakdown"],
                language=job_lang,
                quality=quality,
                strategy=strategy,
                sig_params=sig_params,
                saved=job.id in saved_ids,
            )
        )
    nxt = cursor_encode(offset + limit) if offset + limit < len(matched_rows) else None
    return JobPage(
        items=page,
        pagination=Pagination(nextCursor=nxt, hasMore=nxt is not None),
        total=len(matched_rows),
        salaryNote=salary_fx.note() if salary_fx is not None else None,
    )


def inspect_job_quality(db: Session, user: Any, job: Job) -> dict[str, Any]:
    """Run full V2-parity posting legitimacy & scam analysis for one job with DB company history."""
    profile = get_active_profile(db, user.id)
    co_key = normalize_company_name(job.company) or (job.company or "").strip().lower()
    history: list[Job] = []
    if co_key:
        candidates = (
            db.query(Job)
            .filter(Job.company.ilike(f"%{job.company.strip()[:40]}%"))
            .limit(100)
            .all()
        )
        history = [
            c
            for c in candidates
            if (normalize_company_name(c.company) or (c.company or "").strip().lower()) == co_key
        ]
    return assess_job_quality(
        job,
        profile=profile,
        history=history if len(history) >= 2 else None,
        is_duplicate=bool(job.duplicate_of_job_id) or ("duplicate-posting" in (job.scam_signals or [])),
    )

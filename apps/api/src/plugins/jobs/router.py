"""Jobs router: search, get, save toggle, scam override.

Search (GET /api/v1/jobs) runs over ingested jobs in the DB — never dev
seed data. The query itself lives in services/job_search.py so the
agent runner uses the exact same search as the Jobs tab. Filters:
keyword, location, radius, job type, industry, salary range, salary
disclosed, posted date, company, match score, remote, source. Profile
rules are enforced server-side BY DEFAULT: onlyDisclosed / salary floor
/ minMatch come from the stored profile/settings, and caller-supplied
filters can only narrow, never widen them. Cursor pagination (limit
1-100, default 20). Every listing returns its source and fetched date
(Job.fetchedAt).
"""
from __future__ import annotations

import importlib
import inspect
import sys
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...core.adzuna_config import get_user_adzuna_credentials
from ...core.audit import write_audit
from ...core.database import get_db
from ...core.event_bus import publish
from ...core.paths import repo_root
from ...core.plugins import require_permission, require_plugin_enabled
from ...core.profiles import get_active_profile
from ...core.redaction import redact_text
from ...core.rules_engine import evaluate_rules, load_user_rules
from ...core.security import get_current_user, get_user_settings
from ...core.state_store import get_state_store
from ...core.user_prefs import DEFAULT_HOURS_PER_WEEK, effective_currency
from ...models.models import ConfigEntry, Job
from ...schemas import DigestOut, JobOut, JobPage, SalaryInsightOut
from ...serializers import job_to_out
from ...services.matching import detect_language, score_job_5part
from .services.digest import email_delivery_note, gmail_connected, list_digests, run_digest_for_user
from .services.job_quality import assess_job_quality, normalize_company_name
from .services.job_search import (
    job_required_skills,
    search_jobs,
    skill_gap_and_coverage,
    user_skills,
)
from .services.salary import salary_insight, store_salary_insight, title_tokens
from .services.strategy import compute_apply_strategy

router = APIRouter(tags=["Jobs"], dependencies=[Depends(require_plugin_enabled("jobs"))])


def _cohort_job_dicts(db: Session, role: str, location: str) -> list[dict]:
    """Live listings forming the insight cohort for (role, location):
    active, salary-disclosed, same location string, and a title
    containing every significant word of the role. Location-agnostic
    — the location is the caller's, never a default."""
    from sqlalchemy import func

    tokens = title_tokens(role)
    q = db.query(Job).filter(Job.is_active.is_(True), Job.salary_disclosed.is_(True),
                             Job.location == location)
    for token in tokens:
        q = q.filter(func.lower(Job.title).like(f"%{token}%"))
    return [{"salary_min": float(j.salary_min) if j.salary_min is not None else None,
             "salary_max": float(j.salary_max) if j.salary_max is not None else None,
             "salary_currency": j.salary_currency,
             "pay_period": j.pay_period} for j in q.all()]


def _compute_and_store_salary_insight(db: Session, role: str, location: str, user) -> SalaryInsightOut:
    """Compute from live DB jobs, store the row, return the API shape.

    The insight's currency is the cohort's own currency; the viewing
    user's currency is only the fallback for an empty cohort, and
    their hours per week drives hourly -> yearly conversion."""
    settings = get_user_settings(db, uuid.UUID(user.id))
    insight = salary_insight(role, location, _cohort_job_dicts(db, role, location),
                             currency=effective_currency(settings.currency, settings.locale),
                             hours_per_week=settings.hours_per_week or DEFAULT_HOURS_PER_WEEK)
    row = store_salary_insight(db, insight)
    return SalaryInsightOut(role=row.role, location=row.location, currency=row.salary_currency,
                            min=float(row.salary_min) if row.salary_min is not None else None,
                            median=float(row.salary_median) if row.salary_median is not None else None,
                            max=float(row.salary_max) if row.salary_max is not None else None,
                            payPeriod=row.pay_period or "year", sampleSize=int(row.sample_size),
                            jobCount=int(insight.get("job_count") or 0),
                            reliable=bool(insight.get("reliable")),
                            note=str(insight.get("note") or ""), observedAt=row.observed_at)


def _job_out_with_score(db: Session, user, job: Job) -> JobOut:
    """One job with its 5-part match score and quality assessment, computed
    identically to search_jobs so list and detail always agree."""
    req = job_required_skills(db, job.id)
    skills = user_skills(db, user)
    settings = get_user_settings(db, uuid.UUID(user.id))
    profile = get_active_profile(db, str(user.id))
    user_currency = effective_currency(settings.currency, settings.locale)
    job_lang = (
        getattr(job, "language", None)
        or detect_language(f"{job.title} {job.description}")
    ).strip().lower()
    scored = score_job_5part(
        job=job,
        required_skills=req,
        user_skills=skills,
        profile=profile,
        settings=settings,
        user_currency=user_currency,
    )
    co_key = normalize_company_name(job.company) or (job.company or "").strip().lower()
    co_rows: list[Job] = []
    if co_key:
        candidates = (
            db.query(Job)
            .filter(
                Job.is_active.is_(True),
                Job.company.ilike(f"%{job.company.strip()[:40]}%"),
            )
            .limit(100)
            .all()
        )
        co_rows = [
            row
            for row in candidates
            if (normalize_company_name(row.company) or (row.company or "").strip().lower()) == co_key
        ]
        if all(row.id != job.id for row in co_rows):
            co_rows.append(job)
    quality = assess_job_quality(
        job,
        profile=profile,
        history=co_rows if len(co_rows) >= 2 else None,
        is_duplicate=bool(job.duplicate_of_job_id)
        or ("duplicate-posting" in (job.scam_signals or [])),
    )
    active_rules = load_user_rules(db, str(user.id), profile_id=profile.id if profile else None)
    rule_fx_rates = None
    if active_rules and any(
        getattr(r, "enabled", True) and getattr(r, "rule_type", None) == "min_salary"
        for r in active_rules
    ):
        job_ccy = (job.salary_currency or "").strip().upper()
        if job_ccy and job_ccy != user_currency:
            from ...core.fx import FxUnavailable, get_rates

            try:
                rule_fx_rates = get_rates(user_currency)
            except FxUnavailable:
                rule_fx_rates = None
    rule_eval = (
        evaluate_rules(
            job,
            active_rules,
            pass_stage="detail",
            user_currency=user_currency,
            fx_rates=rule_fx_rates,
            hours_per_week=int(settings.hours_per_week or DEFAULT_HOURS_PER_WEEK),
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
    return job_to_out(
        job,
        db,
        match_score=scored["score"],
        match_reasons=scored["reasons"],
        required_skills=req,
        match_breakdown=scored["breakdown"],
        language=job_lang,
        scam_signals=quality["signals"],
        scam_score=quality["score"],
        quality_status=quality["quality_status"],
        strategy=strategy,
        saved=(
            db.query(ConfigEntry.id)
            .filter(
                ConfigEntry.user_id == str(user.id),
                ConfigEntry.plugin_id == "jobs",
                ConfigEntry.key == f"saved:{job.id}",
            )
            .first()
            is not None
        ),
    )


@router.get("/api/v1/jobs", response_model=JobPage)
def search_jobs_route(query: str | None = None, minMatch: int | None = Query(default=None, ge=0, le=100),
                      onlyDisclosed: bool | None = None, salaryMin: float | None = Query(default=None, ge=0),
                      salaryMax: float | None = Query(default=None, ge=0),
                      location: str | None = None, radiusKm: float | None = Query(default=None, ge=0),
                      jobType: str | None = None, industry: str | None = None, company: str | None = None,
                      source: str | None = None, postedAfter: str | None = None, postedBefore: str | None = None,
                      remote: bool | None = None, language: str | None = None,
                      saved: bool | None = None,
                      limit: int = Query(default=20, ge=1, le=100), cursor: str | None = None,
                      db: Session = Depends(get_db), user=Depends(get_current_user)):
    return search_jobs(db, user, query=query, min_match=minMatch, only_disclosed=onlyDisclosed,
                       salary_min=salaryMin, salary_max=salaryMax, location=location,
                       radius_km=radiusKm, job_type=jobType, industry=industry, company=company,
                       source=source, posted_after=postedAfter, posted_before=postedBefore,
                       remote=remote, language=language, saved=saved, limit=limit, cursor=cursor)


@router.get("/api/v1/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_out_with_score(db, user, job)


@router.get("/api/v1/jobs/{job_id}/salary-insight", response_model=SalaryInsightOut)
def get_job_salary_insight(job_id: uuid.UUID, db: Session = Depends(get_db),
                           user=Depends(get_current_user)):
    """Salary insight for the viewed job, computed from LIVE jobs in
    the DB (same location, same role words) and stored as a
    SalaryInsight row. When fewer than MIN_RELIABLE_JOBS listings
    back it, the salary fields are null and ``reliable`` is False —
    the UI shows the note instead of numbers."""
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _compute_and_store_salary_insight(db, job.title, job.location, user)


@router.get("/api/v1/salary-insights", response_model=SalaryInsightOut)
def get_salary_insights(role: str = Query(...), location: str = Query(...),
                        db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Generic insight for any (role, location) the user asks about —
    same live-data computation and storage as the per-job endpoint."""
    return _compute_and_store_salary_insight(db, role, location, user)


@router.post("/api/v1/jobs/{job_id}/save")
def toggle_save_job(job_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user),
                    _perm=Depends(require_permission("jobs", "jobs.write"))):
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    # Saved state is tracked via a saved_searches-independent flag on the
    # notification-free in-memory set persisted as a ConfigEntry in v1.
    row = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == "jobs",
                                       ConfigEntry.key == f"saved:{job_id}").first()
    saved = True
    if row:
        db.delete(row)
        saved = False
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id, plugin_id="jobs",
                           key=f"saved:{job_id}", value={"saved": True}, updated_by=f"user:{user.id}"))
    db.commit()
    # Publish-only in wave 1 (design §6.2): saving writes no audit row,
    # so no subscriber may invent one. The event is real and testable
    # for a future consumer.
    publish("job.saved", {"job_id": str(job_id), "user_id": user.id, "saved": saved, "db": db})
    return {"jobId": str(job_id), "saved": saved}


class ScamOverrideIn(BaseModel):
    override: bool
    reason: str | None = None


@router.post("/api/v1/jobs/{job_id}/scam-override", response_model=JobOut)
def set_scam_override(job_id: uuid.UUID, body: ScamOverrideIn, db: Session = Depends(get_db),
                      user=Depends(get_current_user),
                      _perm=Depends(require_permission("jobs", "jobs.write"))):
    job = db.query(Job).filter(Job.id == str(job_id)).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job.scam_override = body.override
    db.commit()
    write_audit(db, actor=f"user:{user.id}", action="job.scam_override", entity_type="job",
                entity_id=job.id, user_id=user.id,
                details={"override": body.override, **({"reason": body.reason} if body.reason else {})})
    db.commit()
    return _job_out_with_score(db, user, job)


# --- Daily digest (folded in from routers/digest.py; design §3.3) ---


@router.get("/api/v1/digest", response_model=DigestOut)
def get_digest(db: Session = Depends(get_db), user=Depends(get_current_user)):
    return DigestOut(digests=list_digests(db, user.id), emailConnected=gmail_connected(str(user.id)),
                     emailNote=email_delivery_note(str(user.id)))


@router.post("/api/v1/digest/run")
def run_digest_now(db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("jobs", "jobs.write"))):
    """Manual digest run for the current user. Email is attempted the
    same honest way as the scheduled run — emailSent stays False with
    a reason when Gmail cannot send."""
    return run_digest_for_user(db, user, force=True)


# --- Live job discovery (cios_search in-process) --------------------------

_REPO_ROOT = repo_root()
_SEARCH_SERVICE_DIR = _REPO_ROOT / "services" / "search"
_DEFAULT_DISCOVER_QUERY = "software developer"
_SEARCH_STATUS_STATE_KEY = "search:source_status"


class DiscoverJobsIn(BaseModel):
    query: str | None = None
    location: str | None = None
    company: str | None = None
    source: str | None = None
    sources: list[str] | None = None
    headedSources: list[str] | None = None
    remoteOnly: bool | None = None
    dryRun: bool | None = None


class DiscoverSourceTelemetryOut(BaseModel):
    source: str
    status: str
    fetched: int = 0
    ingestedNew: int = 0
    updated: int = 0
    skipped: int = 0
    blocked: str | None = None
    breaker: str | None = None
    error: str | None = None


class DiscoverJobsOut(BaseModel):
    ingestedNew: int
    updated: int
    skipped: int
    mergedDuplicates: int
    sourcesRun: list[str]
    sourceTelemetry: list[DiscoverSourceTelemetryOut] = Field(default_factory=list)
    errors: list[str]
    message: str


def _build_discover_message(ingested_new: int, updated: int, skipped: int,
                            sources_run: list[str], errors: list[str],
                            *, dry_run: bool = False,
                            telemetry: list[dict[str, Any]] | None = None) -> str:
    if dry_run:
        rows = telemetry or []
        if len(rows) == 1:
            row = rows[0]
            name = str(row.get("source") or "source")
            status = str(row.get("status") or "")
            fetched = int(row.get("fetched", 0) or 0)
            if status == "disabled":
                reason = row.get("error") or "not enabled"
                return f"{name}: {reason}"
            if status == "blocked":
                reason = row.get("blocked") or row.get("error") or "blocked by site"
                return f"Test blocked for {name}: {reason} (nothing saved)."
            if status == "error":
                reason = row.get("error") or "request failed"
                return f"Test failed for {name}: {reason} (nothing saved)."
            noun = "listing" if fetched == 1 else "listings"
            return f"Test passed for {name}: fetched {fetched} live {noun} (nothing saved — test mode)."
        total_fetched = sum(int(r.get("fetched", 0) or 0) for r in rows)
        noun = "listing" if total_fetched == 1 else "listings"
        return f"Test completed across {len(sources_run)} source{'s' if len(sources_run) != 1 else ''}: fetched {total_fetched} live {noun} (nothing saved — test mode)."
    source_count = len(sources_run)
    source_label = f"{source_count} source{'s' if source_count != 1 else ''}"
    if ingested_new or updated:
        parts: list[str] = []
        if ingested_new:
            parts.append(f"{ingested_new} new job{'s' if ingested_new != 1 else ''}")
        if updated:
            parts.append(f"{updated} updated")
        return f"Found {' and '.join(parts)} across {source_label}."
    if skipped:
        return f"Checked {source_label}; {skipped} matching job{'s' if skipped != 1 else ''} already in your feed."
    if errors:
        return (
            f"Checked {source_label}; no new jobs added "
            f"({len(errors)} source error{'s' if len(errors) != 1 else ''})."
        )
    return "No new jobs found for that search right now."


def _load_search_ingest() -> Any | None:
    """Import ``cios_search.ingest`` in-process without clobbering ``src``."""
    try:
        return importlib.import_module("cios_search.ingest")
    except ImportError:
        if (_SEARCH_SERVICE_DIR / "cios_search").is_dir():
            search_path = str(_SEARCH_SERVICE_DIR)
            if search_path not in sys.path:
                sys.path.append(search_path)
            try:
                return importlib.import_module("cios_search.ingest")
            except ImportError:
                return None
        return None


def _telemetry_from_sources(sources_map: dict[str, Any]) -> list[dict[str, Any]]:
    telemetry: list[dict[str, Any]] = []
    for name, info in sources_map.items():
        if name == "_totals" or not isinstance(info, dict):
            continue
        telemetry.append({
            "source": str(name),
            "status": str(info.get("status") or "unknown"),
            "fetched": int(info.get("fetched", 0) or 0),
            "ingestedNew": int(info.get("ingested_new", info.get("ingestedNew", 0)) or 0),
            "updated": int(info.get("updated", 0) or 0),
            "skipped": int(info.get("skipped", 0) or 0),
            "blocked": info.get("blocked"),
            "breaker": info.get("breaker"),
            "error": info.get("error"),
        })
    return telemetry


def _normalise_discover_summary(raw: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    raw_sources = raw.get("sources")
    sources_map: dict[str, Any] = raw_sources if isinstance(raw_sources, dict) else {}
    if "ingestedNew" in raw and "sourcesRun" in raw and "message" in raw:
        raw_telemetry = raw.get("sourceTelemetry")
        telemetry = (
            list(raw_telemetry)
            if isinstance(raw_telemetry, list)
            else _telemetry_from_sources(sources_map)
        )
        return {
            "ingestedNew": 0 if dry_run else int(raw.get("ingestedNew", 0) or 0),
            "updated": 0 if dry_run else int(raw.get("updated", 0) or 0),
            "skipped": int(raw.get("skipped", 0) or 0),
            "mergedDuplicates": int(raw.get("mergedDuplicates", 0) or 0),
            "sourcesRun": [str(s) for s in (raw.get("sourcesRun") or [])],
            "sourceTelemetry": telemetry,
            "errors": [str(e) for e in (raw.get("errors") or [])],
            "message": str(raw.get("message") or ""),
        }
    raw_totals = raw.get("totals")
    totals: dict[str, Any] = raw_totals if isinstance(raw_totals, dict) else {}
    sources_run = [str(name) for name in sources_map if name != "_totals"]
    telemetry = _telemetry_from_sources(sources_map)
    if dry_run:
        for row in telemetry:
            row["ingestedNew"] = 0
            row["updated"] = 0
    errors: list[str] = []
    if isinstance(raw.get("error"), str) and raw["error"].strip():
        errors.append(raw["error"].strip())
    for name in sources_run:
        info = sources_map.get(name)
        if isinstance(info, dict) and isinstance(info.get("error"), str) and info["error"].strip():
            errors.append(f"{name}: {info['error'].strip()}")
    ingested_new = 0 if dry_run else int(totals.get("ingested_new", 0) or 0)
    updated = 0 if dry_run else int(totals.get("updated", 0) or 0)
    skipped = int(totals.get("skipped", 0) or 0)
    merged_duplicates = int(totals.get("merged_duplicates", 0) or 0)
    message = _build_discover_message(
        ingested_new, updated, skipped, sources_run, errors,
        dry_run=dry_run, telemetry=telemetry,
    )
    return {
        "ingestedNew": ingested_new,
        "updated": updated,
        "skipped": skipped,
        "mergedDuplicates": merged_duplicates,
        "sourcesRun": sources_run,
        "sourceTelemetry": telemetry,
        "errors": errors,
        "message": message,
    }


def _call_discover_fn(run_fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Invoke ``run_fn(*args, **kwargs)`` forwarding only supported keyword args
    so monkeypatched test stubs with older signatures keep working."""
    try:
        sig = inspect.signature(run_fn)
    except (TypeError, ValueError):
        return run_fn(*args, **kwargs)
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    if accepts_var_kw:
        return run_fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
    return run_fn(*args, **filtered)


def _run_search_discover(
    db: Session,
    *,
    query: str,
    location: str,
    company: str = "",
    source: str | None,
    sources: list[str] | None = None,
    headed_sources: list[str] | None = None,
    remote_only: bool = False,
    dry_run: bool = False,
    adzuna_credentials: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Run live job discovery in-process via ``cios_search.ingest`` and
    record per-source status into ``StateStore``."""
    search_ingest = _load_search_ingest()
    run_fn = getattr(search_ingest, "run_discover_for_api", None) if search_ingest is not None else None
    if not callable(run_fn):
        return {
            "ingestedNew": 0, "updated": 0, "skipped": 0, "mergedDuplicates": 0,
            "sourcesRun": [], "sourceTelemetry": [],
            "errors": ["Job discovery service is not available."],
            "message": "Job discovery service is not available.",
        }
    store = get_state_store()
    try:
        raw = _call_discover_fn(
            run_fn,
            db,
            Job,
            query=query,
            location=location,
            company=company,
            source=source,
            sources=sources,
            headed_sources=headed_sources,
            remote_only=remote_only,
            state_store=store,
            dry_run=dry_run,
            adzuna_credentials=adzuna_credentials,
        )
    except Exception as exc:  # noqa: BLE001 — search provider/runner failure is reported honestly
        err_msg = redact_text(f"Job discovery failed: {exc}")
        if adzuna_credentials:
            for sec in (adzuna_credentials.get("app_id"), adzuna_credentials.get("api_key")):
                if sec:
                    err_msg = err_msg.replace(sec, "[REDACTED]")
        return {
            "ingestedNew": 0, "updated": 0, "skipped": 0, "mergedDuplicates": 0,
            "sourcesRun": [], "sourceTelemetry": [],
            "errors": [err_msg],
            "message": "Job discovery could not complete right now.",
        }
    if not isinstance(raw, dict):
        return {
            "ingestedNew": 0, "updated": 0, "skipped": 0, "mergedDuplicates": 0,
            "sourcesRun": [], "sourceTelemetry": [],
            "errors": ["Job discovery returned an unexpected response."],
            "message": "Job discovery returned an unexpected response.",
        }
    # Ensure StateStore holds per-source status even if a custom runner only returned ``sources``.
    # On dry_run tests, record live health/fetched telemetry with 0 ingested_new/updated
    # so the Sources UI reflects the test outcome without claiming jobs were persisted.
    raw_sources = raw.get("sources")
    if isinstance(raw_sources, dict):
        existing = store.get(_SEARCH_STATUS_STATE_KEY)
        merged: dict[str, dict[str, Any]] = (
            {str(k): dict(v) for k, v in existing.items() if isinstance(v, dict) and k != "_totals"}
            if isinstance(existing, dict) else {}
        )
        updated_state = False
        for name, entry in raw_sources.items():
            if name != "_totals" and isinstance(entry, dict):
                saved_entry = dict(entry)
                if dry_run:
                    saved_entry["ingested_new"] = 0
                    saved_entry["updated"] = 0
                merged[str(name)] = saved_entry
                updated_state = True
        if updated_state:
            store.set(_SEARCH_STATUS_STATE_KEY, merged)
    return _normalise_discover_summary(raw, dry_run=dry_run)


@router.post("/api/v1/jobs/discover", response_model=DiscoverJobsOut)
def discover_jobs(body: DiscoverJobsIn | None = None, db: Session = Depends(get_db),
                  user=Depends(get_current_user),
                  _perm=Depends(require_permission("jobs", "jobs.write"))):
    """Trigger live job discovery via ``cios_search.ingest``."""
    profile = get_active_profile(db, str(user.id))
    default_query = (
        str(profile.roles[0]).strip()
        if profile and isinstance(profile.roles, list) and profile.roles and str(profile.roles[0]).strip()
        else _DEFAULT_DISCOVER_QUERY
    )
    default_location = (
        str(profile.location[0]).strip()
        if profile and isinstance(profile.location, list) and profile.location and str(profile.location[0]).strip()
        else ""
    )
    query = (body.query or "").strip() if body and body.query else default_query
    location = (body.location or "").strip() if body and body.location is not None else default_location
    company = (body.company or "").strip() if body and body.company else ""
    source = (body.source or "").strip().lower() or None if body else None
    if body and body.sources is not None:
        cleaned_sources = list(dict.fromkeys(
            s.strip().lower() for s in body.sources if isinstance(s, str) and s.strip()
        ))
        sources_list: list[str] | None = cleaned_sources or None
    elif source:
        sources_list = [source]
    else:
        sources_list = None
    if body and body.headedSources is not None:
        cleaned_headed = list(dict.fromkeys(
            s.strip().lower() for s in body.headedSources if isinstance(s, str) and s.strip()
        ))
        headed_sources: list[str] | None = cleaned_headed or None
    else:
        headed_sources = None
    remote_only = bool(body.remoteOnly) if body and body.remoteOnly is not None else False
    dry_run = bool(body.dryRun) if body and body.dryRun is not None else False
    app_id, api_key, adzuna_country = get_user_adzuna_credentials(db, str(user.id))
    adzuna_credentials: dict[str, str | None] | None = (
        {"app_id": app_id, "api_key": api_key, "country": adzuna_country}
        if app_id and api_key
        else None
    )

    result = _call_discover_fn(
        _run_search_discover,
        db,
        query=query,
        location=location,
        company=company,
        source=source,
        sources=sources_list,
        headed_sources=headed_sources,
        remote_only=remote_only,
        dry_run=dry_run,
        adzuna_credentials=adzuna_credentials,
    )
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="jobs.discover_run",
        entity_type="jobs",
        entity_id="discover",
        user_id=user.id,
        details={
            "query": query,
            "location": location,
            "company": company,
            "source": source,
            "sources": sources_list,
            "headed_sources": headed_sources,
            "remote_only": remote_only,
            "dry_run": dry_run,
            "ingested_new": result["ingestedNew"],
            "updated": result["updated"],
            "skipped": result["skipped"],
            "merged_duplicates": result["mergedDuplicates"],
            "sources_run": result["sourcesRun"],
            "error_count": len(result["errors"]),
        },
    )
    db.commit()
    return DiscoverJobsOut(**result)

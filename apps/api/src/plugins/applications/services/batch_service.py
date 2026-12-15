"""Bounded search-to-apply batches (spec §4), processed one item at a time.

Review mode prepares only — the user presses Submit. Hybrid/Auto prepare and
then let the Browser Sub-Agent take the ADR-028 verified-submit path, so an
item only becomes ``applied`` through ``core.apply.submit_application`` (a
receipt-less prepare can never claim it). Pause/cancel is a StateStore flag
read BETWEEN items — a submit already in flight is never abandoned — and the
daily Auto/Hybrid cap stops a run hard with the remaining items still
``queued``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session, object_session

from ....core.apply import (
    READY_TO_SUBMIT,
    apply_to_job,
    cap_today_for_user,
    check_profile_rules,
    record_browser_outcome,
)
from ....core.llm import resolve_task_route
from ....core.observability import get_logger
from ....core.profiles import get_active_master_resume, get_active_profile
from ....core.redaction import redact_text
from ....core.rules_engine import evaluate_rules, load_user_rules
from ....core.state_store import get_state_store
from ....core.user_prefs import effective_currency
from ....models.models import (
    Application,
    ApplicationBatch,
    ApplicationBatchItem,
    CoverLetter,
    Job,
    Resume,
    Settings,
    TailoringArtifact,
    TailoringRun,
    User,
)
from ....services.matching import ats_score, canonical_skill, extract_skills_from_text, match_score
from ...agent import browser_store
from ...agent.service_loader import load_browser_worker
from ...agent.services.browser_agent import BrowserMission, BrowserSubAgent
from ...jobs.services.job_search import job_required_skills, user_skills

log = get_logger(__name__)

MODES = ("review", "hybrid", "auto")
AUTO_MODES = ("hybrid", "auto")
DEFAULT_MAX_ITEMS = 10
MAX_ITEMS = 100
_CONTROL_ACTIONS = ("pause", "resume", "cancel")
_ITEM_ACTIONS = ("approve", "skip", "retry")
_TERMINAL_STATUSES = ("completed", "cancelled", "failed")
# Every item state that means "this job was dealt with" (queued/cancelled do not).
_ITEM_DONE = frozenset(
    {"ready-to-submit", "pending-approval", "applied", "waiting-for-user", "expired",
     "submission-unknown", "failed"}
)
# A stop that is not the user's pause: the cap or a server-side block ended the run.
_STOP_CAP = "cap"
_STOP_CANCEL = "cancel"
_STOP_PAUSE = "pause"
# A batch run holds this lease for its whole life; renewing is unnecessary
# because a single runner is bounded by MAX_ITEMS browser steps, but the TTL
# is generous so a slow real ATS page never loses ownership mid-run.
_RUN_LEASE_SECONDS = 6 * 60 * 60


# -- scoping ---------------------------------------------------------------


def _scope_clauses(user) -> list[Any]:
    """The batch control plane is scoped by owner only.

    ``profile_id`` is a stored attribute (reporting), never a visibility
    filter: filtering on the *currently active* profile would make a batch
    that is still submitting invisible and uncancellable the moment a
    profile is created or switched.
    """
    return [ApplicationBatch.user_id == str(user.id)]


def _settings_row(db: Session, user) -> Settings | None:
    return db.query(Settings).filter(Settings.user_id == str(user.id)).first()


def _rule_settings(db: Session, user) -> Settings:
    """Stored Settings, else an unflushed default row (never persisted by a dry run)."""
    return _settings_row(db, user) or Settings(id=str(uuid.uuid4()), user_id=str(user.id))


def _auto_remaining(db: Session, user, settings: Settings) -> int:
    """Prepared applications still allowed today (the cap day is the user's)."""
    used = settings.auto_applied_today if settings.auto_applied_date == cap_today_for_user(
        db, str(user.id)) else 0
    return max(0, int(settings.auto_cap_per_day) - int(used or 0))


# -- preflight -------------------------------------------------------------


def _job_problems(db: Session, user, job: Job, settings: Settings, profile,
                  mode: str, *, active_rules: list[Any] | None = None) -> list[str]:
    """Rule violations for one job in ``mode`` — the same checker ``apply_to_job`` uses."""
    if mode not in AUTO_MODES:
        # Review prepares every job as pending-approval; only Auto/Hybrid gate on rule-matching.
        return []
    score, _matched, _missing = match_score(job_required_skills(db, job.id), user_skills(db, user))
    min_match = int(settings.min_match or 0) or None
    rules = (
        active_rules
        if active_rules is not None
        else load_user_rules(db, str(user.id), profile_id=profile.id if profile else None)
    )
    user_currency = effective_currency(settings.currency, settings.locale)
    fx_rates = None
    has_salary_rule = any(
        getattr(r, "enabled", True) and getattr(r, "rule_type", None) == "min_salary"
        for r in (rules or [])
    )
    job_ccy = (getattr(job, "salary_currency", None) or "").strip().upper() or None
    needs_fx = bool(
        job_ccy
        and job_ccy != user_currency
        and (has_salary_rule or (settings.salary_min is not None and getattr(job, "salary_disclosed", False)))
    )
    if needs_fx:
        from ....core.fx import FxUnavailable, get_rates

        try:
            fx_rates = get_rates(user_currency)
        except FxUnavailable:
            fx_rates = None
    floor_user_ccy = user_currency if (settings.salary_min is not None and getattr(job, "salary_disclosed", False) and getattr(job, "salary_max", None) is not None) else None
    problems = check_profile_rules(
        job,
        settings,
        profile,
        min_match=min_match,
        match_score=score,
        mode=mode,
        user_currency=floor_user_ccy,
        fx_rates=fx_rates,
    )
    if rules:
        rule_eval = evaluate_rules(
            job,
            rules,
            pass_stage="detail",
            user_currency=user_currency,
            fx_rates=fx_rates,
            hours_per_week=int(settings.hours_per_week or 40),
        )
        if rule_eval.blocked:
            problems.extend(rule_eval.blocked_reasons)
    return problems


def preflight(db: Session, *, user, mode: str, job_ids: list[str]) -> dict:
    """Dry-run a batch: profile facts plus per-job eligibility (creates nothing)."""
    if mode not in MODES:
        raise HTTPException(status_code=422, detail="Invalid mode")
    settings = _rule_settings(db, user)
    profile = get_active_profile(db, user.id)
    master = get_active_master_resume(db, user.id, profile_id=profile.id if profile else None)
    content = (master.content or {}) if master is not None else {}
    email = str(content.get("email") or "").strip()
    has_email = "@" in email
    checks: list[dict[str, Any]] = [
        {
            "key": "contact-email",
            "label": "Contact email",
            "ok": has_email,
            "detail": None if has_email else "Add a contact email to your master resume",
        },
    ]
    if mode in AUTO_MODES:
        approved = bool(master is not None and master.approved)
        checks.append(
            {
                "key": "approved-master-resume",
                "label": "Approved master resume",
                "ok": approved,
                "detail": None if approved else "Approve a master resume version first",
            }
        )
    route = resolve_task_route(db, user, task="tailoring")
    ai_ok = route.get("status") == "ok"
    checks.append(
        {
            "key": "ai-provider",
            "label": "AI provider for tailoring",
            "ok": ai_ok,
            "detail": None if ai_ok else str(
                route.get("blocked_reason") or "Connect an AI provider in Settings"),
        }
    )

    wanted = [str(j) for j in job_ids if str(j).strip()]
    jobs = {job.id: job for job in db.query(Job).filter(Job.id.in_(wanted)).all()} if wanted else {}
    active_rules = (
        load_user_rules(db, str(user.id), profile_id=profile.id if profile else None)
        if mode in AUTO_MODES
        else []
    )
    eligible = blocked = 0
    for job_id in wanted:
        job = jobs.get(job_id)
        if job is None:
            blocked += 1
            checks.append({"key": f"job:{job_id}", "label": "Unknown job", "ok": False,
                           "detail": "Job not found"})
            continue
        problems = _job_problems(db, user, job, settings, profile, mode, active_rules=active_rules)
        if problems:
            blocked += 1
        else:
            eligible += 1
        checks.append(
            {
                "key": f"job:{job.id}",
                "label": f"{job.title} — {job.company}",
                "ok": not problems,
                "detail": ", ".join(problems) or None,
            }
        )
    return {"ready": all(check["ok"] for check in checks), "eligible": eligible,
            "blocked": blocked, "checks": checks}


# -- create / read / control ----------------------------------------------


def create_batch(db: Session, *, user, mode: str, job_ids: list[str],
                 consent_confirmed: bool, max_items: int | None = None,
                 idempotency_key: str | None = None) -> ApplicationBatch:
    """Persist a bounded batch (queued, no work started yet)."""
    norm_key = (
        idempotency_key.strip()[:128]
        if isinstance(idempotency_key, str) and idempotency_key.strip()
        else None
    )
    if norm_key is not None:
        existing = (
            db.query(ApplicationBatch)
            .filter(
                ApplicationBatch.user_id == str(user.id),
                ApplicationBatch.idempotency_key == norm_key,
            )
            .first()
        )
        if existing is not None:
            return existing
    if mode not in MODES:
        raise HTTPException(status_code=422, detail="Invalid mode")
    # Consent gate: nothing is written when an Auto/Hybrid run was not confirmed.
    if mode in AUTO_MODES and not consent_confirmed:
        raise HTTPException(
            status_code=422,
            detail="Explicit submission consent is required for Hybrid/Auto batches",
        )
    settings = _settings_row(db, user)
    if mode in AUTO_MODES and settings is not None:
        if settings.auto_stopped:
            raise HTTPException(
                status_code=403,
                detail="Auto preparing stopped — resume it in Settings to continue",
            )
        if _auto_remaining(db, user, settings) <= 0:
            raise HTTPException(
                status_code=403, detail="Prepared-applications cap exceeded for today")

    limit = DEFAULT_MAX_ITEMS if max_items is None else int(max_items)
    if not 1 <= limit <= MAX_ITEMS:
        raise HTTPException(status_code=422, detail=f"maxItems must be 1..{MAX_ITEMS}")
    requested = list(dict.fromkeys(str(j) for j in job_ids if str(j).strip()))
    if not requested:
        raise HTTPException(status_code=422, detail="Select at least one job")
    # Validate before inserting: an item row's job_id FK would otherwise fail
    # at commit and surface as a 500 outside the declared contract. Validate
    # every id the caller sent, BEFORE the cap slices the list, so a bogus id
    # past the cap is a 404 rather than a silent drop.
    found = {row[0] for row in db.query(Job.id).filter(Job.id.in_(requested)).all()}
    if any(job_id not in found for job_id in requested):
        raise HTTPException(status_code=404, detail="Job not found")
    wanted = requested[:limit]

    profile = get_active_profile(db, user.id)
    batch = ApplicationBatch(
        id=str(uuid.uuid4()),
        user_id=str(user.id),
        profile_id=profile.id if profile is not None else None,
        mode=mode,
        status="queued",
        consent_confirmed=bool(consent_confirmed),
        max_items=limit,
        total=len(wanted),
        idempotency_key=norm_key,
    )
    db.add(batch)
    for job_id in wanted:
        db.add(
            ApplicationBatchItem(
                id=str(uuid.uuid4()), batch_id=batch.id, user_id=str(user.id),
                job_id=job_id, status="queued",
            )
        )
    db.commit()
    db.refresh(batch)
    return batch


def list_batches(db: Session, *, user) -> list[ApplicationBatch]:
    return (
        db.query(ApplicationBatch)
        .filter(*_scope_clauses(user))
        .order_by(ApplicationBatch.created_at.desc(), ApplicationBatch.id.desc())
        .all()
    )


def get_batch(db: Session, *, user, batch_id: str) -> ApplicationBatch:
    """The caller's batch; another user's batch is a 404, never a 403."""
    batch = (
        db.query(ApplicationBatch)
        .filter(ApplicationBatch.id == str(batch_id), *_scope_clauses(user))
        .first()
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found")
    return batch


def _control_key(batch_id: str) -> str:
    return f"batch:ctrl:{batch_id}"


def _run_lease(batch_id: str) -> str:
    return f"batch:run:{batch_id}"


def _runner_active(batch_id: str) -> bool:
    """True when a runner holds this batch's lease (probe-and-release)."""
    store = get_state_store()
    probe = str(uuid.uuid4())
    if store.acquire_lease(_run_lease(batch_id), probe, ttl_seconds=60):
        store.release_lease(_run_lease(batch_id), probe)
        return False
    return True


def _control_flag(batch_id: str) -> str | None:
    raw = get_state_store().get(_control_key(batch_id))
    return raw if raw in ("pause", _STOP_CANCEL) else None


def control_batch(db: Session, *, user, batch_id: str, action: str) -> ApplicationBatch:
    """Pause / resume / cancel. The flag is read by the runner between items."""
    if action not in _CONTROL_ACTIONS:
        raise HTTPException(status_code=422, detail="Invalid batch action")
    batch = get_batch(db, user=user, batch_id=batch_id)
    if batch.status in _TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail="Batch is already finished")
    store = get_state_store()
    if action == _STOP_CANCEL:
        store.set(_control_key(batch.id), _STOP_CANCEL)
        _cancel_queued(db, batch)
        batch.status = "cancelled"
    elif action == _STOP_PAUSE:
        store.set(_control_key(batch.id), _STOP_PAUSE)
        batch.status = "paused"
    else:
        # Resume must never start a second runner beside a live one: two
        # runners share the items and drift the daily cap counter low. A
        # batch left "running" by a crash has no lease, so it is resumable.
        if _runner_active(batch.id):
            raise HTTPException(status_code=409, detail="Batch is already running")
        store.delete(_control_key(batch.id))
        batch.status = "queued"
    _sync_counters(db, batch)
    db.commit()
    db.refresh(batch)
    return batch


def _cancel_queued(db: Session, batch: ApplicationBatch) -> None:
    for item in db.query(ApplicationBatchItem).filter(
        ApplicationBatchItem.batch_id == batch.id,
        ApplicationBatchItem.user_id == batch.user_id,
        ApplicationBatchItem.status == "queued",
    ).all():
        item.status = "cancelled"


# -- serialization ---------------------------------------------------------


def _iso(value: datetime) -> str:
    return (value if value.tzinfo is not None else value.replace(tzinfo=UTC)).isoformat()


def _items_of(batch: ApplicationBatch) -> list[ApplicationBatchItem]:
    """The batch's items through the row's own Session (``serialize_batch`` takes no db)."""
    db = object_session(batch)
    if db is None:
        return []
    return (
        db.query(ApplicationBatchItem)
        .filter(ApplicationBatchItem.batch_id == batch.id,
                ApplicationBatchItem.user_id == batch.user_id)
        .order_by(ApplicationBatchItem.created_at.asc(), ApplicationBatchItem.id.asc())
        .all()
    )


def serialize_batch(batch: ApplicationBatch, *, include_items: bool = False) -> dict:
    """The UI's camelCase batch shape (counts always mirror the item rows)."""
    payload: dict[str, Any] = {
        "id": str(batch.id),
        "mode": batch.mode,
        "status": batch.status,
        "consentConfirmed": bool(batch.consent_confirmed),
        "maxItems": int(batch.max_items),
        "counts": {
            "total": int(batch.total),
            "completed": int(batch.completed),
            "readyToSubmit": int(batch.ready_to_submit),
            "applied": int(batch.applied),
            "waitingForUser": int(batch.waiting_for_user),
            "expired": int(batch.expired),
            "submissionUnknown": int(batch.submission_unknown),
            "failed": int(batch.failed),
        },
        "createdAt": _iso(batch.created_at),
        "updatedAt": _iso(batch.updated_at),
    }
    if include_items:
        payload["items"] = [
            {
                "id": str(item.id),
                "jobId": str(item.job_id),
                "applicationId": str(item.application_id) if item.application_id else None,
                "status": item.status,
                "detail": item.detail,
                "updatedAt": _iso(item.updated_at),
            }
            for item in _items_of(batch)
        ]
    return payload


def _sync_counters(db: Session, batch: ApplicationBatch) -> None:
    """Recompute every counter from the item rows (one read, one write set)."""
    items = (
        db.query(ApplicationBatchItem)
        .filter(ApplicationBatchItem.batch_id == batch.id,
                ApplicationBatchItem.user_id == batch.user_id)
        .all()
    )
    counts = Counter(item.status for item in items)
    batch.total = len(items)
    batch.completed = sum(n for status, n in counts.items() if status in _ITEM_DONE)
    batch.ready_to_submit = counts[READY_TO_SUBMIT]
    batch.applied = counts["applied"]
    batch.waiting_for_user = counts["waiting-for-user"]
    batch.expired = counts["expired"]
    batch.submission_unknown = counts["submission-unknown"]
    batch.failed = counts["failed"]


# -- runner ----------------------------------------------------------------


def _new_db_session() -> Session:
    """Session seam for the background runner (tests swap in their engine)."""
    from ....core.database import SessionLocal

    return SessionLocal()


def _open_browser_session(db: Session, user, *, job: Job,
                          application_id: str) -> tuple[Any, str | None]:
    """Live session for one item plus the resume file to attach, if any."""
    mod = load_browser_worker()
    session = mod.BrowserSession(
        user_id=str(user.id), job_id=job.id, job_title=job.title,
        application_id=str(application_id),
        dry_run=False,
    )
    browser_store.register(session)
    # Lets a mid-action Take Over / pause abort a running fill on the browser thread.
    session.set_control_reader(browser_store.control_reader(session.run_id))
    session.start(job.url, job_title=job.title)
    # The agent runner's resolver is the single source for the attachment file
    # (stored PDF/DOCX, else a rendered one owned by this session).
    from ...agent.runner import _resolve_resume_artifact_path

    return session, _resolve_resume_artifact_path(
        db, user, session, application_id=str(application_id))


def _short(value: Any, limit: int = 200) -> str:
    """One short redacted line for an item detail (never raw HTML or field values)."""
    return redact_text(str(value))[:limit]


def _item_detail(app: Application) -> str:
    if app.status == "applied":
        reference = (app.submission_receipt_json or {}).get("reference_number")
        return (f"Submitted — verified employer confirmation (ref {reference})" if reference
                else "Submitted — verified employer confirmation")
    if app.status == "submission-unknown":
        return "Submission attempted — employer confirmation not received; check the portal"
    if app.status == "expired":
        return "Posting expired — no application sent"
    if app.status == READY_TO_SUBMIT:
        return "Ready — form prepared, not submitted"
    if app.status == "waiting-for-user":
        return "Waiting for you — CAPTCHA, sign-in or a required answer"
    return "Prepared — awaiting your review"


def _submit_with_browser(db: Session, user, app: Application, job: Job,
                         batch: ApplicationBatch) -> None:
    """Let the Browser Sub-Agent attempt the verified submit for one prepared item."""
    session = None
    try:
        session, resume_file_path = _open_browser_session(
            db, user, job=job, application_id=app.id)
        if not getattr(session, "live", False):
            _park_as_waiting(db, user, app, "No browser binary is available in this environment")
            return

        mission = BrowserMission(
            job_url=job.url,
            profile_id=app.profile_id,
            resume_artifact_id=None,
            cover_letter_artifact_id=None,
            mode=batch.mode,
            job_id=job.id,
            application_id=str(app.id),
            resume_file_path=resume_file_path,
            company=job.company,
            role=job.title,
        )
        BrowserSubAgent().run_mission(db, user, session, mission)
    except Exception as exc:  # noqa: BLE001  # one item must never abort the batch
        log.warning("batch.browser_step_failed batch_id=%s application_id=%s error=%s",
                    batch.id, app.id, type(exc).__name__)
        db.rollback()
        _park_as_waiting(db, user, app, "Browser step failed — check the application manually")
    finally:
        if session is not None:
            try:
                db.refresh(app)
                keep_open = bool(getattr(session, "live", False)) and app.status in (
                    "waiting-for-user",
                    READY_TO_SUBMIT,
                )
            except Exception:  # noqa: BLE001
                keep_open = False
            if not keep_open:
                browser_store.close_session(getattr(session, "run_id", ""))


def _park_as_waiting(db: Session, user, app: Application, reason: str) -> None:
    """Record waiting-for-user, never downgrading a status the receipt path already set."""
    db.refresh(app)
    if app.status == READY_TO_SUBMIT:
        record_browser_outcome(db, user=user, application=app, outcome="waiting-for-user",
                               reason=reason)


def serialize_batch_item(item: ApplicationBatchItem) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "jobId": str(item.job_id),
        "applicationId": str(item.application_id) if item.application_id else None,
        "status": item.status,
        "detail": item.detail,
        "updatedAt": _iso(item.updated_at),
    }


def act_on_batch_item(
    db: Session,
    *,
    user,
    batch_id: str,
    item_id: str,
    action: str,
) -> ApplicationBatchItem:
    """Per-item action: approve, skip, or retry (user-scoped)."""
    if action not in _ITEM_ACTIONS:
        raise HTTPException(status_code=400, detail="Invalid batch item action")
    batch = get_batch(db, user=user, batch_id=batch_id)
    item = (
        db.query(ApplicationBatchItem)
        .filter(
            ApplicationBatchItem.id == str(item_id),
            ApplicationBatchItem.batch_id == batch.id,
            ApplicationBatchItem.user_id == str(user.id),
        )
        .first()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Batch item not found")
    if action == "approve":
        if item.status != "applied":
            item.status = READY_TO_SUBMIT
            item.detail = "Approved by user — ready to submit"
    elif action == "skip":
        item.status = "cancelled"
        item.detail = "Skipped by user"
    else:
        item.status = "queued"
        item.detail = "Queued for retry"
    _sync_counters(db, batch)
    db.commit()
    db.refresh(item)
    return item


def _flatten_content(content: Any) -> str:
    parts: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str):
            parts.append(value)

    walk(content or {})
    return "\n".join(parts)


def _auto_tailor_offline_fallback(db: Session, user, job: Job) -> Resume | None:
    """Best-effort deterministic/offline auto-tailor fallback (no cross-plugin imports)."""
    try:
        master = get_active_master_resume(db, user.id)
        if master is None:
            return None
        master_content = copy.deepcopy(master.content or {})
        master_lower = _flatten_content(master_content).lower()
        job_text = f"{job.title or ''} {job.description or ''}"
        required = [canonical_skill(s) for s in extract_skills_from_text(job_text)]
        matched = [s for s in required if s in master_lower]
        missing = [s for s in required if s not in master_lower]
        tailored_content = copy.deepcopy(master_content)
        tailored_content["tailored_for"] = job.title
        tailored_content["highlighted_skills"] = matched
        tailored_content["gaps"] = missing
        score = ats_score(len(matched), len(required))
        diff = []
        if matched:
            diff.append({"field": "highlighted_skills", "before": "", "after": ", ".join(matched)})
        if missing:
            diff.append({"field": "gaps", "before": "", "after": ", ".join(missing)})
        latest = (
            db.query(Resume)
            .filter(Resume.user_id == user.id, Resume.kind == "tailored")
            .order_by(Resume.version.desc())
            .first()
        )
        version = (latest.version + 1) if latest else 1
        row = Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=master.profile_id,
            kind="tailored",
            version=version,
            job_id=job.id,
            approved=False,
            content=tailored_content,
            ats_score=score,
            diff_vs_master=diff,
        )
        db.add(row)
        now = datetime.now(UTC)
        canonical = json.dumps(tailored_content, sort_keys=True, separators=(",", ":"), default=str)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        fp_seed = json.dumps(
            {
                "job_id": job.id,
                "job_title": job.title or "",
                "job_company": job.company or "",
                "job_description": job.description or "",
                "master": master_content,
            },
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        run = TailoringRun(
            id=str(uuid.uuid4()),
            user_id=user.id,
            job_id=job.id,
            profile_id=master.profile_id,
            kind="resume",
            status="ready",
            source_fingerprint=hashlib.sha256(fp_seed.encode("utf-8")).hexdigest(),
            ats_before=None,
            ats_after=float(score),
            started_at=now,
            finished_at=now,
        )
        db.add(run)
        db.flush()
        latest_art = (
            db.query(TailoringArtifact)
            .filter(
                TailoringArtifact.user_id == user.id,
                TailoringArtifact.job_id == job.id,
                TailoringArtifact.kind == "resume",
            )
            .order_by(TailoringArtifact.version.desc())
            .first()
        )
        art_version = (latest_art.version + 1) if latest_art else 1
        db.add(
            TailoringArtifact(
                id=str(uuid.uuid4()),
                run_id=run.id,
                user_id=user.id,
                job_id=job.id,
                version=art_version,
                kind="resume",
                content_json=canonical,
                sha256=digest,
            )
        )
        db.commit()
        db.refresh(row)
        return row
    except Exception as exc:  # noqa: BLE001 — auto-tailor fallback must never crash the batch
        log.warning("batch.auto_tailor_failed job_id=%s error=%s", job.id, type(exc).__name__)
        db.rollback()
        return None


def _verify_tailored_artifact_checksum(db: Session, user, job: Job) -> str | None:
    """Return an error string if the latest TailoringArtifact checksum fails verification."""
    artifact = (
        db.query(TailoringArtifact)
        .filter(
            TailoringArtifact.user_id == user.id,
            TailoringArtifact.job_id == job.id,
            TailoringArtifact.kind == "resume",
        )
        .order_by(TailoringArtifact.version.desc(), TailoringArtifact.created_at.desc())
        .first()
    )
    if artifact is None:
        return None
    actual = hashlib.sha256((artifact.content_json or "").encode("utf-8")).hexdigest()
    if actual != artifact.sha256:
        log.warning(
            "batch.artifact_checksum_mismatch job_id=%s artifact_id=%s",
            job.id,
            artifact.id,
        )
        return "Tailored resume artifact checksum mismatch — possible tampering detected"
    return None


def _process_item(db: Session, user, batch: ApplicationBatch,
                  item: ApplicationBatchItem) -> str | None:
    """Prepare (and in Auto/Hybrid submit) one item. Returns a stop reason, if any."""
    job = db.query(Job).filter(Job.id == item.job_id).first()
    if job is None:
        item.status = "failed"
        item.detail = "Job no longer exists"
        return None
    checksum_error = _verify_tailored_artifact_checksum(db, user, job)
    if checksum_error is not None:
        item.status = "failed"
        item.detail = checksum_error
        return None
    tailored_res = (
        db.query(Resume)
        .filter(Resume.user_id == user.id, Resume.job_id == job.id, Resume.kind == "tailored")
        .order_by(Resume.version.desc(), Resume.updated_at.desc())
        .first()
    )
    if tailored_res is None:
        tailored_res = _auto_tailor_offline_fallback(db, user, job)
    tailored_cov = (
        db.query(CoverLetter)
        .filter(CoverLetter.user_id == user.id, CoverLetter.job_id == job.id, CoverLetter.kind == "tailored")
        .order_by(CoverLetter.version.desc(), CoverLetter.updated_at.desc())
        .first()
    )
    # The item is already ``running``: ``_claim_next`` claimed it atomically.
    try:
        app = apply_to_job(
            db,
            user=user,
            job=job,
            mode=batch.mode,
            resume_id=tailored_res.id if tailored_res else None,
            cover_letter_id=tailored_cov.id if tailored_cov else None,
            idempotency_key=f"batch:{item.id}",
        )
    except HTTPException as exc:
        db.rollback()
        detail = _short(exc.detail)
        if exc.status_code == 403:
            if "blocked by automation rule" in detail.lower():
                item.status = "failed"
                item.detail = detail
                return None
            # Cap reached or Hybrid/Auto stopped server-side: stop hard, keep this item queued.
            item.status = "queued"
            item.detail = detail
            return _STOP_CAP
        item.status = "failed"
        item.detail = detail
        return None
    except Exception as exc:  # noqa: BLE001  # one item must never abort the batch
        db.rollback()
        item.status = "failed"
        item.detail = _short(f"{type(exc).__name__}: {exc}")
        return None

    item.application_id = app.id
    if batch.mode in AUTO_MODES and app.status == READY_TO_SUBMIT:
        _submit_with_browser(db, user, app, job, batch)
        db.refresh(app)
    # The application row is the truth: an item can never claim applied on its own.
    item.status = app.status
    item.detail = _item_detail(app)
    return None


def _next_queued(db: Session, batch: ApplicationBatch) -> ApplicationBatchItem | None:
    return (
        db.query(ApplicationBatchItem)
        .filter(ApplicationBatchItem.batch_id == batch.id,
                ApplicationBatchItem.user_id == batch.user_id,
                ApplicationBatchItem.status == "queued")
        .order_by(ApplicationBatchItem.created_at.asc(), ApplicationBatchItem.id.asc())
        .first()
    )


def _claim_next(db: Session, batch: ApplicationBatch) -> ApplicationBatchItem | None:
    """Take the next queued item atomically, or ``None`` when none is left.

    The claim is one conditional UPDATE, so two runners can never both hold
    the same item: ``rowcount == 0`` means someone else took it and the
    loop moves on to the next queued row.

    shortcut: this is a single-statement guard, not a cross-process lock —
    it is safe for the current one-daemon-thread-per-batch dispatch, but a
    second process (or a multi-worker deployment) would need a real worker
    queue / advisory lock before the runner is dispatched from more than
    one process.
    """
    seen: set[str] = set()
    while True:
        item = _next_queued(db, batch)
        if item is None or item.id in seen:
            return None
        seen.add(item.id)
        claimed = (
            db.query(ApplicationBatchItem)
            .filter(ApplicationBatchItem.id == item.id,
                    ApplicationBatchItem.status == "queued")
            .update({"status": "running"}, synchronize_session=False)
        )
        db.commit()
        if claimed:
            db.refresh(item)
            return item


def run_batch(batch_id: str, user_id: str) -> None:
    """Process a batch's queued items one at a time (background entry point).

    A batch lease guarantees exactly one runner: a duplicate dispatch (a
    double-clicked Resume, a retried request) finds the lease held and returns
    instead of racing the live runner over the same items and the daily cap.
    """
    lease = f"batch:run:{batch_id}"
    owner = str(uuid.uuid4())
    if not get_state_store().acquire_lease(_run_lease(batch_id), owner,
                                           ttl_seconds=_RUN_LEASE_SECONDS):
        log.info("batch.run_skipped_already_running batch_id=%s", batch_id)
        return
    db = _new_db_session()
    try:
        _run_batch(db, batch_id=str(batch_id), user_id=str(user_id))
    finally:
        db.close()
        get_state_store().release_lease(lease, owner)


def _run_batch(db: Session, *, batch_id: str, user_id: str) -> None:
    batch = (
        db.query(ApplicationBatch)
        .filter(ApplicationBatch.id == batch_id, ApplicationBatch.user_id == user_id)
        .first()
    )
    if batch is None or batch.status in _TERMINAL_STATUSES:
        return
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        return
    stop: str | None = None
    # Everything that touches the batch row lives inside this try: a run that
    # dies mid-flight (the user deleted their data, the row vanished) must not
    # escape as an uncaught thread exception.
    try:
        batch.status = "running"
        db.commit()
        # The lease proves no other runner is alive for this batch, so an item
        # still marked running was orphaned by a crash and is safe to retry.
        _requeue_running(db, batch.id)
        db.commit()

        while True:
            # Control is honoured BETWEEN items only: an in-flight submit always finishes.
            action = _control_flag(batch.id)
            if action is not None:
                stop = action
                break
            item = _claim_next(db, batch)
            if item is None:
                break
            stop = _process_item(db, user, batch, item)
            _sync_counters(db, batch)
            db.commit()
            if stop is not None:
                break

        if stop == _STOP_CANCEL:
            _cancel_queued(db, batch)
            batch.status = "cancelled"
        elif stop is not None:
            # User pause, cap, or a server-side block: remaining items stay queued.
            batch.status = "paused"
        else:
            batch.status = "completed"
        _sync_counters(db, batch)
        db.commit()
        if batch.status in _TERMINAL_STATUSES:
            get_state_store().delete(_control_key(batch.id))
    except Exception:  # the batch fails loudly, the app keeps running
        log.exception("batch.run_failed batch_id=%s", batch_id)
        _fail_batch(db, batch_id)


def _requeue_running(db: Session, batch_id: str) -> None:
    """Release items a dead runner left claimed.

    ``failed`` is terminal, so an item stuck in ``running`` would show
    "Running" in the UI forever with no control that can clear it.
    """
    db.query(ApplicationBatchItem).filter(
        ApplicationBatchItem.batch_id == batch_id,
        ApplicationBatchItem.status == "running",
    ).update({"status": "queued"}, synchronize_session=False)


def _fail_batch(db: Session, batch_id: str) -> None:
    """Mark a crashed run failed, and never leave a claimed item behind.

    Raw UPDATEs, not ``_sync_counters``: the handler must not raise a second
    time, or the batch is left ``running`` with no runner.
    """
    db.rollback()
    try:
        _requeue_running(db, batch_id)
        db.query(ApplicationBatch).filter(ApplicationBatch.id == batch_id).update(
            {"status": "failed"}, synchronize_session=False)
        db.commit()
    except Exception:
        log.exception("batch.fail_handler_failed batch_id=%s", batch_id)
        db.rollback()

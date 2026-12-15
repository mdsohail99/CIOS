"""Daily digest: saved searches -> new jobs, delivered in-app, plus
email when Gmail can actually send (spec §5 / docs/spec.md:130).

Delivery truth, in order:
  1. In-app ALWAYS: every digest with new matches is stored as a
     Notification (kind="digest") and served by GET /api/v1/digest.
  2. Email ONLY when it really went out. Gmail send is per-user: the
     digest is emailed from the user's own Gmail when that user
     connected Gmail AND granted gmail.send access. Without a per-user
     token the reason is "gmail_not_connected"; with a token but no
     send consent (or no working send path) it is
     "gmail_send_not_available". The UI must render that reason —
     never claim an email was sent when it wasn't.
     A sender callable can be injected (tests, and a future Gmail
     send implementation) — when it returns True, emailSent=True.

Matching: a job is "new" when it was ingested (Job.created_at) after
the saved search's last_digest_at (first run: the previous 24h).
The watermark advances on every run, including empty ones, so a job
is never delivered twice. Matching applies the saved search's stored
filters (keyword, location, job type, industry, company, source,
remote, salary range, disclosed-only, postedAfter) — location is
whatever the user saved, never a default. Match score is NOT a
digest filter; scores are shown in Jobs.

Schedule: one pass per day per user, at 07:00 in the user's timezone
(Settings.notification_preferences["timezone"], IANA name) or 07:00
UTC when no timezone is stored (documented default). The scheduler
thread wakes every 30 minutes and runs only the users/searches that
are due — a missed 07:00 (server down) is caught at the next wake.
Stdlib only, same pattern as services/email_scheduler.py.

Registered jobs (for tests / health checks):
    SCHEDULED_JOBS = [{"name": "daily-digest", "schedule": ...,
                       "handler": run_daily_digest}]
"""
from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from ....schemas import DigestItemOut

log = logging.getLogger(__name__)

SCHEDULER_NAME = "daily-digest"
DIGEST_HOUR_LOCAL = 7  # 07:00 in the user's timezone, else 07:00 UTC
DEFAULT_TIMEZONE = "UTC"
FIRST_DIGEST_LOOKBACK = timedelta(hours=24)
SCHEDULER_INTERVAL_MINUTES = 30

EMAIL_NOT_CONNECTED = "gmail_not_connected"
EMAIL_SEND_UNAVAILABLE = "gmail_send_not_available"

_thread: threading.Thread | None = None
_stop_event = threading.Event()


# --- timezone / due -------------------------------------------------

def user_timezone(db, user_id: str) -> ZoneInfo:
    """The user's IANA timezone from Settings.notification_preferences,
    or UTC when none is stored / the stored value is invalid."""
    from ....core.security import get_user_settings

    try:
        prefs = get_user_settings(db, user_id).notification_preferences or {}
        name = (prefs.get("timezone") or "").strip() if isinstance(prefs, dict) else ""
        if name:
            return ZoneInfo(name)
    except (KeyError, TypeError, ValueError):  # bad stored timezone must not break the digest
        log.warning("digest_bad_timezone user_id=%s", str(user_id))
    return ZoneInfo(DEFAULT_TIMEZONE)


def _as_utc(dt: datetime) -> datetime:
    """SQLite returns naive UTC datetimes; normalise before timezone conversion."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def digest_due(last_digest_at: datetime | None, now: datetime, tz: ZoneInfo) -> bool:
    """Due when no digest has been delivered yet today (in the user's
    local day) and local time is at/after 07:00."""
    local_now = _as_utc(now).astimezone(tz)
    if local_now.hour < DIGEST_HOUR_LOCAL:
        return False
    if last_digest_at is None:
        return True
    return _as_utc(last_digest_at).astimezone(tz).date() < local_now.date()


# --- matching ---------------------------------------------------------

def match_saved_search(db, saved_search, since: datetime, note_out: list | None = None) -> list:
    """Jobs ingested after ``since`` matching the saved search's stored
    filters. Newness is ingest time (created_at): a job the user has
    already seen in an earlier digest is never matched again, because
    the watermark (last_digest_at) only moves forward. The salary
    range is compared in the owner's currency with a real fetched
    rate; listings that cannot be priced are left out and the reason
    is appended to ``note_out`` (when given) instead of being hidden."""
    from ....models.models import Job

    q = saved_search.query or {}
    query = db.query(Job).filter(Job.is_active.is_(True), Job.created_at > since)
    if q.get("query"):
        like = f"%{q['query']}%"
        query = query.filter((Job.title.like(like)) | (Job.company.like(like))
                             | (Job.description.like(like)))
    if q.get("location"):
        query = query.filter(Job.location.like(f"%{q['location']}%"))
    if q.get("jobType"):
        query = query.filter(Job.job_type == q["jobType"])
    if q.get("industry"):
        query = query.filter(Job.industry.like(f"%{q['industry']}%"))
    if q.get("company"):
        query = query.filter(Job.company.like(f"%{q['company']}%"))
    if q.get("source"):
        query = query.filter(Job.source == q["source"])
    if q.get("remote") is True:
        query = query.filter(Job.remote.is_(True))
    if q.get("onlyDisclosed") is True:
        query = query.filter(Job.salary_disclosed.is_(True))
    # Salary range is compared in Python below, in the saved-search
    # owner's currency with a real fetched rate (see _SalaryFx in
    # job_search.py) — never a raw-number comparison across
    # currencies. The SQL filters that used to do this are gone.
    if q.get("postedAfter"):
        from .job_search import parse_posted

        after = parse_posted(str(q["postedAfter"]), "postedAfter")
        if after is not None:
            query = query.filter(Job.posted_at.isnot(None), Job.posted_at >= after)
    jobs = query.order_by(Job.posted_at.desc().nullslast(), Job.created_at.desc()).all()
    salary_min = q.get("salaryMin")
    salary_max = q.get("salaryMax")
    if salary_min is None and salary_max is None:
        return jobs
    from ....core.security import get_user_settings
    from ....core.user_prefs import effective_currency
    from .job_search import _SalaryFx

    settings = get_user_settings(db, saved_search.user_id)
    fx = _SalaryFx(effective_currency(settings.currency, settings.locale))
    kept = []
    for job in jobs:
        if salary_min is not None and not fx.meets_floor(job, float(salary_min)):
            continue
        if salary_max is not None and not fx.meets_cap(job, float(salary_max)):
            continue
        kept.append(job)
    note = fx.note()
    if note and note_out is not None:
        note_out.append(note)
    return kept


# --- email (honest) ---------------------------------------------------

def gmail_connected(user_id: str | None = None) -> bool:
    """Whether Gmail is connected for sending/gating purposes.

    Per-user only: that user's own vault token. With no user in scope
    there is no connection to report — there is deliberately no shared
    fallback, so one account can never gate digest/alert behaviour for
    the whole install."""
    from ....core.vault import gmail_secret_name, has_secret

    if user_id is None:
        return False
    return has_secret(gmail_secret_name(str(user_id)))


def email_delivery_note(user_id: str | None = None) -> str:
    """Plain-language email state for the UI — rendered verbatim."""
    if not gmail_connected(user_id):
        return ("Email delivery needs Gmail connected — connect Gmail in Settings. "
                "Digests are shown here in-app until then; no email has been sent.")
    return ("Gmail is connected for reading only — to send email, reconnect Gmail "
            "and allow sending when Google asks. Digests are shown here in-app "
            "until then; no email has been sent.")


def try_send_digest_email(user_email: str, subject: str, body: str,
                          email_sender=None, user_id: str | None = None, db=None) -> dict:
    """Attempt one digest email. Returns {"sent": bool, "reason": str|None}.
    ``email_sender`` is an injected callable (user_email, subject, body)
    -> True when the mail really went out; tests use it. Otherwise the
    real per-user Gmail send runs: the digest is emailed from that
    user's own Gmail when they granted gmail.send access. Without a
    per-user token it reports gmail_not_connected; with a token but no
    send consent (or no working send path) it reports
    gmail_send_not_available; a failed send attempt reports
    send_failed. Never claims a send that did not happen."""
    if email_sender is not None:
        try:
            sent = bool(email_sender(user_email, subject, body))
        except Exception as exc:
            log.exception("digest_email_send_failed", extra={
                "exception_type": type(exc).__name__,
            })
            return {"sent": False, "reason": "send_failed"}
        return {"sent": sent, "reason": None if sent else "send_failed"}
    if not gmail_connected(user_id):
        return {"sent": False, "reason": EMAIL_NOT_CONNECTED}
    if user_id is None or db is None:
        # Send consent is recorded per user in the DB; without a
        # session it cannot be verified, so sending is not available.
        return {"sent": False, "reason": EMAIL_SEND_UNAVAILABLE}
    try:
        from ....services.gmail_sync import send_gmail_message

        send_gmail_message(db, str(user_id), user_email, subject, body)
    except RuntimeError as exc:
        # Not connected (re-checked), no send consent, or the Gmail
        # client cannot send — all mean "sending is not available",
        # never a claimed send.
        log.warning("digest_email_send_unavailable: %s", exc)
        return {"sent": False, "reason": EMAIL_SEND_UNAVAILABLE}
    except ImportError:
        return {"sent": False, "reason": EMAIL_SEND_UNAVAILABLE}
    except Exception as exc:
        log.exception("digest_email_send_failed", extra={
            "exception_type": type(exc).__name__, "user_id": str(user_id),
        })
        return {"sent": False, "reason": "send_failed"}
    return {"sent": True, "reason": None}


# --- building / running -------------------------------------------------

def _delivery_key(saved_search_id: str, day: str) -> str:
    return f"delivery:{saved_search_id}:{day}"


def _record_delivery(db, user_id: str, saved_search_id: str, now: datetime,
                     result: dict) -> None:
    """Persist the per-search delivery outcome (incl. the honest email
    flag) as a ConfigEntry — no schema change, and GET /api/v1/digest
    reads it back so the UI never has to guess whether mail went out."""
    from ....models.models import ConfigEntry

    day = _as_utc(now).date().isoformat()
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == user_id, ConfigEntry.plugin_id == "digest",
        ConfigEntry.key == _delivery_key(saved_search_id, day)).first()
    value = {"matchCount": result["matchCount"], "jobIds": result["jobIds"],
             "emailSent": result["emailSent"], "emailReason": result["emailReason"],
             "deliveredInApp": True, "deliveredAt": now.isoformat()}
    if row is None:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user_id, plugin_id="digest",
                           key=_delivery_key(saved_search_id, day), value=value,
                           updated_by=f"user:{user_id}"))
    else:
        row.value = value


def run_digest_for_user(db, user, now: datetime | None = None, force: bool = False,
                        email_sender=None) -> dict:
    """One user's digest pass. Returns {"userId", "digests": [...]} with
    one entry per digest-enabled saved search that was due (or all of
    them when force=True). Each entry carries matchCount, jobIds,
    emailSent/emailReason and deliveredInApp=True. Never raises for a
    single bad search — that search is reported with an error and the
    rest still run."""
    from ....models.models import Notification, SavedSearch

    now = now or datetime.now(UTC)
    tz = user_timezone(db, user.id)
    results: list[dict] = []
    searches = db.query(SavedSearch).filter(
        SavedSearch.user_id == user.id, SavedSearch.digest_enabled.is_(True)).all()
    # One combined email per user when anything matched.
    pending_email: list[dict] = []
    for search in searches:
        try:
            if not force and not digest_due(search.last_digest_at, now, tz):
                continue
            since = search.last_digest_at or (now - FIRST_DIGEST_LOOKBACK)
            salary_notes: list[str] = []
            matches = match_saved_search(db, search, since, note_out=salary_notes)
            job_ids = [job.id for job in matches]
            result: dict = {"savedSearchId": search.id, "savedSearchName": search.name,
                            "matchCount": len(matches), "jobIds": job_ids,
                            "emailSent": False, "emailReason": None,
                            "deliveredInApp": False,
                            "salaryNote": salary_notes[0] if salary_notes else None}
            if matches:
                lines = [f"- {job.title} — {job.company} ({job.location})" for job in matches]
                body = (f"{len(matches)} new job(s) for '{search.name}':\n" + "\n".join(lines))
                if salary_notes:
                    body += f"\n{salary_notes[0]}"
                db.add(Notification(id=str(uuid.uuid4()), user_id=user.id, kind="digest",
                                    title=f"Daily digest: {search.name} — {len(matches)} new job(s)",
                                    body=body, entity_type="saved_search", entity_id=search.id,
                                    delivered_at=now))
                result["deliveredInApp"] = True
                result["jobLines"] = lines
                pending_email.append(result)
            search.last_digest_at = now
            _record_delivery(db, user.id, search.id, now, result)
            db.commit()
            results.append(result)
        except Exception as exc:
            log.exception("digest_search_failed", extra={
                "exception_type": type(exc).__name__, "saved_search_id": str(search.id),
            })
            db.rollback()
            results.append({"savedSearchId": search.id, "savedSearchName": search.name,
                            "matchCount": 0, "jobIds": [], "emailSent": False,
                            "emailReason": "error", "deliveredInApp": False,
                            "error": "digest failed for this saved search"})
    if pending_email:
        total = sum(r["matchCount"] for r in pending_email)
        subject = f"Your daily job digest — {total} new job(s)"
        body = "\n\n".join(
            f"{r['savedSearchName']} ({r['matchCount']} new):\n" +
            "\n".join(r.get("jobLines") or [f"- {job_id}" for job_id in r["jobIds"]])
            for r in pending_email)
        outcome = try_send_digest_email(user.email, subject, body, email_sender=email_sender,
                                        user_id=str(user.id), db=db)
        for r in pending_email:
            r["emailSent"] = outcome["sent"]
            r["emailReason"] = outcome["reason"]
            _record_delivery(db, user.id, r["savedSearchId"], now, r)
        db.commit()
    return {"userId": user.id, "digests": results}


DIGEST_LEASE_NAME = "scheduler:daily_digest:lease"


def run_daily_digest(
    session_factory=None,
    email_sender=None,
    now: datetime | None = None,
    force: bool = False,
    *,
    state_store=None,
    owner_id: str | None = None,
    lease_ttl_seconds: float = 300.0,
    release_lease_on_exit: bool = True,
) -> dict:
    """One scheduled pass over every user with a digest-enabled saved
    search, guarded by a StateStore leader lease so multi-replica cloud
    deployments never duplicate runs."""
    from ....core.database import SessionLocal
    from ....core.state_store import get_state_store
    from ....models.models import SavedSearch, User

    store = state_store if state_store is not None else get_state_store()
    lease_owner = owner_id or f"digest:{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex[:8]}"
    if not store.acquire_lease(DIGEST_LEASE_NAME, lease_owner, lease_ttl_seconds):
        log.info("digest_scheduled_skipped reason=%s", "lease_held")
        return {"leased": False, "usersProcessed": 0, "results": []}

    factory = session_factory or SessionLocal
    now = now or datetime.now(UTC)
    db = factory()
    try:
        user_ids = [r[0] for r in db.query(SavedSearch.user_id).distinct().all()]
        results = []
        for user_id in user_ids:
            user = db.query(User).filter(User.id == user_id).first()
            if not user:
                continue
            try:
                results.append(run_digest_for_user(db, user, now=now, force=force,
                                                   email_sender=email_sender))
            except Exception as exc:
                log.exception("digest_user_failed", extra={
                    "exception_type": type(exc).__name__, "user_id": str(user_id),
                })
                db.rollback()
                results.append({"userId": user_id, "digests": [], "error": "digest failed"})
        return {"leased": True, "usersProcessed": len(results), "results": results}
    finally:
        db.close()
        if release_lease_on_exit:
            store.release_lease(DIGEST_LEASE_NAME, lease_owner)


def list_digests(db, user_id: str, limit: int = 20) -> list[DigestItemOut]:
    """In-app digests for GET /api/v1/digest, newest first, each with
    its persisted email outcome so the UI can state it plainly."""
    from ....models.models import ConfigEntry, Notification, SavedSearch

    rows = (db.query(Notification).filter(Notification.user_id == user_id,
                                          Notification.kind == "digest")
            .order_by(Notification.created_at.desc()).limit(limit).all())
    names = {s.id: s.name for s in
             db.query(SavedSearch).filter(SavedSearch.user_id == user_id).all()}
    # Delivery keys are "delivery:<saved_search_id>:<YYYY-MM-DD>" (UTC day).
    deliveries = {}
    for r in db.query(ConfigEntry).filter(
            ConfigEntry.user_id == user_id, ConfigEntry.plugin_id == "digest").all():
        parts = r.key.split(":")
        if len(parts) == 3:
            deliveries[(parts[1], parts[2])] = r.value
    out = []
    for row in rows:
        day = _as_utc(row.created_at).date().isoformat() \
            if row.created_at else ""
        value = deliveries.get((str(row.entity_id) or "", day), {}) or {}
        job_ids = value.get("jobIds") or []
        out.append(DigestItemOut(id=row.id, savedSearchId=row.entity_id,
                                 savedSearchName=names.get(str(row.entity_id or "")),
                                 title=row.title or "", body=row.body or "",
                                 matchCount=int(value.get("matchCount") or 0),
                                 jobIds=job_ids,
                                 emailSent=bool(value.get("emailSent")),
                                 emailReason=value.get("emailReason"),
                                 createdAt=row.created_at))
    return out


# --- scheduler ----------------------------------------------------------

SCHEDULED_JOBS = [
    {"name": SCHEDULER_NAME,
     "schedule": f"daily {DIGEST_HOUR_LOCAL:02d}:00 user-local time "
                 f"(Settings.notification_preferences.timezone), else "
                 f"{DIGEST_HOUR_LOCAL:02d}:00 {DEFAULT_TIMEZONE} (documented default)",
     "interval_minutes": SCHEDULER_INTERVAL_MINUTES,
     "handler": run_daily_digest},
]


def _loop(interval_minutes: float) -> None:
    while not _stop_event.wait(timeout=interval_minutes * 60):
        try:
            run_daily_digest()
        except Exception as exc:
            log.exception("digest_scheduler_error", extra={
                "exception_type": type(exc).__name__,
            })


def start_digest_scheduler(interval_minutes: float | None = None) -> threading.Thread | None:
    """Start the daemon digest scheduler (idempotent). First pass runs
    after one interval, not immediately. Disabled via
    CIOS_DIGEST_SCHEDULER_ENABLED=0."""
    global _thread
    if os.environ.get("CIOS_DIGEST_SCHEDULER_ENABLED", "1").lower() in {"0", "false", "no"}:
        log.info("digest_scheduler_disabled")
        return None
    if _thread is not None and _thread.is_alive():
        return _thread
    interval = float(interval_minutes) if interval_minutes else SCHEDULER_INTERVAL_MINUTES
    _stop_event.clear()
    _thread = threading.Thread(target=_loop, args=(interval,), name="cios-daily-digest",
                               daemon=True)
    _thread.start()
    log.info("digest_scheduler_started interval_minutes=%s", interval)
    return _thread


def stop_digest_scheduler() -> None:
    global _thread
    _stop_event.set()
    thread, _thread = _thread, None
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=5)


def is_digest_scheduler_running() -> bool:
    return _thread is not None and _thread.is_alive()

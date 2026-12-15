"""Background Gmail sync scheduler (spec §6, docs/api/email-sync.md).

Runs the Gmail sync every ``email_sync_interval_minutes`` (15 by
default) in a daemon thread, plus manual POST /api/v1/email/sync.
Stdlib only — no APScheduler dependency. The thread sleeps for a full
interval before its first run, so importing the app or running tests
never triggers a sync. A failed run is logged and retried next
interval; it never kills the thread and never touches Gmail without a
vault OAuth token (no token = no users synced, logged once per run).

Registered jobs (for tests / health checks):
    SCHEDULED_JOBS = [{"name": "gmail-sync", "interval_minutes": ...,
                       "handler": run_scheduled_gmail_sync}]
"""
from __future__ import annotations

import logging
import os
import threading
import uuid

log = logging.getLogger(__name__)

SCHEDULER_NAME = "gmail-sync"
EMAIL_SYNC_LEASE_NAME = "scheduler:email_sync:lease"
DEFAULT_LEASE_TTL_SECONDS = 300.0

_thread: threading.Thread | None = None
_stop_event = threading.Event()


def _interval_minutes() -> float:
    from ..core.config import settings

    return float(settings.email_sync_interval_minutes)


def run_scheduled_gmail_sync(
    session_factory=None,
    *,
    state_store=None,
    owner_id: str | None = None,
    lease_ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
) -> dict:
    """One scheduled pass: sync Gmail and secondary accounts (Outlook, IMAP)
    for every user with their own vault credentials, gated by a StateStore
    leader lease so concurrent replicas never duplicate sync work.

    Returns ``{"usersSynced": n, "usersSkipped": m}`` when the lease is held
    (or ``{"leased": False, "usersSynced": 0, "usersSkipped": 0}`` when another
    replica already holds the lease).
    """
    from ..core.database import SessionLocal
    from ..core.event_bus import publish
    from ..core.state_store import get_state_store
    from ..core.vault import get_secret, gmail_secret_name, has_secret
    from ..models.models import EmailAccount, User
    from .email_sync import sync_email_account_record
    from .gmail_sync import _load_gmail_client, handle_interview_invite, process_email

    store = state_store if state_store is not None else get_state_store()
    lease_owner = owner_id or (
        f"email-scheduler:{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex[:8]}"
    )
    if not store.acquire_lease(EMAIL_SYNC_LEASE_NAME, lease_owner, lease_ttl_seconds):
        log.info("email_sync_scheduled_skipped reason=%s", "lease_held")
        return {"leased": False, "usersSynced": 0, "usersSkipped": 0}

    factory = session_factory or SessionLocal
    synced = skipped = 0
    db = factory()
    try:
        users = db.query(User).all()
        for user in users:
            user_id = str(user.id)
            user_synced = False
            user_failed = False

            # Per-user consent: each user is synced only with THEIR OWN
            # vault refresh token. A user with no token is skipped
            # silently (no Gmail touched, no error) — never synced
            # with another user's token.
            token_name = gmail_secret_name(user_id)
            has_legacy_gmail = has_secret(token_name)
            if has_legacy_gmail:
                try:
                    client = _load_gmail_client()
                    result = client.sync_gmail_for_user(
                        db,
                        user,
                        process_email=process_email,
                        refresh_token=get_secret(token_name),
                        on_interview=handle_interview_invite,
                    )
                    # Publish-only in wave 1 (design §6.2): sync writes no
                    # audit row, so no subscriber may invent one.
                    publish(
                        "email.synced",
                        {
                            "user_id": user_id,
                            "processed": result.get("emailsProcessed", 0),
                            "db": db,
                        },
                    )
                    user_synced = True
                except Exception:
                    db.rollback()
                    log.exception("gmail_sync_scheduled_failed user_id=%s", user_id)
                    user_failed = True

            accounts = (
                db.query(EmailAccount)
                .filter(
                    EmailAccount.user_id == user_id,
                    EmailAccount.enabled.is_(True),
                    EmailAccount.status != "disconnected",
                )
                .all()
            )
            for account in accounts:
                if account.provider == "gmail" and has_legacy_gmail:
                    continue
                try:
                    acc_result = sync_email_account_record(db, user, account)
                    if acc_result.get("error"):
                        user_failed = True
                    elif not acc_result.get("skipped"):
                        user_synced = True
                        publish(
                            "email.synced",
                            {
                                "user_id": user_id,
                                "account_id": str(account.id),
                                "provider": account.provider,
                                "processed": acc_result.get("emailsProcessed", 0),
                                "db": db,
                            },
                        )
                except Exception:
                    db.rollback()
                    log.exception(
                        "secondary_email_sync_failed user_id=%s account_id=%s",
                        user_id,
                        str(account.id),
                    )
                    user_failed = True

            if user_synced:
                synced += 1
            elif user_failed:
                skipped += 1

        if synced == 0 and skipped == 0:
            log.info("gmail_sync_scheduled_skipped reason=%s", "gmail_not_connected")
        return {"usersSynced": synced, "usersSkipped": skipped}
    finally:
        db.close()
        store.release_lease(EMAIL_SYNC_LEASE_NAME, lease_owner)


SCHEDULED_JOBS = [
    {"name": SCHEDULER_NAME, "interval_minutes": _interval_minutes(),
     "handler": run_scheduled_gmail_sync},
]


def _loop(interval_minutes: float) -> None:
    while not _stop_event.wait(timeout=interval_minutes * 60):
        try:
            run_scheduled_gmail_sync()
        except Exception:
            log.exception("gmail_sync_scheduler_error")


def start_email_sync_scheduler(interval_minutes: float | None = None) -> threading.Thread | None:
    """Start the daemon scheduler thread (idempotent). Returns the
    thread, or None when disabled via CIOS_EMAIL_SYNC_SCHEDULER_ENABLED=0.
    The first sync runs after one full interval, not immediately."""
    global _thread
    if os.environ.get("CIOS_EMAIL_SYNC_SCHEDULER_ENABLED", "1").lower() in {"0", "false", "no"}:
        log.info("gmail_sync_scheduler_disabled")
        return None
    if _thread is not None and _thread.is_alive():
        return _thread
    interval = float(interval_minutes) if interval_minutes else _interval_minutes()
    _stop_event.clear()
    _thread = threading.Thread(target=_loop, args=(interval,), name="cios-gmail-sync",
                              daemon=True)
    _thread.start()
    log.info("gmail_sync_scheduler_started interval_minutes=%s", interval)
    return _thread


def stop_email_sync_scheduler() -> None:
    """Stop the scheduler thread (tests / shutdown)."""
    global _thread
    _stop_event.set()
    thread, _thread = _thread, None
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=5)


def is_scheduler_running() -> bool:
    return _thread is not None and _thread.is_alive()

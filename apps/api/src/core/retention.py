"""Automated leader-leased artifact retention sweep (Phase 11.1).

Cleans up expired verification screenshots, stale temporary browser uploads,
and unreferenced orphan artifacts via :meth:`ArtifactStorage.gc_orphans`,
guarded by a :class:`StateStore` leader lease so multi-replica deployments
never duplicate cleanup work.
"""
from __future__ import annotations

import logging
import os
import stat
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..models.models import Application, CoverLetter, Resume
from .database import SessionLocal
from .state_store import StateStore, get_state_store
from .storage import ArtifactStorage, _validate_key, get_artifact_dir, get_artifact_storage

log = logging.getLogger(__name__)

RETENTION_LEASE_NAME = "retention_sweep"
DEFAULT_SCREENSHOT_MAX_AGE_DAYS = 90
DEFAULT_TEMP_MAX_AGE_HOURS = 24
DEFAULT_LOG_MAX_AGE_DAYS = 14
DEFAULT_IN_FLIGHT_GRACE_SECONDS = 900.0
DEFAULT_LEASE_TTL_SECONDS = 300.0
DEFAULT_INTERVAL_SECONDS = 3600.0
_LOG_EXTENSIONS = frozenset({".log", ".jsonl"})
_PROTECTED_NAMES = frozenset({"cios.db", "browser_profile", "webview2"})

# Applications in these terminal states are eligible for confirmation
# screenshot expiry once older than ``screenshot_max_age_days``. Active and
# in-progress applications (draft, pending-approval, ready-to-submit,
# waiting-for-user, submission-unknown, applied, acknowledged, shortlisted,
# interview, offer) always retain their screenshots unless soft-deleted for
# longer than ``screenshot_max_age_days``.
TERMINAL_APPLICATION_STATUSES = frozenset({
    "rejected",
    "withdrawn",
    "no-response",
    "expired",
})

_CONTENT_ARTIFACT_FIELDS = ("artifactKey", "artifact_key", "file_url", "fileUrl")
_TEMP_TOP_SEGMENTS = frozenset({"tmp", "browser-uploads"})
_TEMP_USER_SEGMENTS = frozenset({"browser", "browser-uploads", "tmp"})

_thread: threading.Thread | None = None
_stop_event = threading.Event()


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _add_valid_key(keys: set[str], raw: object) -> None:
    if not isinstance(raw, str) or not raw:
        return
    try:
        keys.add(_validate_key(raw))
    except ValueError:
        # Ignore external URLs or non-storage paths stored in JSON fields.
        return


def _is_temp_upload_key(key: str) -> bool:
    parts = key.split("/")
    if not parts:
        return False
    if parts[0] in _TEMP_TOP_SEGMENTS:
        return True
    return len(parts) >= 3 and parts[0] == "users" and parts[2] in _TEMP_USER_SEGMENTS


def _is_protected_session_key(key: str) -> bool:
    if "/whatsapp-session/" in key or key.startswith("whatsapp-session/"):
        return True
    parts = key.split("/")
    return len(parts) >= 3 and parts[0] == "users" and parts[2] == "whatsapp-session"


def collect_known_artifact_keys(db: Session) -> set[str]:
    """Return every active artifact storage key referenced anywhere in the DB."""
    known: set[str] = set()

    for (shot_key,) in (
        db.query(Application.confirmation_screenshot_key)
        .filter(Application.confirmation_screenshot_key.is_not(None))
        .all()
    ):
        _add_valid_key(known, shot_key)

    for pdf_key, docx_key, content in db.query(
        Resume.pdf_artifact_key, Resume.docx_artifact_key, Resume.content
    ).all():
        _add_valid_key(known, pdf_key)
        _add_valid_key(known, docx_key)
        if isinstance(content, dict):
            for field in _CONTENT_ARTIFACT_FIELDS:
                _add_valid_key(known, content.get(field))

    for pdf_key, docx_key, content in db.query(
        CoverLetter.pdf_artifact_key, CoverLetter.docx_artifact_key, CoverLetter.content
    ).all():
        _add_valid_key(known, pdf_key)
        _add_valid_key(known, docx_key)
        if isinstance(content, dict):
            for field in _CONTENT_ARTIFACT_FIELDS:
                _add_valid_key(known, content.get(field))

    return known


def _screenshot_is_expired(app: Application, cutoff: datetime) -> bool:
    deleted_at = _as_utc(app.deleted_at)
    if deleted_at is not None:
        return deleted_at < cutoff
    if app.status in TERMINAL_APPLICATION_STATUSES:
        ref = _as_utc(app.updated_at or app.applied_at or app.created_at)
        return ref is not None and ref < cutoff
    return False


def _resolve_default_log_dir() -> Path:
    override = os.environ.get("CIOS_LOG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return get_artifact_dir().parent / "logs"


def _is_protected_log_path(path: Path) -> bool:
    name = path.name.lower()
    if name in _PROTECTED_NAMES or name.startswith("cios.db"):
        return True
    return any(part.lower() in _PROTECTED_NAMES for part in path.parts)


def purge_old_log_files(
    log_dir: Path | None = None,
    max_age_days: int = DEFAULT_LOG_MAX_AGE_DAYS,
) -> int:
    """Delete ``*.log`` and ``*.jsonl`` files older than ``max_age_days``.

    Strictly confined to the resolved ``log_dir`` and never follows symlinks.
    Returns the number of deleted files; missing directories return ``0``.
    """
    target = Path(log_dir) if log_dir is not None else _resolve_default_log_dir()
    try:
        if not target.exists() or target.is_symlink() or not target.is_dir():
            return 0
        root = target.resolve()
    except OSError:
        return 0

    cutoff = time.time() - (max(0, int(max_age_days)) * 86400)
    purged = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        # Never descend into symlinked subdirectories.
        dirnames[:] = [d for d in dirnames if not (dp / d).is_symlink()]
        for fname in filenames:
            item = dp / fname
            if item.suffix.lower() not in _LOG_EXTENSIONS:
                continue
            if item.is_symlink() or _is_protected_log_path(item):
                continue
            try:
                if not item.resolve().is_relative_to(root):
                    continue
                lstat = item.lstat()
                if not stat.S_ISREG(lstat.st_mode):
                    continue
                if lstat.st_mtime < cutoff:
                    item.unlink(missing_ok=True)
                    purged += 1
            except OSError as exc:
                log.warning("log_retention_delete_failed name=%s error=%s", fname, type(exc).__name__)
    return purged


def run_retention_sweep(
    db: Session,
    *,
    storage: ArtifactStorage | None = None,
    state_store: StateStore | None = None,
    owner_id: str | None = None,
    screenshot_max_age_days: int = DEFAULT_SCREENSHOT_MAX_AGE_DAYS,
    temp_max_age_hours: int = DEFAULT_TEMP_MAX_AGE_HOURS,
    log_dir: Path | None = None,
    log_max_age_days: int = DEFAULT_LOG_MAX_AGE_DAYS,
    in_flight_grace_seconds: float = DEFAULT_IN_FLIGHT_GRACE_SECONDS,
    lease_ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
) -> dict[str, Any]:
    """Run one leader-leased artifact retention pass.

    1. Acquires the ``retention_sweep`` lease on ``state_store``.
    2. Purges stale confirmation screenshots (> ``screenshot_max_age_days``)
       for soft-deleted or terminal applications while preserving active and
       recent application screenshots.
    3. Removes expired temp/browser upload keys (> ``temp_max_age_hours``),
       always protects ``whatsapp-session`` artifacts, and shields fresh
       in-flight local files (< ``in_flight_grace_seconds``) written before
       ``db.commit()``.
    4. Calls ``storage.gc_orphans(known_keys | protected_keys)`` to delete
       unreferenced orphan files.
    """
    store = state_store if state_store is not None else get_state_store()
    lease_owner = owner_id or (
        f"retention:{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex[:8]}"
    )
    if not store.acquire_lease(RETENTION_LEASE_NAME, lease_owner, lease_ttl_seconds):
        log.info("retention_sweep_skipped reason=lease_held")
        return {
            "skipped": True,
            "reason": "lease_held",
            "expiredScreenshots": 0,
            "orphanArtifacts": 0,
            "expiredTempUploads": 0,
        }

    artifact_storage = storage if storage is not None else get_artifact_storage()
    now = datetime.now(UTC)
    screenshot_cutoff = now - timedelta(days=max(0, int(screenshot_max_age_days)))
    temp_cutoff_ts = (now - timedelta(hours=max(0, int(temp_max_age_hours)))).timestamp()
    grace_seconds = max(0.0, float(in_flight_grace_seconds))
    in_flight_cutoff_ts = (now - timedelta(seconds=grace_seconds)).timestamp()
    effective_temp_cutoff_ts = min(temp_cutoff_ts, in_flight_cutoff_ts)

    expired_screenshots = 0
    expired_temp_uploads = 0
    orphan_artifacts = 0

    try:
        # 1. Purge expired confirmation screenshots for soft-deleted / terminal apps.
        apps_with_shots = (
            db.query(Application)
            .filter(Application.confirmation_screenshot_key.is_not(None))
            .all()
        )
        keys_to_delete: list[str] = []
        for app_row in apps_with_shots:
            shot_key = app_row.confirmation_screenshot_key
            if not shot_key:
                continue
            if _screenshot_is_expired(app_row, screenshot_cutoff):
                keys_to_delete.append(shot_key)
                app_row.confirmation_screenshot_key = None
        if keys_to_delete:
            db.commit()
            for key in keys_to_delete:
                expired_screenshots += 1
                try:
                    artifact_storage.delete(key)
                except (OSError, ValueError, NotImplementedError):
                    pass

        # 2. Collect all remaining active artifact keys from the DB.
        known_keys = collect_known_artifact_keys(db)

        # 3. Expire stale temp/browser uploads while protecting WhatsApp session
        #    artifacts and fresh in-flight local writes before db.commit().
        protected_keys: set[str] = set()
        try:
            all_keys = artifact_storage.list_keys()
        except (OSError, ValueError, NotImplementedError):
            all_keys = []

        for key in all_keys:
            if key in known_keys:
                continue
            if _is_protected_session_key(key):
                protected_keys.add(key)
                continue
            if _is_temp_upload_key(key):
                should_delete = True
                try:
                    local_file = artifact_storage.local_path(key)
                    if local_file.is_file() and local_file.stat().st_mtime >= effective_temp_cutoff_ts:
                        should_delete = False
                        protected_keys.add(key)
                except (OSError, ValueError, NotImplementedError):
                    # Non-local or unreadable mtime: delete unreferenced temp key.
                    should_delete = True
                if should_delete:
                    try:
                        if artifact_storage.delete(key):
                            expired_temp_uploads += 1
                    except (OSError, ValueError, NotImplementedError):
                        pass
                continue
            if grace_seconds > 0.0:
                try:
                    local_file = artifact_storage.local_path(key)
                    if local_file.is_file() and local_file.stat().st_mtime >= in_flight_cutoff_ts:
                        protected_keys.add(key)
                except (OSError, ValueError, NotImplementedError):
                    pass

        # 4. Garbage-collect all remaining unreferenced orphan artifacts.
        try:
            orphan_artifacts = int(
                artifact_storage.gc_orphans(known_keys | protected_keys)
            )
        except (OSError, ValueError, NotImplementedError):
            orphan_artifacts = 0

        # 5. Purge expired *.log / *.jsonl files when a logs directory exists.
        expired_logs = purge_old_log_files(log_dir=log_dir, max_age_days=log_max_age_days)

        log.info(
            "retention_sweep_complete expired_screenshots=%d expired_temp=%d orphans=%d expired_logs=%d",
            expired_screenshots,
            expired_temp_uploads,
            orphan_artifacts,
            expired_logs,
        )
        return {
            "skipped": False,
            "expiredScreenshots": expired_screenshots,
            "orphanArtifacts": orphan_artifacts,
            "expiredTempUploads": expired_temp_uploads,
            "expiredLogs": expired_logs,
        }
    finally:
        release = getattr(store, "release_lease", None)
        if callable(release):
            release(RETENTION_LEASE_NAME, lease_owner)


def _loop(interval_seconds: float) -> None:
    while not _stop_event.wait(timeout=interval_seconds):
        db = SessionLocal()
        try:
            run_retention_sweep(db)
        except Exception:
            db.rollback()
            log.exception("retention_scheduler_error")
        finally:
            db.close()


def start_retention_scheduler(
    interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
) -> threading.Thread | None:
    """Start the background retention daemon thread (idempotent).

    Waits one full ``interval_seconds`` before the first sweep so startup
    and test suites are never blocked. Set ``CIOS_RETENTION_SCHEDULER_ENABLED=0``
    to disable.
    """
    global _thread
    if os.environ.get("CIOS_RETENTION_SCHEDULER_ENABLED", "1").lower() in {"0", "false", "no"}:
        log.info("retention_scheduler_disabled")
        return None
    if _thread is not None and _thread.is_alive():
        return _thread
    interval = max(1.0, float(interval_seconds))
    _stop_event.clear()
    _thread = threading.Thread(
        target=_loop,
        args=(interval,),
        name="cios-retention-sweep",
        daemon=True,
    )
    _thread.start()
    log.info("retention_scheduler_started interval_seconds=%s", interval)
    return _thread


def stop_retention_scheduler() -> None:
    """Stop the background retention daemon thread (shutdown / tests)."""
    global _thread
    _stop_event.set()
    thread, _thread = _thread, None
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=5)


def is_retention_scheduler_running() -> bool:
    return _thread is not None and _thread.is_alive()

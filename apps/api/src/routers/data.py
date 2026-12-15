"""Data portability, erasure and backups.

- ``GET  /api/v1/data/export`` — the requesting user's complete data as
  a structured download (JSON, or a ZIP of one CSV per table with
  ``?format=csv``). Never includes secrets, tokens, password hashes, or
  another user's rows. Shared job listings are included only for jobs
  the user applied to or saved (public listing data, not another user's
  data).
- ``POST /api/v1/data/delete`` — erases ALL of the requesting user's
  data across every user-owned table. Requires ``{"confirm": true}``
  (the Settings UI already confirms first). Audit-logged, idempotent,
  and scoped to the caller: other users' rows and the shared job
  catalogue are never touched. See :func:`delete_all_my_data` for the
  two things that are deliberately retained and why (audit chain
  integrity; anonymised account stub).
- ``POST /api/v1/admin/backup`` / ``GET /api/v1/admin/backups`` —
  owner/admin only, on-demand SQLite backups (see core/backup.py).
  Restore is NOT a live endpoint (swapping the DB under a running
  engine is unsafe); see docs/security/data-export-delete-backup.md.
"""
from __future__ import annotations

import csv
import io
import os
import uuid
import zipfile
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core.adzuna_config import adzuna_api_key_secret_name, adzuna_app_id_secret_name
from ..core.audit import write_audit
from ..core.backup import create_backup, default_backup_dir, list_backups, resolve_db_path
from ..core.config import settings
from ..core.database import get_db
from ..core.encryption import LocalEncryptedVault
from ..core.observability import get_logger
from ..core.plugins import require_permission
from ..core.provider_catalog import (
    PROVIDERS,  # core-owned catalog; never import it from the settings router (spec §17)
)
from ..core.redaction import redact_text
from ..core.security import get_current_user
from ..core.storage import get_artifact_storage, user_artifact_prefix
from ..core.vault import (
    VaultError,
    auth_provider_token_name,
    calendar_secret_name,
    channel_secret_name,
    delete_secret,
    email_secondary_secret_name,
    gmail_secret_name,
    has_secret,
    learning_secret_name,
    llm_secret_name,
    mcp_secret_name,
)
from ..models.models import (
    AgentInputRequest,
    AgentLog,
    AgentMessage,
    AgentPlaybook,
    AgentRun,
    AgentThread,
    Application,
    ApplicationBatch,
    ApplicationBatchItem,
    ApplicationEvent,
    AuditLog,
    AutomationRule,
    Blocklist,
    CalendarEvent,
    ConfigEntry,
    CoverLetter,
    Email,
    EmailAccount,
    FollowUp,
    FollowUpTemplate,
    Interview,
    InterviewPrep,
    Job,
    ModeHistory,
    NetworkingContact,
    Notification,
    Offer,
    Profile,
    QaMemory,
    RejectionLearningEvent,
    Resume,
    RevokedRefreshToken,
    Rule,
    SavedSearch,
    UserSkill,
    VoiceSession,
)
from ..models.models import Settings as SettingsModel

router = APIRouter(tags=["Data"])
log = get_logger("cios-api.data")


class DeleteConfirmIn(BaseModel):
    """Delete-all requires an explicit ``confirm: true`` — a bare POST
    (or ``confirm: false``) must never erase data."""

    confirm: bool = False

# Keys that must never leave the server in an export, even inside a
# JSON config value. Values under these keys are replaced, not dropped,
# so the export still shows that a setting existed.
_SECRET_KEYS = {"password", "password_hash", "api_key", "apikey", "access_token",
                "refresh_token", "install_token", "oauth_token", "token", "secret",
                "authorization", "client_secret"}


def _jsonable(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def _strip_secrets(value):
    """Recursively replace secret-looking keys in exported config JSON."""
    if isinstance(value, dict):
        return {k: ("[not exported]" if k.lower() in _SECRET_KEYS else _strip_secrets(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_secrets(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _row_dict(row, exclude: set[str] | None = None) -> dict:
    exclude = exclude or set()
    out = {}
    for column in row.__table__.columns:
        if column.name in exclude:
            continue
        out[column.name] = _jsonable(getattr(row, column.name))
    return out


# (export key, model, order) — every model here has a user_id column.
_USER_TABLES: list[tuple[str, Any]] = [
    ("profiles", Profile),
    ("settings", SettingsModel),
    ("resumes", Resume),
    ("coverLetters", CoverLetter),
    ("applications", Application),
    ("applicationBatches", ApplicationBatch),
    ("applicationBatchItems", ApplicationBatchItem),
    ("networkingContacts", NetworkingContact),
    ("rejectionLearningEvents", RejectionLearningEvent),
    ("applicationEvents", ApplicationEvent),
    ("interviews", Interview),
    ("interviewPrep", InterviewPrep),
    ("userSkills", UserSkill),
    ("savedSearches", SavedSearch),
    ("emailAccounts", EmailAccount),
    ("emails", Email),
    ("followUps", FollowUp),
    ("followUpTemplates", FollowUpTemplate),
    ("offers", Offer),
    ("notifications", Notification),
    ("calendarEvents", CalendarEvent),
    ("voiceSessions", VoiceSession),
    ("modeHistory", ModeHistory),
    ("rules", Rule),
    ("automationRules", AutomationRule),
    ("blocklists", Blocklist),
    ("agentRuns", AgentRun),
    ("agentThreads", AgentThread),
    ("agentMessages", AgentMessage),
    ("agentInputRequests", AgentInputRequest),
    ("qaMemories", QaMemory),
    ("agentPlaybooks", AgentPlaybook),
    ("config", ConfigEntry),
]


def _collect_export(db: Session, user) -> dict:
    """All of one user's data, as plain JSON-safe structures. Nothing
    here reads another user's rows, secrets, or password hashes."""
    uid = str(user.id)
    export: dict = {
        "exportedAt": datetime.now().isoformat(),
        "format": "cios-data-export/1",
        "user": _row_dict(user, exclude={"password_hash"}),
    }
    thread_ids: list[str] | None = None
    for key, model in _USER_TABLES:
        if key == "agentMessages":
            if thread_ids is None:
                thread_ids = [
                    r.id for r in db.query(AgentThread.id).filter(AgentThread.user_id == uid).all()
                ]
            rows = (
                db.query(AgentMessage).filter(AgentMessage.thread_id.in_(thread_ids)).all()
                if thread_ids
                else []
            )
        else:
            rows = db.query(model).filter(model.user_id == uid).all()
        if key == "emailAccounts":
            export[key] = [_strip_secrets(_row_dict(r, exclude={"vault_secret_key"})) for r in rows]
        elif key in ("config", "qaMemories", "agentPlaybooks", "agentMessages", "agentInputRequests"):
            export[key] = [_strip_secrets(_row_dict(r)) for r in rows]
        else:
            export[key] = [_row_dict(r) for r in rows]
    # Skills: resolve the shared skill names for the user's skill rows.
    from ..models.models import Skill

    skill_names = {s.id: s.name for s in db.query(Skill).all()}
    for row in export["userSkills"]:
        row["skillName"] = skill_names.get(row.get("skill_id"))
    # Saved jobs: ConfigEntry rows with key "saved:<job_id>".
    saved = [r for r in export["config"] if str(r.get("key", "")).startswith("saved:")]
    export["savedJobs"] = [{"jobId": r["key"][len("saved:"):],
                            "saved": (r.get("value") or {}).get("saved", True)} for r in saved]
    # Agent logs belong to the user's runs (no user_id column of their own).
    run_ids = [r["id"] for r in export["agentRuns"]]
    export["agentLogs"] = ([_row_dict(r) for r in db.query(AgentLog)
                            .filter(AgentLog.run_id.in_(run_ids)).all()] if run_ids else [])
    # The user's own audit entries (actions/details only — no chain hashes).
    export["auditLog"] = [{
        "seq": r.seq, "action": r.action, "entityType": r.entity_type,
        "entityId": r.entity_id, "details": _strip_secrets(r.details or {}),
        "createdAt": _jsonable(r.created_at),
    } for r in db.query(AuditLog).filter(AuditLog.user_id == uid)
        .order_by(AuditLog.seq.asc()).all()]
    # Shared job listings the user interacted with (applied / saved):
    # public catalogue data, included so the export is self-describing.
    job_ids = {a["job_id"] for a in export["applications"]}
    job_ids |= {s["jobId"] for s in export["savedJobs"]}
    export["jobs"] = ([_row_dict(j) for j in db.query(Job).filter(Job.id.in_(job_ids)).all()]
                      if job_ids else [])
    export["counts"] = {k: len(v) for k, v in export.items() if isinstance(v, list)}
    return export


def _export_to_csv_zip(export: dict) -> bytes:
    """One CSV per exported table, plus a README stating what the
    export contains and what was deliberately left out."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for key, rows in export.items():
            if not isinstance(rows, list) or not rows:
                continue
            fields: list[str] = []
            for row in rows:
                for k in row:
                    if k not in fields:
                        fields.append(k)
            text = io.StringIO()
            writer = csv.DictWriter(text, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
            zf.writestr(f"{key}.csv", text.getvalue())
        zf.writestr("README.txt",
                    "CIOS data export (csv). One file per table.\n"
                    "Secrets, tokens and password hashes are never included.\n"
                    "Rows belong only to the user who requested the export.\n"
                    "Shared job listings appear only for jobs you applied to or saved.\n")
    return buf.getvalue()


@router.get("/api/v1/data/export")
def export_my_data(format: str = "json", db: Session = Depends(get_db),
                   user=Depends(get_current_user)):
    """Download all of the requesting user's data. ``?format=csv``
    returns a ZIP of one CSV per table instead of JSON."""
    if format not in ("json", "csv"):
        raise HTTPException(status_code=400, detail="format must be 'json' or 'csv'")
    export = _collect_export(db, user)
    write_audit(db, actor=f"user:{user.id}", action="data.exported", entity_type="data",
                entity_id=str(user.id), user_id=user.id,
                details={"format": format, "tables": export["counts"]})
    db.commit()
    stamp = datetime.now().strftime("%Y%m%d")
    if format == "csv":
        return Response(content=_export_to_csv_zip(export), media_type="application/zip",
                        headers={"Content-Disposition":
                                 f'attachment; filename="cios-data-export-{stamp}.zip"'})
    import json

    return Response(content=json.dumps(export, indent=2, default=str),
                    media_type="application/json",
                    headers={"Content-Disposition":
                             f'attachment; filename="cios-data-export-{stamp}.json"'})


# Delete order: children before parents (SQLite FK enforcement is on;
# several user tables reference applications without ON DELETE CASCADE).
_DELETE_ORDER: list[tuple[str, Any]] = [
    # Batch/contact/learning children first: they reference applications,
    # profiles and jobs with SET NULL, so deleting parents first would
    # orphan them instead of removing the user's rows.
    ("applicationBatchItems", ApplicationBatchItem),
    ("applicationBatches", ApplicationBatch),
    ("networkingContacts", NetworkingContact),
    ("rejectionLearningEvents", RejectionLearningEvent),
    ("applicationEvents", ApplicationEvent),
    ("emailAccounts", EmailAccount),
    ("emails", Email),
    ("voiceSessions", VoiceSession),
    ("interviewPrep", InterviewPrep),
    ("interviews", Interview),
    ("calendarEvents", CalendarEvent),
    ("followUps", FollowUp),
    ("followUpTemplates", FollowUpTemplate),
    ("offers", Offer),
    ("notifications", Notification),
    ("agentMessages", AgentMessage),  # handled via thread ids below (before AgentThread & AgentRun)
    ("agentThreads", AgentThread),
    ("agentInputRequests", AgentInputRequest),  # before Application & Profile
    ("agentLogs", AgentLog),  # handled via run ids below, not user_id
    ("agentRuns", AgentRun),
    ("applications", Application),
    ("resumes", Resume),
    ("coverLetters", CoverLetter),
    ("userSkills", UserSkill),
    ("savedSearches", SavedSearch),
    ("rules", Rule),
    ("automationRules", AutomationRule),  # before Profile
    ("blocklists", Blocklist),
    ("modeHistory", ModeHistory),
    ("revokedRefreshTokens", RevokedRefreshToken),
    ("qaMemories", QaMemory),
    ("agentPlaybooks", AgentPlaybook),
    ("config", ConfigEntry),
    ("settings", SettingsModel),
    ("profiles", Profile),
]

_KNOWN_LEARNING_PROVIDERS = (
    "coursera",
    "udemy",
    "edx",
    "pluralsight",
    "linkedin-learning",
    "free-catalogue",
)
_KNOWN_MCP_SERVERS = (
    "google-calendar",
    "gmail",
    "web-search",
    "github",
    "job-boards",
    "files",
)
_KNOWN_EXTERNAL_AUTH_PROVIDERS = ("clerk", "auth0")
_KNOWN_STT_PROVIDERS = ("openai-whisper",)
_KNOWN_TTS_PROVIDERS = ("openai-tts",)
_KNOWN_CHANNELS = ("telegram", "whatsapp", "meta_cloud")


def _matches_user_secret(secret_name: str, uid: str) -> bool:
    """True when ``secret_name`` embeds ``uid`` as a delimited segment."""
    uid_low = uid.lower()
    name_low = secret_name.lower()
    return f"_{uid_low}_" in name_low or name_low.endswith(f"_{uid_low}")


def _collect_user_vault_keys(db: Session, uid: str) -> set[str]:
    """Collect every per-user vault key name across all known and extensible
    namespaces before DB rows are erased. Never reads or logs secret values."""
    keys: set[str] = set()

    # 1. Inspect user-scoped ConfigEntry rows before deletion for dynamic IDs
    #    (custom MCP servers, learning providers, LLM providers).
    cfg_rows = db.query(ConfigEntry.plugin_id).filter(ConfigEntry.user_id == uid).all()
    for (plugin_id,) in cfg_rows:
        pid = str(plugin_id or "")
        if pid.startswith("mcp:"):
            server_id = pid[len("mcp:"):]
            if server_id:
                keys.add(mcp_secret_name(uid, server_id))
        elif pid.startswith("learning-provider:"):
            provider_id = pid[len("learning-provider:"):]
            if provider_id:
                keys.add(learning_secret_name(uid, provider_id))
        elif pid.startswith("provider:"):
            provider_id = pid[len("provider:"):]
            if provider_id:
                keys.add(llm_secret_name(uid, provider_id))

    # 1b. Secondary email accounts (IMAP passwords / Outlook tokens).
    email_acc_rows = db.query(EmailAccount.id, EmailAccount.vault_secret_key).filter(
        EmailAccount.user_id == uid
    ).all()
    for acc_id, vault_key in email_acc_rows:
        if vault_key:
            keys.add(str(vault_key))
        if acc_id:
            keys.add(email_secondary_secret_name(uid, str(acc_id)))

    # 2. All canonical per-user namespaces.
    for provider_id in PROVIDERS:
        keys.add(llm_secret_name(uid, provider_id))
    for stt_id in _KNOWN_STT_PROVIDERS:
        keys.add(f"stt_{uid}_{stt_id}")
    for tts_id in _KNOWN_TTS_PROVIDERS:
        keys.add(f"tts_{uid}_{tts_id}")
    keys.add(gmail_secret_name(uid))
    keys.add(calendar_secret_name(uid))
    for server_id in _KNOWN_MCP_SERVERS:
        keys.add(mcp_secret_name(uid, server_id))
    for learning_id in _KNOWN_LEARNING_PROVIDERS:
        keys.add(learning_secret_name(uid, learning_id))
    for auth_provider in _KNOWN_EXTERNAL_AUTH_PROVIDERS:
        keys.add(auth_provider_token_name(uid, auth_provider))
    for ch in _KNOWN_CHANNELS:
        keys.add(channel_secret_name(uid, ch))
    keys.add(adzuna_app_id_secret_name(uid))
    keys.add(adzuna_api_key_secret_name(uid))

    # 3. Extensible sweep for any future per-user namespaces (e.g.
    #    email_secondary_*_{uid}, channels_*_{uid}, custom MCP/voice keys).
    try:
        enc_vault = LocalEncryptedVault()
        if enc_vault.vault_path.exists():
            for stored_name in enc_vault.list_names():
                if _matches_user_secret(stored_name, uid):
                    keys.add(stored_name)
    except (OSError, RuntimeError, TypeError) as exc:
        log.warning(
            "account_erasure_vault_scan_failed",
            user_id=uid,
            exception_class=type(exc).__name__,
        )

    env_prefix = "CIOS_SECRET_"
    for env_key in list(os.environ):
        if not env_key.startswith(env_prefix):
            continue
        raw_name = env_key[len(env_prefix):]
        if _matches_user_secret(raw_name, uid):
            keys.add(raw_name.lower())

    return keys


@router.post("/api/v1/data/delete")
def delete_all_my_data(body: DeleteConfirmIn, db: Session = Depends(get_db),
                       user=Depends(get_current_user),
                       _perm=Depends(require_permission("settings", "settings.write"))):
    """Erase all of the requesting user's data. Requires
    ``{"confirm": true}`` — the Settings UI confirms first, and the
    endpoint refuses anything else. Idempotent: a second call deletes
    nothing and reports ``alreadyDeleted: true``.

    Deleted: every user-owned row in every table above (including
    revoked refresh tokens), all per-user vault secrets across every
    namespace (LLM, STT/TTS, Gmail, Calendar, MCP, learning, external
    auth tokens, messaging channels, and any extensible per-user keys), all user files in
    ArtifactStorage, and the personal fields of the account itself
    (name/email/password are anonymised).
    NOT deleted: shared job listings (the catalogue is not user data),
    shared skill/market tables, and the append-only audit log — audit
    entries are accountability records (hash-chained; editing or
    deleting them would break the chain), contain no resume/email
    content, and are reported under ``retained`` so the caller knows
    exactly what survived. The deletion itself is audit-logged.
    """
    if not body.confirm:
        raise HTTPException(status_code=400,
                            detail="confirm must be true to delete all data")
    uid = str(user.id)
    # Collect vault keys BEFORE deleting ConfigEntry rows so user-added
    # MCP servers / learning providers are guaranteed to be included.
    vault_keys = _collect_user_vault_keys(db, uid)

    deleted: dict[str, int] = {}
    run_ids = [r.id for r in db.query(AgentRun.id).filter(AgentRun.user_id == uid).all()]
    thread_ids = [r.id for r in db.query(AgentThread.id).filter(AgentThread.user_id == uid).all()]
    for key, model in _DELETE_ORDER:
        if key == "agentLogs":
            count = db.query(AgentLog).filter(AgentLog.run_id.in_(run_ids)).delete(
                synchronize_session=False) if run_ids else 0
        elif key == "agentMessages":
            count = db.query(AgentMessage).filter(AgentMessage.thread_id.in_(thread_ids)).delete(
                synchronize_session=False) if thread_ids else 0
        else:
            count = db.query(model).filter(model.user_id == uid).delete(synchronize_session=False)
        deleted[key] = int(count)
    jobs_intact = db.query(Job).count()

    # Vault: purge every per-user namespace (honest removed count; never log values).
    vault_keys_removed = 0
    for secret_name in sorted(vault_keys):
        try:
            existed = has_secret(secret_name)
            delete_secret(secret_name)
            if existed:
                vault_keys_removed += 1
        except (OSError, RuntimeError, TypeError, ValueError, VaultError) as exc:
            # Best-effort, never silent: record namespace + exception class only.
            log.warning("account_erasure_vault_delete_failed",
                        user_id=uid, secret_namespace=secret_name.split("_", 1)[0],
                        exception_class=type(exc).__name__)

    # ArtifactStorage: purge all backing files stored under users/{uid}/.
    artifacts_removed = int(get_artifact_storage().delete_prefix(user_artifact_prefix(uid)))

    # Browser profile dir & transient StateStore keys for this user.
    import os
    import re
    import shutil
    from pathlib import Path

    from ..core.state_store import get_state_store

    safe_uid = re.sub(r"[^A-Za-z0-9._-]+", "_", uid).strip("._-")
    if safe_uid:
        import sys

        if os.environ.get("CIOS_BROWSER_PROFILES_DIR", "").strip():
            prof_root = Path(os.environ["CIOS_BROWSER_PROFILES_DIR"].strip())
        elif os.name == "nt":
            prof_root = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or (Path.home() / "AppData" / "Local")) / "app.cios.desktop" / "browser_profiles"
        elif sys.platform == "darwin":
            prof_root = Path.home() / "Library" / "Application Support" / "app.cios.desktop" / "browser_profiles"
        else:
            xdg = os.environ.get("XDG_DATA_HOME", "").strip()
            prof_root = (Path(xdg) if xdg else (Path.home() / ".local" / "share")) / "app.cios.desktop" / "browser_profiles"
        shutil.rmtree(prof_root / f"user_{safe_uid}", ignore_errors=True)
    st = get_state_store()
    st.delete(f"browser:latest:{uid}")
    st.delete(f"channels:wa:pair:{uid}")

    already_deleted = (
        all(v == 0 for v in deleted.values())
        and vault_keys_removed == 0
        and artifacts_removed == 0
    )
    # Anonymise the account itself (never delete the row outright: the
    # audit entry below references it, and the local-install identity
    # is re-created on next sign-in if it is gone entirely).
    user.name = None
    user.email = f"deleted-{uuid.uuid4().hex[:12]}@deleted.local"
    user.password_hash = None
    user.auth_provider = "deleted"
    user.auth_subject = None
    write_audit(db, actor=f"user:{uid}", action="data.deleted", entity_type="data",
                entity_id=uid, user_id=uid,
                details={"deleted": deleted, "jobsIntact": jobs_intact,
                         "vaultKeysRemoved": vault_keys_removed,
                         "artifactsRemoved": artifacts_removed})
    db.commit()
    return {
        "deleted": deleted,
        "alreadyDeleted": already_deleted,
        "jobsIntact": jobs_intact,
        "vaultKeysRemoved": vault_keys_removed,
        "artifactsRemoved": artifacts_removed,
        "retained": {
            "auditLogEntries": "Retained — append-only accountability records; "
                               "hash-chained, details redacted, no resume or email content.",
            "sharedJobs": f"Retained — {jobs_intact} shared job listings are catalogue data, "
                          "not your data, and were not deleted.",
            "account": "Anonymised — name, email and password removed; no personal fields remain.",
        },
        "message": ("All your data was deleted. Shared job listings were not deleted, and "
                    "audit log entries were retained as accountability records."),
    }


def _backup_source_path():
    """SQLite file the backup endpoint reads. Separated for tests."""
    return resolve_db_path(settings.database_url)


@router.post("/api/v1/admin/backup", status_code=201)
def create_admin_backup(db: Session = Depends(get_db),
                        user=Depends(require_permission("settings", "config.write", "owner", "admin"))):
    """On-demand backup of the SQLite database (owner/admin only).
    Returns the backup file name, size and SHA-256. Secrets are never
    in a backup (they live in the vault). 501 for non-SQLite databases."""
    db_path = _backup_source_path()
    if db_path is None:
        raise HTTPException(status_code=501, detail="Backups cover the local SQLite database only")
    try:
        info = create_backup(db_path, default_backup_dir())
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    write_audit(db, actor=f"user:{user.id}", action="admin.backup_created", entity_type="admin",
                entity_id=info.filename, user_id=user.id,
                details={"filename": info.filename, "sizeBytes": info.size_bytes,
                         "sha256": info.sha256})
    db.commit()
    return info.as_dict()


@router.get("/api/v1/admin/backups")
def list_admin_backups(user=Depends(require_permission("settings", "config.write", "owner", "admin"))):
    """List backups, newest first (owner/admin only)."""
    return {"backups": [b.as_dict() for b in list_backups(default_backup_dir())]}

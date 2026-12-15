"""Authenticated system health diagnostics endpoint (Phase 11.1).

Exposes ``GET /api/v1/system/health`` with high-level diagnostics for the
database, plugin registry, job search sources, secret vault backend, and
artifact storage. Never exposes filesystem paths, database URLs, vault
secrets, API tokens, or raw exception tracebacks.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, or_, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..core.config import settings
from ..core.database import get_db
from ..core.plugins import get_registry
from ..core.redaction import redact_dict, redact_text
from ..core.security import get_current_user
from ..core.state_store import get_state_store
from ..core.storage import (
    LocalDiskStorage,
    S3ArtifactStorage,
    get_artifact_storage,
    user_artifact_prefix,
)
from ..core.vault import _load_keyring
from ..models.models import AgentRun, AuditLog
from ..schemas import (
    SystemHealthDbOut,
    SystemHealthOut,
    SystemHealthPluginsOut,
    SystemHealthSearchOut,
    SystemHealthStorageOut,
    SystemHealthVaultOut,
)

router = APIRouter(prefix="/api/v1/system", tags=["system"])

APP_VERSION = "1.0.0"
_SEARCH_STATUS_STATE_KEY = "search:source_status"
_HEALTHY_SEARCH_STATUSES = frozenset({"ok", "success", "healthy", "completed"})
_IDLE_SEARCH_STATUSES = frozenset({"", "disabled", "never-run"})


def _check_database(db: Session) -> SystemHealthDbOut:
    try:
        bind = db.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""
        if dialect_name == "sqlite":
            raw_journal = str(db.execute(text("PRAGMA journal_mode")).scalar() or "").strip().lower()
            journal_mode: Literal["wal", "memory", "delete", "other"]
            if raw_journal == "wal":
                journal_mode = "wal"
            elif raw_journal == "memory":
                journal_mode = "memory"
            elif raw_journal == "delete":
                journal_mode = "delete"
            else:
                journal_mode = "other"
            quick = str(db.execute(text("PRAGMA quick_check(1)")).scalar() or "").strip().lower()
            integrity: Literal["ok", "error"] = "ok" if quick == "ok" else "error"
            return SystemHealthDbOut(
                status="ok" if integrity == "ok" else "error",
                journalMode=journal_mode,
                integrity=integrity,
            )
        db.execute(text("SELECT 1"))
        return SystemHealthDbOut(status="ok", journalMode="other", integrity="ok")
    except (SQLAlchemyError, RuntimeError, OSError):
        return SystemHealthDbOut(status="error", journalMode="other", integrity="error")


def _check_plugins(db: Session, user_id: str) -> SystemHealthPluginsOut:
    try:
        registry = get_registry()
        loaded = len(registry.manifests)
        enabled_map = registry.enabled_map(db, user_id)
        enabled = sum(1 for is_on in enabled_map.values() if is_on)
        return SystemHealthPluginsOut(loaded=loaded, enabled=enabled)
    except (SQLAlchemyError, RuntimeError, ValueError, KeyError, TypeError):
        return SystemHealthPluginsOut(loaded=0, enabled=0)


def _is_source_healthy(entry: dict[str, Any]) -> bool:
    status_val = str(entry.get("status") or "").strip().lower()
    if status_val not in _HEALTHY_SEARCH_STATUSES:
        return False
    if str(entry.get("breaker") or "").strip().upper() == "OPEN":
        return False
    return not entry.get("blocked")


def _check_search() -> SystemHealthSearchOut:
    try:
        raw = get_state_store().get(_SEARCH_STATUS_STATE_KEY)
    except (OSError, RuntimeError, ValueError):
        return SystemHealthSearchOut(status="degraded", healthySources=0, totalSources=0)

    stored = (
        {
            str(name): dict(entry)
            for name, entry in raw.items()
            if name != "_totals" and isinstance(entry, dict)
        }
        if isinstance(raw, dict)
        else {}
    )
    executed = [
        entry
        for entry in stored.values()
        if str(entry.get("status") or "").strip().lower() not in _IDLE_SEARCH_STATUSES
    ]
    if not executed:
        return SystemHealthSearchOut(status="idle", healthySources=0, totalSources=0)

    total = len(executed)
    healthy = sum(1 for entry in executed if _is_source_healthy(entry))
    status: Literal["ok", "degraded", "idle"] = "ok" if healthy == total else "degraded"
    return SystemHealthSearchOut(status=status, healthySources=healthy, totalSources=total)


def _check_vault() -> SystemHealthVaultOut:
    raw_backend = str(settings.vault_backend or "").strip().lower()
    if raw_backend == "kms":
        return SystemHealthVaultOut(status="unavailable", backend="kms")
    if raw_backend == "keychain":
        keyring, keyring_errors = _load_keyring()
        if keyring is not None:
            try:
                kr = keyring.get_keyring()
                kr_type = f"{type(kr).__module__}.{type(kr).__name__}".lower()
                if "fail" not in kr_type and "null" not in kr_type:
                    return SystemHealthVaultOut(status="ok", backend="keyring")
            except keyring_errors:
                pass
        return SystemHealthVaultOut(status="ok", backend="encrypted-file")
    if raw_backend == "dpapi":
        return SystemHealthVaultOut(status="ok", backend="encrypted-file")
    if raw_backend == "env":
        return SystemHealthVaultOut(status="ok", backend="env")
    return SystemHealthVaultOut(status="unavailable", backend="unknown")


def _check_storage(user: Any, *, role: str | None = None) -> SystemHealthStorageOut:
    storage = get_artifact_storage()
    backend: Literal["local", "s3"] = "s3" if isinstance(storage, S3ArtifactStorage) else "local"
    effective_role = str(role or getattr(user, "role", None) or "").strip().lower()
    is_admin = effective_role in {"admin", "owner"}
    prefix = "" if is_admin else user_artifact_prefix(str(user.id))
    try:
        keys = storage.list_keys(prefix=prefix)
    except (OSError, ValueError, NotImplementedError):
        return SystemHealthStorageOut(backend=backend, artifactCount=0, totalBytes=0)

    total_bytes = 0
    if isinstance(storage, LocalDiskStorage):
        for key in keys:
            try:
                total_bytes += storage.local_path(key).stat().st_size
            except (OSError, ValueError):
                continue

    return SystemHealthStorageOut(
        backend=backend,
        artifactCount=len(keys),
        totalBytes=total_bytes,
    )


@router.get("/health", response_model=SystemHealthOut)
def get_system_health(
    request: Request,
    db: Session = Depends(get_db),
    user: Any = Depends(get_current_user),
) -> SystemHealthOut:
    db_health = _check_database(db)
    plugins_health = _check_plugins(db, str(user.id))
    search_health = _check_search()
    vault_health = _check_vault()
    storage_health = _check_storage(user, role=getattr(request.state, "role", None))

    overall: Literal["healthy", "degraded"] = (
        "healthy"
        if (
            db_health.status == "ok"
            and vault_health.status == "ok"
            and search_health.status != "degraded"
            and plugins_health.loaded > 0
        )
        else "degraded"
    )
    return SystemHealthOut(
        status=overall,
        version=APP_VERSION,
        timestamp=datetime.now(UTC).isoformat(),
        database=db_health,
        plugins=plugins_health,
        search=search_health,
        vault=vault_health,
        storage=storage_health,
    )


_HOST_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/][^\s\"'<>|]+|/(?:Users|home|var|etc|tmp|opt)/[^\s\"'<>|]+)"
)
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _is_admin_role(request: Request, user: Any) -> bool:
    effective_role = str(
        getattr(request.state, "role", None) or getattr(user, "role", None) or ""
    ).strip().lower()
    return effective_role in {"admin", "owner"}


def _csv_safe(value: object) -> str:
    """Neutralize spreadsheet formula injection in CSV string cells."""
    text_val = str(value if value is not None else "")
    if text_val and (text_val[0] in _FORMULA_PREFIXES or text_val.lstrip()[:1] in {"=", "+", "-", "@"}):
        return f"'{text_val}"
    return text_val


def _sanitize_ops_text(value: str) -> str:
    return _HOST_PATH_RE.sub("[REDACTED:path]", redact_text(value))


def _sanitize_ops_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _sanitize_ops_value(v) for k, v in redact_dict(value).items()}
    if isinstance(value, list):
        return [_sanitize_ops_value(item) for item in value]
    if isinstance(value, str):
        return _sanitize_ops_text(value)
    return value


@router.get("/plugins")
def list_system_plugins(
    db: Session = Depends(get_db),
    user: Any = Depends(get_current_user),
) -> dict[str, list[dict[str, Any]]]:
    """Authenticated list of loaded plugins and their per-user enabled state."""
    registry = get_registry()
    enabled_map = registry.enabled_map(db, str(user.id))
    plugins = [
        {
            "id": manifest.id,
            "enabled": bool(enabled_map.get(manifest.id, True)),
            "loaded": True,
            "routesCount": len(manifest.routes),
        }
        for manifest in registry.all()
    ]
    return {"plugins": plugins}


@router.get("/cost-ledger")
def get_cost_ledger(
    request: Request,
    format: str = Query(default="json"),
    db: Session = Depends(get_db),
    user: Any = Depends(get_current_user),
) -> Any:
    """Aggregate LLM spend from ``AgentRun`` by month and model (JSON or CSV)."""
    fmt = (format or "json").strip().lower()
    if fmt not in {"json", "csv"}:
        raise HTTPException(status_code=400, detail="format must be json or csv")

    query = db.query(AgentRun)
    if not _is_admin_role(request, user):
        query = query.filter(AgentRun.user_id == str(user.id))

    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for run in query.all():
        created = run.created_at
        month = created.strftime("%Y-%m") if created is not None else "unknown"
        model = (run.model or "unknown").strip() or "unknown"
        key = (month, model)
        bucket = buckets.setdefault(
            key,
            {
                "month": month,
                "model": model,
                "runs": 0,
                "totalCostUsd": Decimal(0),
                "totalCostAud": Decimal(0),
            },
        )
        bucket["runs"] += 1
        if run.cost_usd is not None:
            bucket["totalCostUsd"] += Decimal(str(run.cost_usd))
        if run.cost_aud is not None:
            bucket["totalCostAud"] += Decimal(str(run.cost_aud))

    ordered = sorted(buckets.values(), key=lambda row: (row["month"], row["model"]), reverse=False)
    ordered.sort(key=lambda row: row["month"], reverse=True)
    entries = [
        {
            "month": row["month"],
            "model": row["model"],
            "runs": row["runs"],
            "totalCostUsd": round(float(row["totalCostUsd"]), 4),
            "totalCostAud": round(float(row["totalCostAud"]), 4),
        }
        for row in ordered
    ]

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["month", "model", "runs", "totalCostUsd", "totalCostAud"])
        for row in entries:
            writer.writerow([
                _csv_safe(row["month"]),
                _csv_safe(row["model"]),
                row["runs"],
                f"{row['totalCostUsd']:.4f}",
                f"{row['totalCostAud']:.4f}",
            ])
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="cost-ledger.csv"'},
        )

    return {
        "entries": entries,
        "totals": {
            "runs": sum(row["runs"] for row in entries),
            "totalCostUsd": round(sum(row["totalCostUsd"] for row in entries), 4),
            "totalCostAud": round(sum(row["totalCostAud"] for row in entries), 4),
        },
    }


@router.get("/errors")
def list_system_errors(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    user: Any = Depends(get_current_user),
) -> dict[str, list[dict[str, Any]]]:
    """Recent error/failure ``AuditLog`` entries, scoped by user and redacted."""
    query = db.query(AuditLog).filter(
        or_(
            func.lower(AuditLog.action).like("%fail%"),
            func.lower(AuditLog.action).like("%error%"),
        )
    )
    if not _is_admin_role(request, user):
        query = query.filter(AuditLog.user_id == str(user.id))

    rows = (
        query.order_by(AuditLog.created_at.desc(), AuditLog.seq.desc())
        .limit(limit)
        .all()
    )
    errors = [
        {
            "id": row.id,
            "seq": row.seq,
            "action": _sanitize_ops_text(row.action or ""),
            "actor": _sanitize_ops_text(row.actor or ""),
            "entityType": _sanitize_ops_text(row.entity_type or ""),
            "entityId": _sanitize_ops_text(row.entity_id or ""),
            "traceId": row.trace_id,
            "runId": row.run_id,
            "details": _sanitize_ops_value(row.details if isinstance(row.details, dict) else {}),
            "createdAt": row.created_at.isoformat() if row.created_at is not None else None,
        }
        for row in rows
    ]
    return {"errors": errors}

"""Audit log router: GET only (append-only, hash-chained).

The Activity feed receives date, actor, action, detail (plus the
entity link) ONLY — trace ids, run ids and hash-chain fields
(prev_hash / hash) are internal and are never returned to the UI.
The hash chain itself stays intact in the DB (core/audit.py
compute_hash + verify_chain); chain integrity is exposed only as a
boolean summary at GET /api/v1/audit-log/integrity.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...core.audit import verify_chain
from ...core.database import get_db
from ...core.redaction import redact_dict, redact_text
from ...core.security import get_current_user
from ...models.models import Application, AuditLog, Job
from ...schemas import AuditIntegrityOut, AuditLogEntryOut, AuditLogPage, Pagination

router = APIRouter(tags=["Audit"])

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _is_admin(user: Any) -> bool:
    return str(getattr(user, "role", "user") or "user").lower() in ("owner", "admin")


def _csv_cell(value: Any) -> str:
    s = "" if value is None else str(value)
    if s and s[0] in _CSV_FORMULA_PREFIXES:
        return "'" + s
    return s


def _redacted_entry_dict(row: AuditLog) -> dict[str, Any]:
    details = redact_dict(dict(row.details or {}))
    created_at = row.created_at
    if created_at is not None and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return {
        "id": str(row.id),
        "seq": int(row.seq),
        "actor": redact_text(row.actor or ""),
        "action": redact_text(row.action or ""),
        "entityType": redact_text(row.entity_type or ""),
        "entityId": redact_text(row.entity_id or ""),
        "createdAt": created_at.isoformat() if created_at else None,
        "details": details,
    }


class AuditPurgeIn(BaseModel):
    olderThanDays: int = Field(ge=1)


@router.get("/api/v1/audit-log", response_model=AuditLogPage)
def get_audit_log(limit: int = Query(default=50, ge=1, le=100), cursor: str | None = None,
                  actor: str | None = None, action: str | None = None,
                  db: Session = Depends(get_db), user=Depends(get_current_user)):
    q = db.query(AuditLog).filter((AuditLog.user_id == user.id) | (AuditLog.user_id.is_(None)))
    if actor:
        q = q.filter(AuditLog.actor == actor)
    if action:
        q = q.filter(AuditLog.action == action)
    rows = q.order_by(AuditLog.seq.desc()).limit(limit).all()
    # Human subject for application rows: the Activity feed shows what
    # changed ("Application status changed to Interview — Software
    # Engineer, Acme Pty Ltd"), never a bare "Changed to Interview".
    app_ids = [r.entity_id for r in rows if r.entity_type == "application"]
    subjects: dict[str, str] = {}
    if app_ids:
        for app in (
            db.query(Application)
            .filter(Application.id.in_(app_ids), Application.user_id == user.id)
            .all()
        ):
            job = db.query(Job).filter(Job.id == app.job_id).first() if app.job_id else None
            subjects[app.id] = f"{job.title} — {job.company}" if job else "Application"
    # Fallback for stale rows: the application may have been wiped by a
    # re-seed, but the email behind the change usually survives — use
    # the email's subject line (or its linked application) as the subject.
    email_subjects: dict[str, str] = {}
    email_ids = []
    for r in rows:
        eid = (r.details or {}).get("email_id")
        if isinstance(eid, str):
            email_ids.append(eid)
    if email_ids:
        from ...models.models import Email
        for em in db.query(Email).filter(Email.id.in_(email_ids), Email.user_id == user.id).all():
            if em.application_id and em.application_id in subjects:
                email_subjects[em.id] = subjects[em.application_id]
            elif em.application_id:
                linked_app = (
                    db.query(Application)
                    .filter(Application.id == em.application_id, Application.user_id == user.id)
                    .first()
                )
                job = db.query(Job).filter(Job.id == linked_app.job_id).first() if linked_app and linked_app.job_id else None
                email_subjects[em.id] = f"{job.title} — {job.company}" if job else (em.subject or "Email update")
            elif em.subject:
                email_subjects[em.id] = em.subject
    items = []
    for r in rows:
        details = dict(r.details or {})
        if r.entity_id in subjects:
            details.setdefault("subject", subjects[r.entity_id])
        elif isinstance(details.get("email_id"), str) and details["email_id"] in email_subjects:
            details.setdefault("subject", email_subjects[details["email_id"]])
        elif isinstance(details.get("job_title"), str) and details["job_title"]:
            # Snapshot row (MED-5): the title/company were stored at
            # write time, so the feed still names the job after the
            # application is gone. Compose the display subject here
            # when the stored row carries only the structured fields.
            company = details.get("job_company")
            details.setdefault("subject", f"{details['job_title']} — {company}"
                               if isinstance(company, str) and company
                               else details["job_title"])
        elif r.entity_type == "application":
            # Orphaned row: the application is gone (wiped by a re-seed).
            # Say so plainly instead of rendering a subject-less change.
            # Only rows that predate the snapshot reach here — snapshot
            # rows carry job_title/subject in details (handled above)
            # and live rows are handled by the subjects lookup.
            details.setdefault("subject", "Application no longer available")
        elif isinstance(details.get("email_id"), str):
            details.setdefault("subject", "Email no longer available")
        items.append(AuditLogEntryOut(id=r.id, seq=r.seq, actor=r.actor,
                                      action=r.action, entityType=r.entity_type, entityId=r.entity_id,
                                      createdAt=r.created_at, details=details))
    valid, _detail = verify_chain(db)
    return AuditLogPage(items=items, pagination=Pagination(nextCursor=None, hasMore=False), chainValid=valid)


@router.get("/api/v1/audit-log/integrity", response_model=AuditIntegrityOut)
def get_audit_integrity(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Chain-integrity summary only: a boolean, no per-row hashes."""
    valid, _detail = verify_chain(db)
    return AuditIntegrityOut(auditChainValid=valid)


@router.get("/api/v1/audit-log/export")
def export_audit_log(
    format: str = Query(default="json", pattern="^(json|csv)$"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Export audit log entries as JSON or CSV (formula-safe, secrets redacted)."""
    q = db.query(AuditLog)
    if not _is_admin(user):
        q = q.filter((AuditLog.user_id == user.id) | (AuditLog.user_id.is_(None)))
    rows = q.order_by(AuditLog.seq.desc()).all()
    entries = [_redacted_entry_dict(r) for r in rows]
    if format == "json":
        return JSONResponse(
            content={"entries": entries},
            headers={"Content-Disposition": 'attachment; filename="audit-log.json"'},
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "seq", "actor", "action", "entityType", "entityId", "createdAt", "details"])
    for e in entries:
        writer.writerow([
            _csv_cell(e["id"]),
            _csv_cell(e["seq"]),
            _csv_cell(e["actor"]),
            _csv_cell(e["action"]),
            _csv_cell(e["entityType"]),
            _csv_cell(e["entityId"]),
            _csv_cell(e["createdAt"]),
            _csv_cell(json.dumps(e["details"], sort_keys=True, default=str)),
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'},
    )


@router.get("/api/v1/audit-log/stream")
def stream_audit_log(
    limit: int = Query(default=50, ge=1, le=200),
    once: bool = Query(default=True),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """SSE stream of recent redacted audit log entries."""
    q = db.query(AuditLog)
    if not _is_admin(user):
        q = q.filter((AuditLog.user_id == user.id) | (AuditLog.user_id.is_(None)))
    rows = q.order_by(AuditLog.seq.desc()).limit(limit).all()
    payloads = [_redacted_entry_dict(r) for r in reversed(rows)]

    def _iter():
        for entry in payloads:
            yield f"data: {json.dumps(entry, default=str)}\n\n"
        yield ": keepalive\n\n"
        if once:
            return

    return StreamingResponse(
        _iter(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/v1/audit-log/purge")
def purge_audit_log(
    body: AuditPurgeIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Delete audit log entries older than ``olderThanDays`` (owner/admin only)."""
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="Admin or owner role required")
    cutoff = datetime.now(UTC) - timedelta(days=body.olderThanDays)
    deleted = (
        db.query(AuditLog)
        .filter(AuditLog.created_at < cutoff)
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"deleted": int(deleted)}


@router.get("/api/v1/audit-log/{entry_id}", response_model=AuditLogEntryOut)
def get_audit_log_entry(
    entry_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Return a single redacted audit log entry (user-scoped unless admin/owner)."""
    row = db.query(AuditLog).filter(AuditLog.id == entry_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Audit log entry not found")
    if not _is_admin(user) and row.user_id is not None and row.user_id != user.id:
        raise HTTPException(status_code=404, detail="Audit log entry not found")
    data = _redacted_entry_dict(row)
    return AuditLogEntryOut(
        id=data["id"],
        seq=data["seq"],
        actor=data["actor"],
        action=data["action"],
        entityType=data["entityType"],
        entityId=data["entityId"],
        createdAt=row.created_at,
        details=data["details"],
    )

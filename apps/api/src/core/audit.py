"""Hash-chained append-only audit log (docs/observability/audit-log.md).

hash = SHA-256(prev_hash || seq || actor || action || entity_type ||
               entity_id || canonical(details) || created_at)
Genesis prev_hash = "GENESIS". No update/delete path exists in the app.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import text

from ..models.models import AuditLog
from .redaction import redact_dict


def _canonical(details: dict) -> str:
    return json.dumps(redact_dict(details or {}), sort_keys=True, default=str, separators=(",", ":"))


def compute_hash(prev_hash: str, seq: int, actor: str, action: str, entity_type: str,
                 entity_id: str, details: dict, created_at: datetime) -> str:
    payload = "|".join([prev_hash, str(seq), actor, action, entity_type, entity_id,
                        _canonical(details), created_at.isoformat()])
    return hashlib.sha256(payload.encode()).hexdigest()


def write_audit(db, *, actor: str, action: str, entity_type: str, entity_id: str,
                details: dict | None = None, trace_id=None, run_id=None, user_id=None) -> AuditLog:
    details = redact_dict(details or {})
    connection = db.connection()
    dialect = db.get_bind().dialect.name
    sqlite_savepoint = False
    sqlite_begin = False
    raw_connection = None
    if dialect == "sqlite":
        raw_connection = connection.connection.driver_connection
        if raw_connection.in_transaction:
            connection.exec_driver_sql("SAVEPOINT audit_seq_write")
            connection.exec_driver_sql("UPDATE audit_logs SET seq=seq WHERE 0")
            sqlite_savepoint = True
        else:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            sqlite_begin = True
    elif dialect == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(72839104)"))

    try:
        last = db.query(AuditLog).order_by(AuditLog.seq.desc()).first()
        seq = (last.seq + 1) if last else 1
        prev_hash = last.hash if last else "GENESIS"
        created_at = datetime.now(UTC)
        row = AuditLog(
            id=str(uuid.uuid4()), seq=seq, prev_hash=prev_hash, user_id=user_id,
            actor=actor, action=action, entity_type=entity_type, entity_id=str(entity_id),
            trace_id=trace_id, run_id=run_id, details=details, created_at=created_at,
        )
        row.hash = compute_hash(prev_hash, seq, actor, action, entity_type, str(entity_id), details, created_at)
        db.add(row)
        db.flush()
        if sqlite_savepoint:
            connection.exec_driver_sql("RELEASE SAVEPOINT audit_seq_write")
        return row
    except Exception:
        # A failure mid-write must not leave our savepoint (or our own
        # BEGIN IMMEDIATE) open on the connection, and must not mask the
        # original error.
        with contextlib.suppress(Exception):
            if sqlite_savepoint and raw_connection is not None and raw_connection.in_transaction:
                connection.exec_driver_sql("ROLLBACK TO SAVEPOINT audit_seq_write")
                connection.exec_driver_sql("RELEASE SAVEPOINT audit_seq_write")
            elif sqlite_begin and raw_connection is not None and raw_connection.in_transaction:
                connection.exec_driver_sql("ROLLBACK")
        raise


def verify_chain(db) -> tuple[bool, str]:
    rows = db.query(AuditLog).order_by(AuditLog.seq.asc()).all()
    prev = "GENESIS"
    for i, row in enumerate(rows, start=1):
        if row.seq != i or row.prev_hash != prev:
            return False, f"sequence break at seq={row.seq}"
        # SQLite returns naive datetimes; the hash was computed on the
        # UTC-aware instant, so normalise before re-computing.
        created_at = row.created_at
        if created_at is not None and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        expected = compute_hash(row.prev_hash, row.seq, row.actor, row.action,
                                row.entity_type, row.entity_id, row.details or {}, created_at)
        if expected != row.hash:
            return False, f"hash mismatch at seq={row.seq}"
        prev = row.hash
    return True, f"verified {len(rows)} entries"

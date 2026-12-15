"""0015_verified_submit_statuses — verified-submit application statuses and receipt fields.

Section 3.4:
- Extends ``applications.status`` CHECK constraint with ``'expired'``,
  ``'submission-unknown'``, and ``'waiting-for-user'`` (14 canonical statuses,
  named ``ck_applications_status``).
- Adds nullable ``submission_receipt_json`` (JSON) and
  ``confirmation_screenshot_key`` (VARCHAR(500)) columns to ``applications``.

SQLite FK safety: ``applications`` is referenced by 7 child tables
(``application_events``, ``emails``, ``interviews``, ``interview_prep``,
``follow_ups``, ``offers``, ``voice_sessions``). Rebuilding ``applications``
runs with ``PRAGMA legacy_alter_table=ON`` and ``PRAGMA foreign_keys=OFF``
(restored in ``finally``) so SQLite >= 3.26 never rewrites incoming child
foreign keys to ``_old`` / ``_new`` / temp table names.

Idempotent on both fresh DBs (0001 ``create_all``) and pre-0015 DBs.

Revision ID: 0015_verified_submit_statuses
Revises: 0014_qa_memories_and_agent_playbooks
Create Date: 2026-12-05
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable

import sqlalchemy as sa

from alembic import op

revision = "0015_verified_submit_statuses"
down_revision = "0014_qa_memories_and_agent_playbooks"
branch_labels = None
depends_on = None

_TMP_TABLE = "applications__v3_rebuild"
_CK_NAME = "ck_applications_status"
_NEW_STATUSES = ("expired", "submission-unknown", "waiting-for-user")

_STATUS_CHECK_11 = (
    "status IN ('applied','acknowledged','shortlisted','interview','offer',"
    "'rejected','withdrawn','no-response','pending-approval','draft','ready-to-submit')"
)
_STATUS_CHECK_14 = (
    "status IN ('applied','acknowledged','shortlisted','interview','offer',"
    "'rejected','withdrawn','no-response','pending-approval','draft','ready-to-submit',"
    "'expired','submission-unknown','waiting-for-user')"
)

_NAME_RE = re.compile(
    r'^(\s*CREATE\s+TABLE\s+)("[^"]+"|\'[^\']+\'|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)',
    re.IGNORECASE,
)
_STATUS_CHECK_RE = re.compile(
    r'(?:CONSTRAINT\s+(?:"[^"]+"|[A-Za-z_]\w*)\s+)?CHECK\s*\(\s*status\s+IN\s*\([^)]+\)\s*\)',
    re.IGNORECASE | re.DOTALL,
)
_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)

_COLUMNS: tuple[tuple[str, Callable[[], sa.Column]], ...] = (
    ("submission_receipt_json", lambda: sa.Column("submission_receipt_json", sa.JSON(), nullable=True)),
    ("confirmation_screenshot_key", lambda: sa.Column("confirmation_screenshot_key", sa.String(500), nullable=True)),
)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _column_names(bind, table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns(table)}


def _create_sql(bind, table: str) -> str | None:
    row = bind.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).first()
    return row[0] if row else None


def _rebuild_sqlite_applications(bind, new_create_sql: str) -> None:
    """Rebuild ``applications`` with ``new_create_sql``, preserving rows & indexes."""
    raw = getattr(getattr(bind, "connection", None), "dbapi_connection", None)
    if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
        # PRAGMA foreign_keys is a no-op inside an active SQLite transaction.
        raw.commit()

    bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
    bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        columns = [
            row[1]
            for row in bind.exec_driver_sql(f"PRAGMA table_info({_quote('applications')})")
        ]
        index_sql = [
            row[0]
            for row in bind.exec_driver_sql(
                "SELECT sql FROM sqlite_master "
                "WHERE type='index' AND tbl_name='applications' AND sql IS NOT NULL"
            )
        ]
        tmp_sql = _NAME_RE.sub(
            lambda m: m.group(1) + _quote(_TMP_TABLE), new_create_sql, count=1
        )
        bind.exec_driver_sql(f"DROP TABLE IF EXISTS {_quote(_TMP_TABLE)}")
        bind.exec_driver_sql(tmp_sql)
        col_list = ", ".join(_quote(c) for c in columns)
        bind.exec_driver_sql(
            f"INSERT INTO {_quote(_TMP_TABLE)} ({col_list}) "
            f"SELECT {col_list} FROM {_quote('applications')}"
        )
        bind.exec_driver_sql(f"DROP TABLE {_quote('applications')}")
        bind.exec_driver_sql(
            f"ALTER TABLE {_quote(_TMP_TABLE)} RENAME TO {_quote('applications')}"
        )
        for sql in index_sql:
            bind.exec_driver_sql(sql)
    finally:
        if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
            raw.commit()
        bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")
        bind.exec_driver_sql("PRAGMA foreign_keys=ON")


def _verify_sqlite_integrity(bind) -> None:
    if bind.dialect.name != "sqlite":
        return
    stale = [
        (name, token)
        for name, sql in bind.exec_driver_sql(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
        ).fetchall()
        for token in _STALE_TOKEN_RE.findall(sql)
    ]
    if stale:
        raise RuntimeError(f"0015: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0015: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "applications"):
        _verify_sqlite_integrity(bind)
        return

    existing_cols = _column_names(bind, "applications")
    for col_name, make_col in _COLUMNS:
        if col_name not in existing_cols:
            op.add_column("applications", make_col())
            existing_cols.add(col_name)

    if bind.dialect.name == "sqlite":
        create_sql = _create_sql(bind, "applications")
        if create_sql:
            match = _STATUS_CHECK_RE.search(create_sql)
            if match and any(s not in match.group(0) for s in _NEW_STATUSES):
                updated_sql = _STATUS_CHECK_RE.sub(
                    f"CONSTRAINT {_CK_NAME} CHECK ({_STATUS_CHECK_14})",
                    create_sql,
                    count=1,
                )
                _rebuild_sqlite_applications(bind, updated_sql)
        _verify_sqlite_integrity(bind)
        return

    # Non-SQLite (PostgreSQL): update status CHECK constraint idempotently.
    insp = sa.inspect(bind)
    existing_cks = insp.get_check_constraints("applications")
    status_cks = [
        ck for ck in existing_cks
        if ck.get("name") == _CK_NAME or "status" in (ck.get("sqltext") or "").lower()
    ]
    needs_ck = not any(
        all(s in (ck.get("sqltext") or "") for s in _NEW_STATUSES)
        for ck in status_cks
    )
    if needs_ck:
        for ck in status_cks:
            if ck.get("name"):
                op.drop_constraint(ck["name"], "applications", type_="check")
        op.create_check_constraint(_CK_NAME, "applications", _STATUS_CHECK_14)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "applications"):
        _verify_sqlite_integrity(bind)
        return

    if bind.dialect.name == "sqlite":
        raw = getattr(getattr(bind, "connection", None), "dbapi_connection", None)
        existing_cols = _column_names(bind, "applications")
        to_drop = [col_name for col_name, _ in reversed(_COLUMNS) if col_name in existing_cols]
        if to_drop:
            if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
                raw.commit()
            bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
            bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
            try:
                with op.batch_alter_table("applications") as batch_op:
                    for col_name in to_drop:
                        batch_op.drop_column(col_name)
            finally:
                if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
                    raw.commit()
                bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")
                bind.exec_driver_sql("PRAGMA foreign_keys=ON")

        create_sql = _create_sql(bind, "applications")
        if create_sql:
            match = _STATUS_CHECK_RE.search(create_sql)
            if match and any(s in match.group(0) for s in _NEW_STATUSES):
                reverted_sql = _STATUS_CHECK_RE.sub(
                    f"CHECK ({_STATUS_CHECK_11})",
                    create_sql,
                    count=1,
                )
                _rebuild_sqlite_applications(bind, reverted_sql)
        _verify_sqlite_integrity(bind)
        return

    insp = sa.inspect(bind)
    for ck in insp.get_check_constraints("applications"):
        if (
            ck.get("name") == _CK_NAME
            or any(s in (ck.get("sqltext") or "") for s in _NEW_STATUSES)
        ) and ck.get("name"):
            op.drop_constraint(ck["name"], "applications", type_="check")
    op.create_check_constraint("ck_applications_status", "applications", _STATUS_CHECK_11)

    existing_cols = _column_names(bind, "applications")
    for col_name, _ in reversed(_COLUMNS):
        if col_name in existing_cols:
            op.drop_column("applications", col_name)

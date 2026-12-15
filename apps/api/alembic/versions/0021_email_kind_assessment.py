"""0021_email_kind_assessment — allow 'assessment' in emails.kind.

Widens the ``emails.kind`` CHECK constraint to match ``models.Email`` (adds
``'assessment'`` between ``'shortlist'`` and ``'interview'``). Idempotent on
fresh DBs (0001 ``create_all`` already reflects the current models) and on
upgraded pre-0021 DBs. On SQLite the table DDL from ``sqlite_master`` is
rebuilt directly (matching ``0015_verified_submit_statuses``) so prior
``ALTER TABLE ADD COLUMN`` clauses never trigger SQLAlchemy reflection quirks.

Revision ID: 0021_email_kind_assessment
Revises: 0020_application_soft_delete_notes_tags
Create Date: 2026-12-16
"""
from __future__ import annotations

import re
import sqlite3

import sqlalchemy as sa

from alembic import op

revision = "0021_email_kind_assessment"
down_revision = "0020_application_soft_delete_notes_tags"
branch_labels = None
depends_on = None

_TMP_TABLE = "emails__v3_rebuild"
_CK_NAME = "ck_emails_kind"

_KIND_WITH_ASSESSMENT = (
    "kind IN ('acknowledgement','shortlist','assessment','interview','offer',"
    "'rejection','follow-up','other')"
)
_KIND_WITHOUT_ASSESSMENT = (
    "kind IN ('acknowledgement','shortlist','interview','offer',"
    "'rejection','follow-up','other')"
)

_NAME_RE = re.compile(
    r'^(\s*CREATE\s+TABLE\s+)("[^"]+"|\'[^\']+\'|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)',
    re.IGNORECASE,
)
_KIND_CHECK_RE = re.compile(
    r'(?:CONSTRAINT\s+(?:"[^"]+"|[A-Za-z_]\w*)\s+)?CHECK\s*\(\s*kind\s+IN\s*\([^)]+\)\s*\)',
    re.IGNORECASE | re.DOTALL,
)
_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _create_sql(bind, table: str) -> str | None:
    row = bind.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).first()
    return row[0] if row else None


def _kind_checks(bind) -> list[dict]:
    return [
        ck
        for ck in sa.inspect(bind).get_check_constraints("emails")
        if "kind" in (ck.get("sqltext") or "").lower()
    ]


def _rebuild_sqlite_emails(bind, new_create_sql: str) -> None:
    """Rebuild ``emails`` with ``new_create_sql``, preserving rows & indexes."""
    raw = getattr(getattr(bind, "connection", None), "dbapi_connection", None)
    if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
        raw.commit()

    bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
    bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        columns = [
            row[1]
            for row in bind.exec_driver_sql(f"PRAGMA table_info({_quote('emails')})")
        ]
        index_sql = [
            row[0]
            for row in bind.exec_driver_sql(
                "SELECT sql FROM sqlite_master "
                "WHERE type='index' AND tbl_name='emails' AND sql IS NOT NULL"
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
            f"SELECT {col_list} FROM {_quote('emails')}"
        )
        bind.exec_driver_sql(f"DROP TABLE {_quote('emails')}")
        bind.exec_driver_sql(
            f"ALTER TABLE {_quote(_TMP_TABLE)} RENAME TO {_quote('emails')}"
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
        raise RuntimeError(f"0021: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0021: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def _update_kind_check(bind, *, with_assessment: bool) -> None:
    kind_check = _KIND_WITH_ASSESSMENT if with_assessment else _KIND_WITHOUT_ASSESSMENT
    if bind.dialect.name == "sqlite":
        create_sql = _create_sql(bind, "emails")
        if not create_sql:
            return
        match = _KIND_CHECK_RE.search(create_sql)
        if not match:
            return
        has_assessment = "assessment" in match.group(0).lower()
        if with_assessment == has_assessment:
            return
        updated_sql = _KIND_CHECK_RE.sub(
            f"CONSTRAINT {_CK_NAME} CHECK ({kind_check})", create_sql, count=1
        )
        _rebuild_sqlite_emails(bind, updated_sql)
        return

    with op.batch_alter_table("emails") as batch_op:
        for ck in _kind_checks(bind):
            if ck.get("name"):
                batch_op.drop_constraint(ck["name"], type_="check")
        batch_op.create_check_constraint(_CK_NAME, kind_check)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "emails"):
        _verify_sqlite_integrity(bind)
        return
    _update_kind_check(bind, with_assessment=True)
    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "emails"):
        _verify_sqlite_integrity(bind)
        return
    _update_kind_check(bind, with_assessment=False)
    _verify_sqlite_integrity(bind)

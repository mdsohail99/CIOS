"""0024_document_version_selection — per-job selected flag on resumes & cover letters.

Adds ``selected`` (BOOLEAN NOT NULL DEFAULT false) to ``resumes`` and
``cover_letters``. Idempotent on fresh ``0001 -> head`` and upgraded pre-0024 DBs.

Revision ID: 0024_document_version_selection
Revises: 0023_tailoring_history_and_crm_activity
Create Date: 2026-12-23
"""
from __future__ import annotations

import re
import sqlite3

import sqlalchemy as sa

from alembic import op

revision = "0024_document_version_selection"
down_revision = "0023_tailoring_history_and_crm_activity"
branch_labels = None
depends_on = None

_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)
_TABLES = ("resumes", "cover_letters")


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _column_names(bind, table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns(table)}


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
        raise RuntimeError(f"0024: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0024: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def upgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        if not _has_table(bind, table):
            continue
        if "selected" not in _column_names(bind, table):
            op.add_column(
                table,
                sa.Column("selected", sa.Boolean(), nullable=False, server_default=sa.false()),
            )
    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    raw = getattr(getattr(bind, "connection", None), "dbapi_connection", None) if is_sqlite else None
    if is_sqlite:
        if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
            raw.commit()
        bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        for table in reversed(_TABLES):
            if not _has_table(bind, table):
                continue
            if "selected" in _column_names(bind, table):
                with op.batch_alter_table(table) as batch_op:
                    batch_op.drop_column("selected")
    finally:
        if is_sqlite:
            if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
                raw.commit()
            bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")
    _verify_sqlite_integrity(bind)

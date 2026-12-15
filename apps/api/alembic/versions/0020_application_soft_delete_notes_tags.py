"""0020_application_soft_delete_notes_tags — soft-delete Trash, notes & tags on applications.

Adds ``deleted_at`` (nullable TIMESTAMPTZ), ``notes_json`` (JSON list),
``tags_json`` (JSON list), and index ``ix_applications_user_deleted`` on
``applications(user_id, deleted_at)``. Idempotent on fresh and upgraded DBs.

Revision ID: 0020_application_soft_delete_notes_tags
Revises: 0019_input_requests_and_rules
Create Date: 2026-12-10
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable

import sqlalchemy as sa

from alembic import op

revision = "0020_application_soft_delete_notes_tags"
down_revision = "0019_input_requests_and_rules"
branch_labels = None
depends_on = None

_INDEX_NAME = "ix_applications_user_deleted"
_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)

_COLUMNS: tuple[tuple[str, Callable[[], sa.Column]], ...] = (
    ("deleted_at", lambda: sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)),
    ("notes_json", lambda: sa.Column("notes_json", sa.JSON(), nullable=False, server_default="[]")),
    ("tags_json", lambda: sa.Column("tags_json", sa.JSON(), nullable=False, server_default="[]")),
)


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _column_names(bind, table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    return {idx["name"] for idx in sa.inspect(bind).get_indexes(table) if idx.get("name")}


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
        raise RuntimeError(f"0020: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0020: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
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

    if _INDEX_NAME not in _index_names(bind, "applications"):
        op.create_index(_INDEX_NAME, "applications", ["user_id", "deleted_at"], unique=False)

    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "applications"):
        _verify_sqlite_integrity(bind)
        return

    if _INDEX_NAME in _index_names(bind, "applications"):
        op.drop_index(_INDEX_NAME, table_name="applications")

    existing_cols = _column_names(bind, "applications")
    to_drop = [col_name for col_name, _ in reversed(_COLUMNS) if col_name in existing_cols]
    if to_drop:
        is_sqlite = bind.dialect.name == "sqlite"
        raw = getattr(getattr(bind, "connection", None), "dbapi_connection", None) if is_sqlite else None
        if is_sqlite:
            if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
                raw.commit()
            bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
            bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            with op.batch_alter_table("applications") as batch_op:
                for col_name in to_drop:
                    batch_op.drop_column(col_name)
        finally:
            if is_sqlite:
                if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
                    raw.commit()
                bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")
                bind.exec_driver_sql("PRAGMA foreign_keys=ON")

    _verify_sqlite_integrity(bind)

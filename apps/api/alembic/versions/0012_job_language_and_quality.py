"""0012_job_language_and_quality — add language, quality_status, and expires_at to jobs.

Serves both Section 1.3 (job language detection & filtering) and Section 1.4
(scam/quality status & posting expiry timestamp) in one idempotent migration:
- ``jobs.language``: nullable VARCHAR(10) (ISO 639-1 tag, e.g. "en", "de")
- ``jobs.quality_status``: nullable VARCHAR(30) ("clean" / "warning" / "flagged" / "expired")
- ``jobs.expires_at``: nullable TIMESTAMPTZ / DateTime(timezone=True)
- ``ix_jobs_language``: non-unique index on ``jobs(language)``

Idempotent on both fresh DBs (where 0001 ``create_all`` creates the columns
and index from models.py) and upgraded pre-0012 DBs.

Revision ID: 0012_job_language_and_quality
Revises: 0011_fix_jobs_fk
Create Date: 2026-12-03
"""
from __future__ import annotations

import re
from collections.abc import Callable

import sqlalchemy as sa

from alembic import op

revision = "0012_job_language_and_quality"
down_revision = "0011_fix_jobs_fk"
branch_labels = None
depends_on = None

_STALE_TOKEN_RE = re.compile(r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b")
_INDEX_NAME = "ix_jobs_language"

_COLUMN_FACTORIES: tuple[tuple[str, Callable[[], sa.Column]], ...] = (
    ("language", lambda: sa.Column("language", sa.String(10), nullable=True)),
    ("quality_status", lambda: sa.Column("quality_status", sa.String(30), nullable=True)),
    ("expires_at", lambda: sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)),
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
        raise RuntimeError(f"0012: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0012: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "jobs"):
        existing_cols = _column_names(bind, "jobs")
        for col_name, make_column in _COLUMN_FACTORIES:
            if col_name not in existing_cols:
                op.add_column("jobs", make_column())
                existing_cols.add(col_name)

        if "language" in existing_cols and _INDEX_NAME not in _index_names(bind, "jobs"):
            op.create_index(_INDEX_NAME, "jobs", ["language"], unique=False)

    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "jobs"):
        return

    if _INDEX_NAME in _index_names(bind, "jobs"):
        op.drop_index(_INDEX_NAME, table_name="jobs")

    existing_cols = _column_names(bind, "jobs")
    to_drop = [col_name for col_name, _ in reversed(_COLUMN_FACTORIES) if col_name in existing_cols]
    if to_drop:
        is_sqlite = bind.dialect.name == "sqlite"
        if is_sqlite:
            bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
            bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            with op.batch_alter_table("jobs") as batch_op:
                for col_name in to_drop:
                    batch_op.drop_column(col_name)
        finally:
            if is_sqlite:
                bind.exec_driver_sql("PRAGMA foreign_keys=ON")
                bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")

    _verify_sqlite_integrity(bind)

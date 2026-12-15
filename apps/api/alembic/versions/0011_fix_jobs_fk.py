"""0011_fix_jobs_fk — repair FKs left pointing at ``jobs_migration_old``.

Why this exists: on SQLite, the pre-V3 history renamed ``jobs`` to
``jobs_migration_old`` and created a fresh ``jobs`` table. SQLite rewrote the
incoming foreign keys in ``resumes``, ``cover_letters``, ``job_skills`` and
``applications`` to the old table name — a table that no longer exists — so
every write against those tables fails once FKs are enforced, and the schema
lies about its own shape. The same history left a unique index on
``profiles.user_id`` behind on some installs (SQLite cannot ``DROP`` an
implicit autoindex), which blocks the multi-profile model.

What this does (SQLite only; PostgreSQL never had the ``*_old`` tables):
- Rebuilds the four affected tables from their own stored DDL with the stale
  reference retargeted to the base table, copying every row.
- Rebuilds ``profiles`` only when a unique index on ``user_id`` still exists,
  keeping every row and the non-unique ``ix_profiles_user_id``.
- Child tables are never touched: ``PRAGMA legacy_alter_table=ON`` stops
  SQLite from rewriting their references during the rename dance.
- Leaves the DB in WAL mode with FK enforcement on and asserts
  ``PRAGMA foreign_key_check`` is empty.

Idempotent: a database that is already clean is inspected and left alone.

Revision ID: 0011_fix_jobs_fk
Revises: 0010_multi_profile_and_profile_resumes
Create Date: 2026-12-03
"""
from __future__ import annotations

import re
import sqlite3

from alembic import op

revision = "0011_fix_jobs_fk"
down_revision = "0010_multi_profile_and_profile_resumes"
branch_labels = None
depends_on = None

# Suffixes left on table names by earlier rename-based migrations. Longest
# first so ``_migration_old`` is not truncated to ``_migration``.
_STALE_SUFFIXES = ("_migration_old", "_old", "_new")
# Tables whose own DDL carries the stale reference.
_REPAIR = ("resumes", "cover_letters", "job_skills", "applications")
_TMP_SUFFIX = "__v3_rebuild"

_NAME_RE = re.compile(
    r'^(\s*CREATE\s+TABLE\s+)("[^"]+"|\'[^\']+\'|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)',
    re.IGNORECASE,
)
_REF_RE = re.compile(
    r'REFERENCES\s+("[^"]+"|\'[^\']+\'|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)',
    re.IGNORECASE,
)
_STALE_TOKEN_RE = re.compile(r'[A-Za-z_][\w$]*_(?:migration_old|old|new)\b')


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _table_names(bind) -> set[str]:
    rows = bind.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


def _create_sql(bind, table: str) -> str | None:
    row = bind.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).first()
    return row[0] if row else None


def _retarget(sql: str, tables: set[str]) -> str:
    """Point every ``REFERENCES <x>_old`` at ``x`` when ``x`` exists."""

    def sub(match: re.Match[str]) -> str:
        ident = match.group(1).strip('"\'`[]')
        for suffix in _STALE_SUFFIXES:
            base = ident[: -len(suffix)] if ident.endswith(suffix) else ""
            if base and base in tables:
                return f"REFERENCES {_quote(base)}"
        return match.group(0)

    return _REF_RE.sub(sub, sql)


def _rebuild(bind, table: str, create_sql: str, *, keep_index=lambda sql: True) -> None:
    """Create ``table`` afresh from ``create_sql``, copy rows, swap it in."""
    tmp = table + _TMP_SUFFIX
    columns = [row[1] for row in bind.exec_driver_sql(f"PRAGMA table_info({_quote(table)})")]
    index_sql = [
        row[0] for row in bind.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
            (table,),
        )
    ]
    new_sql = _NAME_RE.sub(lambda m: m.group(1) + _quote(tmp), create_sql, count=1)
    bind.exec_driver_sql(f"DROP TABLE IF EXISTS {_quote(tmp)}")
    bind.exec_driver_sql(new_sql)
    col_list = ", ".join(_quote(c) for c in columns)
    bind.exec_driver_sql(
        f"INSERT INTO {_quote(tmp)} ({col_list}) SELECT {col_list} FROM {_quote(table)}"
    )
    bind.exec_driver_sql(f"DROP TABLE {_quote(table)}")
    bind.exec_driver_sql(f"ALTER TABLE {_quote(tmp)} RENAME TO {_quote(table)}")
    for sql in index_sql:
        if keep_index(sql):
            bind.exec_driver_sql(sql)


def _unique_indexes_on(bind, table: str, column: str) -> list[tuple[str, str]]:
    """``(index_name, origin)`` for every unique index over ``[column]``."""
    found: list[tuple[str, str]] = []
    for row in bind.exec_driver_sql(f"PRAGMA index_list({_quote(table)})").fetchall():
        name, unique, origin = row[1], row[2], row[3]
        cols = [r[2] for r in bind.exec_driver_sql(f"PRAGMA index_info({_quote(name)})")]
        if unique and cols == [column]:
            found.append((name, origin))
    return found


def _drop_unique_user_id(bind) -> None:
    """Remove the leftover unique index on ``profiles.user_id``, keep rows."""
    if "profiles" not in _table_names(bind):
        return
    for name, origin in _unique_indexes_on(bind, "profiles", "user_id"):
        if origin == "c":  # an explicit CREATE [UNIQUE] INDEX: droppable
            bind.exec_driver_sql(f"DROP INDEX IF EXISTS {_quote(name)}")
    if not _unique_indexes_on(bind, "profiles", "user_id"):
        return
    # Implicit autoindex (inline UNIQUE in the DDL): only a rebuild can
    # remove it. Take the shape from the model, which is the source of
    # truth for this table since 0010.
    from sqlalchemy.schema import CreateTable

    from src.models.models import Profile

    model = Profile.__table__
    db_columns = {row[1] for row in bind.exec_driver_sql("PRAGMA table_info('profiles')")}
    unknown = db_columns - {c.name for c in model.columns}
    if unknown:
        raise RuntimeError(
            f"0011: refusing to rebuild profiles, unknown column(s) {sorted(unknown)}"
        )
    _rebuild(
        bind,
        "profiles",
        str(CreateTable(model).compile(dialect=bind.dialect)),
        keep_index=lambda sql: not (
            "UNIQUE" in sql.upper() and "USER_ID" in sql.upper()
        ),
    )


def _stale_identifiers(bind) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    for name, sql in bind.exec_driver_sql(
        "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
    ).fetchall():
        for token in _STALE_TOKEN_RE.findall(sql):
            hits.append((name, token))
    return hits


def _enable_wal(raw: sqlite3.Connection) -> None:
    """Switch the file to WAL: journals must survive a crash, not just a close."""
    db_list = raw.execute("PRAGMA database_list").fetchall()
    if not db_list or not db_list[0][2]:
        return  # in-memory database: journal modes other than MEMORY do not apply
    mode = raw.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if str(mode).lower() != "wal":
        raise RuntimeError(f"0011: could not switch to WAL (journal_mode={mode})")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        return  # PostgreSQL never had the *_old tables or the unique index

    tables = _table_names(bind)
    # legacy_alter_table=ON keeps SQLite from rewriting the REFERENCES in the
    # 8 child tables while we drop/rename their parents.
    bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
    bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        for table in _REPAIR:
            sql = _create_sql(bind, table)
            if sql is None:
                continue
            fixed = _retarget(sql, tables)
            if fixed != sql:
                _rebuild(bind, table, fixed)
        _drop_unique_user_id(bind)
    finally:
        bind.exec_driver_sql("PRAGMA foreign_keys=ON")
        bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")

    stale = _stale_identifiers(bind)
    if stale:
        raise RuntimeError(f"0011: stale table reference(s) survived: {stale[:5]}")

    raw = bind.connection.dbapi_connection
    if isinstance(raw, sqlite3.Connection):
        if raw.in_transaction:
            # PRAGMA journal_mode is a no-op inside a transaction.
            raw.commit()
        violations = raw.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(
                f"0011: foreign_key_check found {len(violations)} violation(s): "
                f"{violations[:5]}"
            )
        _enable_wal(raw)


def downgrade() -> None:
    # A repair, not a schema change: re-creating the stale FKs would
    # reintroduce the corruption. Data and schema are already correct.
    pass

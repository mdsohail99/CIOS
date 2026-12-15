"""0005_currency_per_user — currency becomes a per-user setting.

- New columns on ``settings``: ``currency`` (explicit ISO 4217 choice,
  NULL = derive from locale), ``locale`` (BCP 47 tag, NULL = browser /
  runtime default), ``hours_per_week`` (working week for hourly/daily
  -> yearly pay conversion, default 40). No country's values are
  defaulted anywhere.
- ``jobs.salary_currency``: the ``salary_currency = 'AUD'`` CHECK
  constraint is dropped (it made non-AUD salaries impossible to
  store) and the column becomes nullable — a listing whose source
  states no currency stores NULL, never a guessed currency.
- ``salary_insights`` / ``offers`` keep their columns; only the
  Python-side ``default="AUD"`` is gone from the models (no DDL).

SQLite cannot drop an unnamed CHECK constraint, so the jobs table is
rebuilt from the current model metadata (rename old table, create the
new one, copy rows, drop old) — the same steps Alembic's batch mode
performs, but driven by the reflected table so the unnamed constraint
is simply not re-created. Foreign keys are disabled around the
rebuild on SQLite and verified afterwards; on PostgreSQL the rename
preserves the table OID, so referencing tables keep working.

Fresh-DB safety (as in 0004): 0001 runs ``create_all`` from the
current models, which already have the new schema — so on a fresh
database every step below is a no-op and the migration converges.

Revision ID: 0005_currency_per_user
Revises: 0004_persistent_revocation_and_timezone
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_currency_per_user"
down_revision = "0004_persistent_revocation_and_timezone"
branch_labels = None
depends_on = None


def _has_table(table: str) -> bool:
    return table in sa.inspect(op.get_bind()).get_table_names()


def _has_column(table: str, column: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return column in {c["name"] for c in insp.get_columns(table)}


def _aud_check_present() -> bool:
    insp = sa.inspect(op.get_bind())
    return any("salary_currency" in (c.get("sqltext") or "")
               for c in insp.get_check_constraints("jobs"))


def _currency_nullable() -> bool:
    insp = sa.inspect(op.get_bind())
    col = next((c for c in insp.get_columns("jobs") if c["name"] == "salary_currency"), None)
    return bool(col and col["nullable"])


def _rebuild_jobs(bind, *, nullable: bool, aud_check: bool) -> None:
    """Rebuild ``jobs`` from the model metadata with the requested
    salary_currency nullability and (optionally) the AUD check
    constraint. Rows are copied verbatim; the old table is dropped
    only after the copy. Foreign keys are off around the rebuild on
    SQLite and checked afterwards."""
    from src.models.models import Job

    dialect = bind.dialect.name
    # Reflect the live table for its column list (the copy source).
    old = sa.Table("jobs", sa.MetaData(), autoload_with=bind)
    columns = [c.name for c in old.columns]
    col_list = ", ".join(f'"{c}"' for c in columns)

    # The new table: the current model, with salary_currency
    # nullability overridden and the AUD check added back only for
    # a downgrade.
    new_table = Job.__table__.to_metadata(sa.MetaData())
    new_table.columns["salary_currency"].nullable = nullable
    if aud_check:
        new_table.append_constraint(
            sa.CheckConstraint("salary_currency = 'AUD'"))

    if dialect == "sqlite":
        bind.execute(sa.text("PRAGMA foreign_keys=OFF"))
    try:
        op.rename_table("jobs", "jobs_migration_old")
        # The renamed table keeps its indexes; drop them now, or the
        # new table's same-named indexes fail to create.
        for idx in old.indexes:
            bind.execute(sa.text(f'DROP INDEX IF EXISTS "{idx.name}"'))
        new_table.create(bind=bind)
        bind.execute(sa.text(
            f'INSERT INTO jobs ({col_list}) SELECT {col_list} FROM jobs_migration_old'))
        op.drop_table("jobs_migration_old")
    finally:
        if dialect == "sqlite":
            bind.execute(sa.text("PRAGMA foreign_keys=ON"))
            violations = bind.execute(sa.text("PRAGMA foreign_key_check")).fetchall()
            if violations:
                raise RuntimeError(f"foreign_key_check failed after jobs rebuild: {violations}")


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table("settings"):
        if not _has_column("settings", "currency"):
            op.add_column("settings", sa.Column("currency", sa.String(3), nullable=True))
        if not _has_column("settings", "locale"):
            op.add_column("settings", sa.Column("locale", sa.String(20), nullable=True))
        if not _has_column("settings", "hours_per_week"):
            op.add_column("settings", sa.Column("hours_per_week", sa.Integer(),
                                                server_default="40", nullable=False))
    if _has_table("jobs") and (_aud_check_present() or not _currency_nullable()):
        _rebuild_jobs(bind, nullable=True, aud_check=False)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table("jobs") and (not _aud_check_present() or _currency_nullable()):
        # Pre-flight: refuse BEFORE any DDL when a non-AUD or NULL
        # currency is stored — re-imposing the AUD-only constraint on
        # such data would fail mid-rebuild and leave a half-migrated
        # table. A downgrade is only possible on AUD-only data.
        rows = bind.execute(sa.text(
            "SELECT COUNT(*) FROM jobs WHERE salary_currency IS NULL OR salary_currency <> 'AUD'")).scalar()
        if rows:
            raise RuntimeError(
                f"Cannot downgrade: {rows} job(s) have a non-AUD or unknown salary currency; "
                "the AUD-only constraint cannot be re-imposed on them.")
        _rebuild_jobs(bind, nullable=False, aud_check=True)
    if _has_table("settings"):
        for column in ("hours_per_week", "locale", "currency"):
            if _has_column("settings", column):
                op.drop_column("settings", column)

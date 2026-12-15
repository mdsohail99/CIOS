"""0002_settings_auto_stop_min_match — add Settings.auto_stopped (instant
stop, spec §4) and Settings.min_match (stored default minimum match
score). Real submission is not a setting and lives nowhere in the
database (owner decision 2026-12-01, ADR-026).

Revision ID: 0002_settings_auto_stop_min_match
Revises: 0001_initial
Create Date: 2026-11-30
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_settings_auto_stop_min_match"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    """True when the column already exists (fresh-DB safety).

    The 0001 baseline runs ``Base.metadata.create_all`` from the current
    models, which already declare ``auto_stopped`` / ``min_match`` — so
    on a fresh database the columns exist before 0002 runs and a plain
    ``add_column`` fails with "duplicate column name". On a database
    created at 0001 time they are missing and must be added. Check
    first so both paths converge on the same schema.
    """
    insp = sa.inspect(op.get_bind())
    return column in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_column("settings", "auto_stopped"):
        op.add_column("settings", sa.Column("auto_stopped", sa.Boolean(), nullable=False,
                                            server_default=sa.false()))
    if not _has_column("settings", "min_match"):
        op.add_column("settings", sa.Column("min_match", sa.Integer(), nullable=True))


def downgrade() -> None:
    # SQLite refuses a plain DROP COLUMN when a CHECK constraint
    # references the column (settings has one on min_match), so use
    # batch mode (table rebuild). Batch mode drops constraints that
    # reference only the dropped column along with it.
    if _has_column("settings", "min_match") or _has_column("settings", "auto_stopped"):
        with op.batch_alter_table("settings") as batch_op:
            if _has_column("settings", "min_match"):
                batch_op.drop_column("min_match")
            if _has_column("settings", "auto_stopped"):
                batch_op.drop_column("auto_stopped")

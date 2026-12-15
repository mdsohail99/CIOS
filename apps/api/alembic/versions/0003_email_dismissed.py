"""0003_email_dismissed — add Email.dismissed (QA round 5).

Dismissing an email update only set confirmed=False — the value the row
already had — while the queue lists rows where confirmed is False, so a
dismissed update was re-listed forever. Dismiss now sets dismissed=True
and the queue excludes dismissed rows. Terminal state: a dismissed row
can neither be confirmed nor dismissed again.

Revision ID: 0003_email_dismissed
Revises: 0002_settings_auto_stop_min_match
Create Date: 2026-11-30
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_email_dismissed"
down_revision = "0002_settings_auto_stop_min_match"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    """True when the column already exists (fresh-DB safety).

    The 0001 baseline runs ``Base.metadata.create_all`` from the current
    models, which already declare ``dismissed`` — so on a fresh database
    the column exists before 0003 runs and a plain ``add_column`` fails
    with "duplicate column name". On a database created at 0001/0002
    time it is missing and must be added. Check first so both paths
    converge on the same schema.
    """
    insp = sa.inspect(op.get_bind())
    return column in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_column("emails", "dismissed"):
        op.add_column("emails", sa.Column("dismissed", sa.Boolean(), nullable=False,
                                          server_default=sa.false()))


def downgrade() -> None:
    if _has_column("emails", "dismissed"):
        with op.batch_alter_table("emails") as batch_op:
            batch_op.drop_column("dismissed")

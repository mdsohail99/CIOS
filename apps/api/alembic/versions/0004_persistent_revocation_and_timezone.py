"""0004_persistent_revocation_and_timezone — persistent refresh-token
revocation + per-user timezone.

- New table ``revoked_refresh_tokens``: refresh-token revocation moves
  out of the in-memory ``REVOKED_REFRESH_TOKENS`` set (which a restart
  forgot) into the database. Only the SHA-256 hash of a token is
  stored, never the token itself.
- New column ``profiles.timezone``: the user's IANA timezone for the
  prepared-applications cap day. NULL = UTC default; never a
  hardcoded city.

Revision ID: 0004_persistent_revocation_and_timezone
Revises: 0003_email_dismissed
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_persistent_revocation_and_timezone"
down_revision = "0003_email_dismissed"
branch_labels = None
depends_on = None


def _has_table(table: str) -> bool:
    return table in sa.inspect(op.get_bind()).get_table_names()


def _has_column(table: str, column: str) -> bool:
    """True when the column already exists (fresh-DB safety).

    The 0001 baseline runs ``Base.metadata.create_all`` from the current
    models, which already declare ``timezone`` / the revocation table —
    so on a fresh database they exist before 0004 runs and a plain
    ``add_column`` / ``create_table`` fails. On a database created at
    0003 time they are missing and must be added. Check first so both
    paths converge on the same schema.
    """
    insp = sa.inspect(op.get_bind())
    return column in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_table("revoked_refresh_tokens"):
        op.create_table(
            "revoked_refresh_tokens",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("jti", sa.String(36), nullable=True, unique=True),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_revoked_refresh_tokens_jti", "revoked_refresh_tokens", ["jti"])
        op.create_index("ix_revoked_refresh_tokens_token_hash", "revoked_refresh_tokens", ["token_hash"])
        op.create_index("ix_revoked_refresh_tokens_user_id", "revoked_refresh_tokens", ["user_id"])
    if not _has_column("profiles", "timezone"):
        op.add_column("profiles", sa.Column("timezone", sa.String(100), nullable=True))


def downgrade() -> None:
    if _has_column("profiles", "timezone"):
        with op.batch_alter_table("profiles") as batch_op:
            batch_op.drop_column("timezone")
    if _has_table("revoked_refresh_tokens"):
        op.drop_table("revoked_refresh_tokens")

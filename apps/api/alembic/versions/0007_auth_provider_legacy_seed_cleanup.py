"""0007_auth_provider_legacy_seed_cleanup — remove the legacy seed user.

The pre-W1-F seed row (``local@cios.local``) is an orphan on any
install that already has one: W1-F replaced it with a derived
per-install holder row, and nothing references the old row any more.
This migration removes it — but ONLY when it is safe to do so: the
row must own no dependent rows (settings, profile, resumes,
applications, or anything else keyed by ``user_id``). A seed row
that owns data is left in place (and a warning is logged) rather
than cascade-deleting a real user's work — the row is harmless
when orphaned data is absent, and deleting it when data exists
would destroy that data. Fresh databases never have the row
(0001 ``create_all`` uses the current models), so the migration is
a no-op there.

Revision ID: 0007_auth_provider_legacy_seed_cleanup
Revises: 0006_calendar_event_fields
Create Date: 2026-12-01
"""
from __future__ import annotations

import logging

import sqlalchemy as sa

from alembic import op

revision = "0007_auth_provider_legacy_seed_cleanup"
down_revision = "0006_calendar_event_fields"
branch_labels = None
depends_on = None

log = logging.getLogger(__name__)

LEGACY_SEED_EMAIL = "local@cios.local"

# Every user-owned table, so the orphan check cannot miss a dependent
# row. The list mirrors the models: any table with a user_id column.
_USER_OWNED_TABLES = (
    "settings", "profiles", "resumes", "cover_letters", "applications",
    "application_events", "emails", "interviews", "interview_prep",
    "user_skills", "notifications", "agent_runs", "agent_logs",
    "audit_logs", "modes", "rules", "blocklists", "follow_ups",
    "offers", "saved_searches", "calendar_events", "voice_sessions",
    "config", "revoked_refresh_tokens", "job_skills", "market_skills",
)


def legacy_seed_is_orphan(bind, user_id: str) -> bool:
    """True when no row in any user-owned table references this user
    id. Kept as a plain function on the bind so tests can exercise
    it against a throwaway database without an Alembic context."""
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    for table in _USER_OWNED_TABLES:
        if table not in tables:
            continue
        columns = {c["name"] for c in insp.get_columns(table)}
        if "user_id" not in columns:
            continue
        count = bind.execute(
            sa.text(f'SELECT COUNT(*) FROM "{table}" WHERE user_id = :uid'),
            {"uid": user_id}).scalar()
        if count:
            return False
    return True


def upgrade() -> None:
    bind = op.get_bind()
    if "users" not in sa.inspect(bind).get_table_names():
        return
    rows = bind.execute(
        sa.text("SELECT id FROM users WHERE email = :email"),
        {"email": LEGACY_SEED_EMAIL}).fetchall()
    for (user_id,) in rows:
        if legacy_seed_is_orphan(bind, user_id):
            bind.execute(sa.text("DELETE FROM users WHERE id = :uid"), {"uid": user_id})
            log.info("Removed legacy seed user row %s (no dependent rows).", user_id)
        else:
            # Safe, not silent: the row stays, and the reason is in
            # the log — deleting it would destroy the data it owns.
            log.warning(
                "Legacy seed user row %s owns dependent rows; leaving it in place. "
                "Remove the data it owns first, or delete the row by hand.", user_id)


def downgrade() -> None:
    # The deleted row carried no identity worth restoring (it was a
    # baked-in seed, not a real user). Nothing to restore.
    return None

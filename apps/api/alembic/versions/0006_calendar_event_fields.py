"""0006_calendar_event_fields — interview-invite calendar flow (spec §16.8).

New columns on ``calendar_events`` (see models.CalendarEvent):
``location``, ``description``, ``reminder_minutes`` (default 30),
``status`` ("created" / "unparsed" / "failed", default "created"),
``parse_note``, ``source_gmail_id`` (the dedupe key: one Gmail invite
creates at most one row).

Fresh-DB safety (as in 0004/0005): 0001 runs ``create_all`` from the
current models, which already have the new schema — so on a fresh
database every step below is a no-op and the migration converges.

Revision ID: 0006_calendar_event_fields
Revises: 0005_currency_per_user
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_calendar_event_fields"
down_revision = "0005_currency_per_user"
branch_labels = None
depends_on = None


def _has_table(table: str) -> bool:
    return table in sa.inspect(op.get_bind()).get_table_names()


def _has_column(table: str, column: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return column in {c["name"] for c in insp.get_columns(table)}


_COLUMNS: list[tuple[str, sa.Column]] = [
    ("location", sa.Column("location", sa.String(300), nullable=True)),
    ("description", sa.Column("description", sa.Text(), nullable=True)),
    ("reminder_minutes", sa.Column("reminder_minutes", sa.Integer(),
                                   server_default="30", nullable=False)),
    ("status", sa.Column("status", sa.String(30),
                         server_default="created", nullable=False)),
    ("parse_note", sa.Column("parse_note", sa.Text(), nullable=True)),
    ("source_gmail_id", sa.Column("source_gmail_id", sa.String(200), nullable=True)),
]


def upgrade() -> None:
    if not _has_table("calendar_events"):
        return
    for name, column in _COLUMNS:
        if not _has_column("calendar_events", name):
            op.add_column("calendar_events", column)
    if not _has_column("calendar_events", "source_gmail_id"):
        return
    # Index the dedupe key (create_all on a fresh DB already creates
    # it from the model; on an existing DB add it if missing).
    insp = sa.inspect(op.get_bind())
    existing = {i["name"] for i in insp.get_indexes("calendar_events")}
    if "ix_calendar_events_source_gmail_id" not in existing:
        op.create_index("ix_calendar_events_source_gmail_id", "calendar_events",
                        ["source_gmail_id"])


def downgrade() -> None:
    if not _has_table("calendar_events"):
        return
    insp = sa.inspect(op.get_bind())
    existing = {i["name"] for i in insp.get_indexes("calendar_events")}
    if "ix_calendar_events_source_gmail_id" in existing:
        op.drop_index("ix_calendar_events_source_gmail_id", table_name="calendar_events")
    for name, _column in reversed(_COLUMNS):
        if _has_column("calendar_events", name):
            op.drop_column("calendar_events", name)

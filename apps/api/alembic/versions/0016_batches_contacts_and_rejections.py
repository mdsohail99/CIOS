"""0016_batches_contacts_and_rejections — Section 4.1 batch, contact, and rejection tables.

Adds four tables and nothing else — ``applications`` is not rebuilt, so the 7
child tables that reference it keep their foreign keys untouched:
- ``application_batches``: one bounded search-to-apply run per user/profile
  with status, consent, ``max_items`` and per-outcome counters.
- ``application_batch_items``: one job per batch row, optionally linked to the
  application it produced (``application_id`` SET NULL on delete).
- ``networking_contacts``: outreach contacts, optionally tied to an application.
- ``rejection_learning_events``: rejection reasons and the rule they suggest.

Idempotent on both fresh DBs (0001 ``create_all`` creates the tables from
models.py) and upgraded pre-0016 DBs.

Revision ID: 0016_batches_contacts_and_rejections
Revises: 0015_verified_submit_statuses
Create Date: 2026-12-05
"""
from __future__ import annotations

import re

import sqlalchemy as sa

from alembic import op

revision = "0016_batches_contacts_and_rejections"
down_revision = "0015_verified_submit_statuses"
branch_labels = None
depends_on = None

_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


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
        raise RuntimeError(f"0016: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0016: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def _create_application_batches(bind) -> None:
    if _has_table(bind, "application_batches"):
        return
    op.create_table(
        "application_batches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.String(36),
            sa.ForeignKey("profiles.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("consent_confirmed", sa.Boolean(), nullable=False),
        sa.Column("max_items", sa.Integer(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("completed", sa.Integer(), nullable=False),
        sa.Column("ready_to_submit", sa.Integer(), nullable=False),
        sa.Column("applied", sa.Integer(), nullable=False),
        sa.Column("waiting_for_user", sa.Integer(), nullable=False),
        sa.Column("expired", sa.Integer(), nullable=False),
        sa.Column("submission_unknown", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued','running','paused','completed','cancelled','failed')",
            name="ck_application_batches_status",
        ),
        sa.CheckConstraint(
            "mode IN ('review','hybrid','auto')", name="ck_application_batches_mode"
        ),
    )


def _create_application_batch_items(bind) -> None:
    if _has_table(bind, "application_batch_items"):
        return
    op.create_table(
        "application_batch_items",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "batch_id",
            sa.String(36),
            sa.ForeignKey("application_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column(
            "application_id",
            sa.String(36),
            sa.ForeignKey("applications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def _create_networking_contacts(bind) -> None:
    if _has_table(bind, "networking_contacts"):
        return
    op.create_table(
        "networking_contacts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "application_id",
            sa.String(36),
            sa.ForeignKey("applications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("role", sa.String(200), nullable=True),
        sa.Column("company", sa.String(300), nullable=True),
        sa.Column("linkedin_url", sa.String(500), nullable=True),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("outreach_status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outreach_status IN ('not-contacted','drafted','sent','replied','meeting','closed')",
            name="ck_networking_contacts_outreach_status",
        ),
    )


def _create_rejection_learning_events(bind) -> None:
    if _has_table(bind, "rejection_learning_events"):
        return
    op.create_table(
        "rejection_learning_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.String(36),
            sa.ForeignKey("profiles.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "application_id",
            sa.String(36),
            sa.ForeignKey("applications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "job_id",
            sa.String(36),
            sa.ForeignKey("jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reason_category", sa.String(20), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=True),
        sa.Column("suggested_rule", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "reason_category IN ('salary','location','seniority','tech_stack','other')",
            name="ck_rejection_learning_events_reason_category",
        ),
        sa.CheckConstraint(
            "status IN ('pending','accepted','dismissed')",
            name="ck_rejection_learning_events_status",
        ),
    )


_INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    ("application_batches", "ix_application_batches_user_status", ["user_id", "status"]),
    ("application_batch_items", "ix_application_batch_items_batch_id", ["batch_id"]),
    ("networking_contacts", "ix_networking_contacts_user_id", ["user_id"]),
    ("rejection_learning_events", "ix_rejection_learning_events_user_id", ["user_id"]),
)


def upgrade() -> None:
    bind = op.get_bind()

    _create_application_batches(bind)
    _create_application_batch_items(bind)
    _create_networking_contacts(bind)
    _create_rejection_learning_events(bind)

    for table, index_name, columns in _INDEXES:
        if _has_table(bind, table) and index_name not in _index_names(bind, table):
            op.create_index(index_name, table, columns, unique=False)

    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()

    for table, index_name, _columns in reversed(_INDEXES):
        if _has_table(bind, table) and index_name in _index_names(bind, table):
            op.drop_index(index_name, table_name=table)

    for table in (
        "rejection_learning_events",
        "networking_contacts",
        "application_batch_items",
        "application_batches",
    ):
        if _has_table(bind, table):
            op.drop_table(table)

    _verify_sqlite_integrity(bind)

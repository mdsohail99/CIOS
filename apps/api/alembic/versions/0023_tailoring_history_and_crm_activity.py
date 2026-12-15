"""0023_tailoring_history_and_crm_activity — Immutable tailoring history & CRM contact activity/proposals.

Adds:
- ``tailoring_runs`` (immutable record of tailoring runs per user & job)
- ``tailoring_artifacts`` (versioned artifact snapshots per tailoring run)
- ``contact_activity`` (activity log entries for networking contacts)
- ``contact_proposals`` (email-extracted contact proposals)

Idempotent on both fresh ``0001 -> head`` and upgraded pre-0023 DBs.

Revision ID: 0023_tailoring_history_and_crm_activity
Revises: 0022_wave2_parity_persistence
Create Date: 2026-12-23
"""
from __future__ import annotations

import re

import sqlalchemy as sa

from alembic import op

revision = "0023_tailoring_history_and_crm_activity"
down_revision = "0022_wave2_parity_persistence"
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
        raise RuntimeError(f"0023: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0023: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "tailoring_runs"):
        op.create_table(
            "tailoring_runs",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "job_id",
                sa.String(length=36),
                sa.ForeignKey("jobs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "profile_id",
                sa.String(length=36),
                sa.ForeignKey("profiles.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("kind", sa.String(length=20), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
            sa.Column("source_fingerprint", sa.String(length=64), nullable=True),
            sa.Column("judge_score", sa.Float(), nullable=True),
            sa.Column("ats_before", sa.Float(), nullable=True),
            sa.Column("ats_after", sa.Float(), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "kind IN ('resume','cover_letter')",
                name="ck_tailoring_runs_kind",
            ),
            sa.CheckConstraint(
                "status IN ('queued','running','validating','ready','failed','cancelled')",
                name="ck_tailoring_runs_status",
            ),
        )
    run_indexes = _index_names(bind, "tailoring_runs")
    for idx_name, cols in (
        ("ix_tailoring_runs_user_id", ["user_id"]),
        ("ix_tailoring_runs_job_id", ["job_id"]),
    ):
        if idx_name not in run_indexes:
            op.create_index(idx_name, "tailoring_runs", cols, unique=False)

    if not _has_table(bind, "tailoring_artifacts"):
        op.create_table(
            "tailoring_artifacts",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "run_id",
                sa.String(length=36),
                sa.ForeignKey("tailoring_runs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "job_id",
                sa.String(length=36),
                sa.ForeignKey("jobs.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(length=20), nullable=False),
            sa.Column("content_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("sha256", sa.String(length=64), nullable=False),
            sa.Column("artifact_key", sa.String(length=512), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "run_id", "version", "kind", name="uq_tailoring_artifacts_run_version_kind"
            ),
            sa.CheckConstraint(
                "kind IN ('resume','cover_letter')",
                name="ck_tailoring_artifacts_kind",
            ),
        )
    artifact_indexes = _index_names(bind, "tailoring_artifacts")
    for idx_name, cols in (
        ("ix_tailoring_artifacts_run_id", ["run_id"]),
        ("ix_tailoring_artifacts_user_id", ["user_id"]),
        ("ix_tailoring_artifacts_job_id", ["job_id"]),
    ):
        if idx_name not in artifact_indexes:
            op.create_index(idx_name, "tailoring_artifacts", cols, unique=False)

    if not _has_table(bind, "contact_activity"):
        op.create_table(
            "contact_activity",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "contact_id",
                sa.String(length=36),
                sa.ForeignKey("networking_contacts.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    activity_indexes = _index_names(bind, "contact_activity")
    for idx_name, cols in (
        ("ix_contact_activity_user_id", ["user_id"]),
        ("ix_contact_activity_contact_id", ["contact_id"]),
    ):
        if idx_name not in activity_indexes:
            op.create_index(idx_name, "contact_activity", cols, unique=False)

    if not _has_table(bind, "contact_proposals"):
        op.create_table(
            "contact_proposals",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "email_id",
                sa.String(length=36),
                sa.ForeignKey("emails.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "application_id",
                sa.String(length=36),
                sa.ForeignKey("applications.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("email", sa.String(length=255), nullable=True),
            sa.Column("company", sa.String(length=255), nullable=True),
            sa.Column("role", sa.String(length=255), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('pending','confirmed','dismissed')",
                name="ck_contact_proposals_status",
            ),
        )
    if "ix_contact_proposals_user_id" not in _index_names(bind, "contact_proposals"):
        op.create_index("ix_contact_proposals_user_id", "contact_proposals", ["user_id"], unique=False)

    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()

    if _has_table(bind, "contact_proposals"):
        op.drop_table("contact_proposals")
    if _has_table(bind, "contact_activity"):
        op.drop_table("contact_activity")
    if _has_table(bind, "tailoring_artifacts"):
        op.drop_table("tailoring_artifacts")
    if _has_table(bind, "tailoring_runs"):
        op.drop_table("tailoring_runs")

    _verify_sqlite_integrity(bind)

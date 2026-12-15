"""0019_input_requests_and_rules — Screening Q&A input requests, rules, and follow-up templates.

Adds ``agent_input_requests`` (Phase 7.1), ``automation_rules`` (Phase 10.1),
and ``follow_up_templates`` (Phase 10.3). Idempotent on both fresh and upgraded DBs.

Revision ID: 0019_input_requests_and_rules
Revises: 0018_agent_threads
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0019_input_requests_and_rules"
down_revision = "0018_agent_threads"
branch_labels = None
depends_on = None


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _index_names(bind, table: str) -> set[str]:
    return {idx["name"] for idx in sa.inspect(bind).get_indexes(table) if idx.get("name")}


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "agent_input_requests"):
        op.create_table(
            "agent_input_requests",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "profile_id",
                sa.String(length=36),
                sa.ForeignKey("profiles.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("run_id", sa.String(length=120), nullable=True),
            sa.Column(
                "application_id",
                sa.String(length=36),
                sa.ForeignKey("applications.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "job_id",
                sa.String(length=36),
                sa.ForeignKey("jobs.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("job_title", sa.String(length=300), nullable=True),
            sa.Column("ats_family", sa.String(length=64), nullable=True),
            sa.Column("questions", sa.JSON(), nullable=False),
            sa.Column("answers", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("channel_notified", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "status IN ('pending','answered','cancelled','expired')",
                name="ck_agent_input_requests_status",
            ),
        )
    req_indexes = _index_names(bind, "agent_input_requests")
    for idx_name, cols in (
        ("ix_agent_input_requests_user_id", ["user_id"]),
        ("ix_agent_input_requests_profile_id", ["profile_id"]),
        ("ix_agent_input_requests_run_id", ["run_id"]),
        ("ix_agent_input_requests_application_id", ["application_id"]),
        ("ix_agent_input_requests_user_status", ["user_id", "status"]),
    ):
        if idx_name not in req_indexes:
            op.create_index(idx_name, "agent_input_requests", cols)

    if not _has_table(bind, "automation_rules"):
        op.create_table(
            "automation_rules",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "profile_id",
                sa.String(length=36),
                sa.ForeignKey("profiles.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("rule_type", sa.String(length=40), nullable=False),
            sa.Column("value", sa.String(length=500), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "rule_type IN ('block_company','block_keyword','require_keyword','min_salary','auto_approve_company')",
                name="ck_automation_rules_rule_type",
            ),
        )
    rule_indexes = _index_names(bind, "automation_rules")
    for idx_name, cols in (
        ("ix_automation_rules_user_id", ["user_id"]),
        ("ix_automation_rules_profile_id", ["profile_id"]),
    ):
        if idx_name not in rule_indexes:
            op.create_index(idx_name, "automation_rules", cols)

    if not _has_table(bind, "follow_up_templates"):
        op.create_table(
            "follow_up_templates",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("subject", sa.String(length=500), nullable=False),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    tpl_indexes = _index_names(bind, "follow_up_templates")
    if "ix_follow_up_templates_user_id" not in tpl_indexes:
        op.create_index("ix_follow_up_templates_user_id", "follow_up_templates", ["user_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "follow_up_templates"):
        op.drop_table("follow_up_templates")
    if _has_table(bind, "automation_rules"):
        op.drop_table("automation_rules")
    if _has_table(bind, "agent_input_requests"):
        op.drop_table("agent_input_requests")

"""0014_qa_memories_and_agent_playbooks — Section 3.3 Q&A memory and ATS playbook tables.

Adds two tables for persistent auto-apply learning:
- ``qa_memories``: per-user/profile remembered screening question answers
  with source tracking, confidence [0..1], use_count >= 0, and
  ``uq_qa_memories_scope`` on ``(user_id, profile_id, question_hash)``.
- ``agent_playbooks``: per-user/profile ATS navigation & field-mapping
  rules with win/failure counters >= 0 and ``uq_agent_playbooks_scope`` on
  ``(user_id, profile_id, ats_family, rule_key)``.

Idempotent on both fresh DBs (where 0001 ``create_all`` creates the tables
from models.py) and upgraded pre-0014 DBs.

Revision ID: 0014_qa_memories_and_agent_playbooks
Revises: 0013_tailoring_and_profile_qa
Create Date: 2026-12-05
"""
from __future__ import annotations

import re

import sqlalchemy as sa

from alembic import op

revision = "0014_qa_memories_and_agent_playbooks"
down_revision = "0013_tailoring_and_profile_qa"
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
        raise RuntimeError(f"0014: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0014: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "qa_memories"):
        op.create_table(
            "qa_memories",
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
            sa.Column("question_hash", sa.String(64), nullable=False),
            sa.Column("question_text", sa.Text(), nullable=False),
            sa.Column("answer_text", sa.Text(), nullable=False),
            sa.Column(
                "field_category",
                sa.String(64),
                nullable=False,
                server_default="general",
            ),
            sa.Column(
                "source",
                sa.String(20),
                nullable=False,
                server_default="user",
            ),
            sa.Column(
                "confidence",
                sa.Float(),
                nullable=False,
                server_default="1.0",
            ),
            sa.Column(
                "use_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "user_id",
                "profile_id",
                "question_hash",
                name="uq_qa_memories_scope",
            ),
            sa.CheckConstraint(
                "source IN ('user','chat','takeover','profile')",
                name="ck_qa_memories_source",
            ),
            sa.CheckConstraint(
                "confidence >= 0 AND confidence <= 1",
                name="ck_qa_memories_confidence",
            ),
            sa.CheckConstraint("use_count >= 0", name="ck_qa_memories_use_count"),
        )

    if _has_table(bind, "qa_memories"):
        qa_indexes = _index_names(bind, "qa_memories")
        if "ix_qa_memories_user_id" not in qa_indexes:
            op.create_index("ix_qa_memories_user_id", "qa_memories", ["user_id"], unique=False)
        if "ix_qa_memories_profile_id" not in qa_indexes:
            op.create_index("ix_qa_memories_profile_id", "qa_memories", ["profile_id"], unique=False)

    if not _has_table(bind, "agent_playbooks"):
        op.create_table(
            "agent_playbooks",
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
            sa.Column("ats_family", sa.String(64), nullable=False),
            sa.Column(
                "domain_pattern",
                sa.String(255),
                nullable=False,
                server_default="*",
            ),
            sa.Column("rule_key", sa.String(120), nullable=False),
            sa.Column("rule_payload", sa.JSON(), nullable=False),
            sa.Column(
                "wins",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
            sa.Column(
                "failures",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
            sa.Column("last_outcome", sa.String(40), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "user_id",
                "profile_id",
                "ats_family",
                "rule_key",
                name="uq_agent_playbooks_scope",
            ),
            sa.CheckConstraint("wins >= 0", name="ck_agent_playbooks_wins"),
            sa.CheckConstraint("failures >= 0", name="ck_agent_playbooks_failures"),
        )

    if _has_table(bind, "agent_playbooks"):
        pb_indexes = _index_names(bind, "agent_playbooks")
        if "ix_agent_playbooks_user_id" not in pb_indexes:
            op.create_index("ix_agent_playbooks_user_id", "agent_playbooks", ["user_id"], unique=False)
        if "ix_agent_playbooks_profile_id" not in pb_indexes:
            op.create_index("ix_agent_playbooks_profile_id", "agent_playbooks", ["profile_id"], unique=False)

    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()

    if _has_table(bind, "agent_playbooks"):
        pb_indexes = _index_names(bind, "agent_playbooks")
        if "ix_agent_playbooks_profile_id" in pb_indexes:
            op.drop_index("ix_agent_playbooks_profile_id", table_name="agent_playbooks")
        if "ix_agent_playbooks_user_id" in pb_indexes:
            op.drop_index("ix_agent_playbooks_user_id", table_name="agent_playbooks")
        op.drop_table("agent_playbooks")

    if _has_table(bind, "qa_memories"):
        qa_indexes = _index_names(bind, "qa_memories")
        if "ix_qa_memories_profile_id" in qa_indexes:
            op.drop_index("ix_qa_memories_profile_id", table_name="qa_memories")
        if "ix_qa_memories_user_id" in qa_indexes:
            op.drop_index("ix_qa_memories_user_id", table_name="qa_memories")
        op.drop_table("qa_memories")

    _verify_sqlite_integrity(bind)

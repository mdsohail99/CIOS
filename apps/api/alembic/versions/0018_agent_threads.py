"""0018_agent_threads — Multi-conversation memory and compaction tables.

Adds ``agent_threads`` and ``agent_messages`` so the CIOS assistant supports
persistent multi-turn threads across Web, Telegram, and WhatsApp with rolling
compaction and context-fill tracking. Idempotent on both fresh and upgraded DBs.

Revision ID: 0018_agent_threads
Revises: 0017_secondary_email_accounts
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0018_agent_threads"
down_revision = "0017_secondary_email_accounts"
branch_labels = None
depends_on = None


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _index_names(bind, table: str) -> set[str]:
    return {idx["name"] for idx in sa.inspect(bind).get_indexes(table) if idx.get("name")}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "agent_threads"):
        op.create_table(
            "agent_threads",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("title", sa.String(length=200), nullable=False, server_default="New chat"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("last_channel", sa.String(length=20), nullable=False, server_default="web"),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column("summary_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "last_channel IN ('web','telegram','whatsapp')",
                name="ck_agent_threads_last_channel",
            ),
        )
    if "ix_agent_threads_user_id" not in _index_names(bind, "agent_threads"):
        op.create_index("ix_agent_threads_user_id", "agent_threads", ["user_id"])

    if not _has_table(bind, "agent_messages"):
        op.create_table(
            "agent_messages",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "thread_id",
                sa.String(length=36),
                sa.ForeignKey("agent_threads.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "run_id",
                sa.String(length=36),
                sa.ForeignKey("agent_runs.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("role", sa.String(length=20), nullable=False),
            sa.Column("content", sa.Text(), nullable=False, server_default=""),
            sa.Column("cards", sa.JSON(), nullable=True),
            sa.Column("tool_summary", sa.Text(), nullable=True),
            sa.Column("token_estimate", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("role IN ('user','assistant')", name="ck_agent_messages_role"),
        )
    msg_indexes = _index_names(bind, "agent_messages")
    if "ix_agent_messages_thread_id" not in msg_indexes:
        op.create_index("ix_agent_messages_thread_id", "agent_messages", ["thread_id"])
    if "ix_agent_messages_run_id" not in msg_indexes:
        op.create_index("ix_agent_messages_run_id", "agent_messages", ["run_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "agent_messages"):
        op.drop_table("agent_messages")
    if _has_table(bind, "agent_threads"):
        op.drop_table("agent_threads")

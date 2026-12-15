"""0022_wave2_parity_persistence — Channel cards, cursors, follow-up schedule, batch idempotency & frozen fields.

Adds:
- ``channel_cards`` (persistent approval nonces / short codes)
- ``channel_cursors`` (persistent polling offsets per user & channel)
- ``follow_up_schedule`` (3-step follow-up cadence schedule per application)
- ``applications.frozen_fields_json`` (nullable TEXT)
- ``application_batches.idempotency_key`` (nullable String(128) + unique index per user)

Idempotent on both fresh ``0001 -> head`` and upgraded pre-0022 DBs.

Revision ID: 0022_wave2_parity_persistence
Revises: 0021_email_kind_assessment
Create Date: 2026-12-22
"""
from __future__ import annotations

import re
import sqlite3

import sqlalchemy as sa

from alembic import op

revision = "0022_wave2_parity_persistence"
down_revision = "0021_email_kind_assessment"
branch_labels = None
depends_on = None

_BATCH_IDEMPOTENCY_INDEX = "uq_application_batches_user_idempotency"
_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _column_names(bind, table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns(table)}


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
        raise RuntimeError(f"0022: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0022: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def _drop_sqlite_column_safe(bind, table: str, column: str) -> None:
    is_sqlite = bind.dialect.name == "sqlite"
    raw = (
        getattr(getattr(bind, "connection", None), "dbapi_connection", None)
        if is_sqlite
        else None
    )
    if is_sqlite:
        if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
            raw.commit()
        bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_column(column)
    finally:
        if is_sqlite:
            if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
                raw.commit()
            bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "channel_cards"):
        op.create_table(
            "channel_cards",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("channel", sa.String(length=32), nullable=False),
            sa.Column("nonce_hash", sa.String(length=64), nullable=False),
            sa.Column("short_code", sa.String(length=16), nullable=True),
            sa.Column(
                "application_id",
                sa.String(length=36),
                sa.ForeignKey("applications.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("action", sa.String(length=64), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    card_indexes = _index_names(bind, "channel_cards")
    for idx_name, cols, unique in (
        ("ix_channel_cards_user_id", ["user_id"], False),
        ("ix_channel_cards_nonce_hash", ["nonce_hash"], True),
        ("ix_channel_cards_short_code", ["short_code"], False),
    ):
        if idx_name not in card_indexes:
            op.create_index(idx_name, "channel_cards", cols, unique=unique)

    if not _has_table(bind, "channel_cursors"):
        op.create_table(
            "channel_cursors",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("channel", sa.String(length=32), nullable=False),
            sa.Column("cursor_value", sa.Text(), nullable=False, server_default=""),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("user_id", "channel", name="uq_channel_cursors_user_channel"),
        )
    if "ix_channel_cursors_user_id" not in _index_names(bind, "channel_cursors"):
        op.create_index("ix_channel_cursors_user_id", "channel_cursors", ["user_id"], unique=False)

    if _has_table(bind, "applications"):
        if "frozen_fields_json" not in _column_names(bind, "applications"):
            op.add_column("applications", sa.Column("frozen_fields_json", sa.Text(), nullable=True))

    if _has_table(bind, "application_batches"):
        if "idempotency_key" not in _column_names(bind, "application_batches"):
            op.add_column(
                "application_batches",
                sa.Column("idempotency_key", sa.String(length=128), nullable=True),
            )
        if _BATCH_IDEMPOTENCY_INDEX not in _index_names(bind, "application_batches"):
            op.create_index(
                _BATCH_IDEMPOTENCY_INDEX,
                "application_batches",
                ["user_id", "idempotency_key"],
                unique=True,
            )

    if not _has_table(bind, "follow_up_schedule"):
        op.create_table(
            "follow_up_schedule",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "application_id",
                sa.String(length=36),
                sa.ForeignKey("applications.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("step", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("step IN (1, 2, 3)", name="ck_follow_up_schedule_step"),
            sa.CheckConstraint(
                "status IN ('pending','done','snoozed','skipped')",
                name="ck_follow_up_schedule_status",
            ),
        )
    fu_indexes = _index_names(bind, "follow_up_schedule")
    for idx_name, cols in (
        ("ix_follow_up_schedule_user_id", ["user_id"]),
        ("ix_follow_up_schedule_application_id", ["application_id"]),
        ("ix_follow_up_schedule_user_status_due", ["user_id", "status", "due_at"]),
    ):
        if idx_name not in fu_indexes:
            op.create_index(idx_name, "follow_up_schedule", cols, unique=False)

    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()

    if _has_table(bind, "follow_up_schedule"):
        op.drop_table("follow_up_schedule")
    if _has_table(bind, "channel_cursors"):
        op.drop_table("channel_cursors")
    if _has_table(bind, "channel_cards"):
        op.drop_table("channel_cards")

    if _has_table(bind, "application_batches"):
        if _BATCH_IDEMPOTENCY_INDEX in _index_names(bind, "application_batches"):
            op.drop_index(_BATCH_IDEMPOTENCY_INDEX, table_name="application_batches")
        if "idempotency_key" in _column_names(bind, "application_batches"):
            _drop_sqlite_column_safe(bind, "application_batches", "idempotency_key")

    if _has_table(bind, "applications"):
        if "frozen_fields_json" in _column_names(bind, "applications"):
            _drop_sqlite_column_safe(bind, "applications", "frozen_fields_json")

    _verify_sqlite_integrity(bind)

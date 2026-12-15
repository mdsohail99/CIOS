"""0017_secondary_email_accounts — Section 5.1 secondary email accounts.

Adds ``email_accounts`` for connected Gmail/Outlook/IMAP accounts (storing only
``vault_secret_key`` references, never raw credentials) and extends ``emails``
with ``provider`` (default ``'gmail'``) and nullable ``account_id`` (FK to
``email_accounts.id`` ON DELETE SET NULL).

Idempotent on both fresh DBs (0001 ``create_all`` creates the schema from
models.py) and upgraded pre-0017 DBs. On SQLite, ``upgrade()`` uses native
``ALTER TABLE ... ADD COLUMN`` so ``emails`` is never rebuilt and no child or
parent foreign keys are disturbed. ``downgrade()`` wraps any SQLite
``batch_alter_table`` in ``PRAGMA legacy_alter_table=ON`` and
``PRAGMA foreign_keys=OFF`` (restored in ``finally``) and verifies
``PRAGMA foreign_key_check`` and ``sqlite_master`` integrity.

Revision ID: 0017_secondary_email_accounts
Revises: 0016_batches_contacts_and_rejections
Create Date: 2026-12-06
"""
from __future__ import annotations

import re
import sqlite3

import sqlalchemy as sa

from alembic import op

revision = "0017_secondary_email_accounts"
down_revision = "0016_batches_contacts_and_rejections"
branch_labels = None
depends_on = None

_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)

_EMAILS_PROVIDER_CHECK = "provider IN ('gmail','outlook','imap')"
_EMAIL_ACCOUNTS_STATUS_CHECK = (
    "status IN ('connected','reconnect_required','disconnected','error')"
)
_EMAIL_ACCOUNTS_IMAP_PORT_CHECK = (
    "imap_port IS NULL OR (imap_port >= 1 AND imap_port <= 65535)"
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
        raise RuntimeError(f"0017: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0017: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def _create_email_accounts(bind) -> None:
    if not _has_table(bind, "email_accounts"):
        op.create_table(
            "email_accounts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "user_id",
                sa.String(36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("provider", sa.String(20), nullable=False),
            sa.Column("email_address", sa.String(320), nullable=False),
            sa.Column("imap_host", sa.String(255), nullable=True),
            sa.Column("imap_port", sa.Integer(), nullable=True),
            sa.Column(
                "use_ssl",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
            sa.Column(
                "mailbox",
                sa.String(120),
                nullable=False,
                server_default="INBOX",
            ),
            sa.Column(
                "status",
                sa.String(30),
                nullable=False,
                server_default="connected",
            ),
            sa.Column(
                "enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
            sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.String(500), nullable=True),
            sa.Column("watermark", sa.String(255), nullable=True),
            sa.Column("vault_secret_key", sa.String(200), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "user_id",
                "provider",
                "email_address",
                name="uq_email_accounts_user_provider_email",
            ),
            sa.CheckConstraint(
                _EMAILS_PROVIDER_CHECK,
                name="ck_email_accounts_provider",
            ),
            sa.CheckConstraint(
                _EMAIL_ACCOUNTS_STATUS_CHECK,
                name="ck_email_accounts_status",
            ),
            sa.CheckConstraint(
                _EMAIL_ACCOUNTS_IMAP_PORT_CHECK,
                name="ck_email_accounts_imap_port",
            ),
        )

    if _has_table(bind, "email_accounts") and (
        "ix_email_accounts_user_id" not in _index_names(bind, "email_accounts")
    ):
        op.create_index(
            "ix_email_accounts_user_id",
            "email_accounts",
            ["user_id"],
            unique=False,
        )


def _upgrade_emails(bind) -> None:
    if not _has_table(bind, "emails"):
        return

    existing_cols = _column_names(bind, "emails")
    if bind.dialect.name == "sqlite":
        if "provider" not in existing_cols:
            bind.exec_driver_sql(
                "ALTER TABLE emails ADD COLUMN provider VARCHAR(20) NOT NULL "
                "DEFAULT 'gmail' "
                f"CONSTRAINT ck_emails_provider CHECK ({_EMAILS_PROVIDER_CHECK})"
            )
        if "account_id" not in existing_cols:
            bind.exec_driver_sql(
                "ALTER TABLE emails ADD COLUMN account_id VARCHAR(36) "
                "REFERENCES email_accounts(id) ON DELETE SET NULL"
            )
        if "ix_emails_account_id" not in _index_names(bind, "emails"):
            op.create_index(
                "ix_emails_account_id",
                "emails",
                ["account_id"],
                unique=False,
            )
        return

    insp = sa.inspect(bind)
    if "provider" not in existing_cols:
        op.add_column(
            "emails",
            sa.Column(
                "provider",
                sa.String(20),
                nullable=False,
                server_default="gmail",
            ),
        )
    existing_cks = {
        ck.get("name") for ck in insp.get_check_constraints("emails") if ck.get("name")
    }
    if "ck_emails_provider" not in existing_cks:
        op.create_check_constraint(
            "ck_emails_provider",
            "emails",
            _EMAILS_PROVIDER_CHECK,
        )
    if "account_id" not in existing_cols:
        op.add_column(
            "emails",
            sa.Column("account_id", sa.String(36), nullable=True),
        )
    existing_fks = [
        fk
        for fk in insp.get_foreign_keys("emails")
        if fk.get("constrained_columns") == ["account_id"]
    ]
    if not existing_fks:
        op.create_foreign_key(
            "fk_emails_account_id",
            "emails",
            "email_accounts",
            ["account_id"],
            ["id"],
            ondelete="SET NULL",
        )
    if "ix_emails_account_id" not in _index_names(bind, "emails"):
        op.create_index(
            "ix_emails_account_id",
            "emails",
            ["account_id"],
            unique=False,
        )


def _downgrade_emails(bind) -> None:
    if not _has_table(bind, "emails"):
        return

    insp = sa.inspect(bind)
    existing_cols = _column_names(bind, "emails")
    existing_indexes = _index_names(bind, "emails")
    existing_cks = {
        ck.get("name") for ck in insp.get_check_constraints("emails") if ck.get("name")
    }
    existing_fks = [
        fk
        for fk in insp.get_foreign_keys("emails")
        if fk.get("constrained_columns") == ["account_id"]
    ]

    if bind.dialect.name == "sqlite":
        needs_alter = (
            "account_id" in existing_cols
            or "provider" in existing_cols
            or "ix_emails_account_id" in existing_indexes
            or "ck_emails_provider" in existing_cks
        )
        if not needs_alter:
            return
        raw = getattr(getattr(bind, "connection", None), "dbapi_connection", None)
        if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
            raw.commit()
        bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            with op.batch_alter_table(
                "emails",
                table_args=[
                    sa.CheckConstraint(
                        "kind IN ('acknowledgement','shortlist','interview','offer','rejection','follow-up','other')"
                    ),
                    sa.CheckConstraint(
                        "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)"
                    ),
                ],
            ) as batch_op:
                if "ix_emails_account_id" in existing_indexes:
                    batch_op.drop_index("ix_emails_account_id")
                if "ck_emails_provider" in existing_cks:
                    batch_op.drop_constraint("ck_emails_provider", type_="check")
                if "account_id" in existing_cols:
                    batch_op.drop_column("account_id")
                if "provider" in existing_cols:
                    batch_op.drop_column("provider")
        finally:
            if isinstance(raw, sqlite3.Connection) and raw.in_transaction:
                raw.commit()
            bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")
        return

    if "ix_emails_account_id" in existing_indexes:
        op.drop_index("ix_emails_account_id", table_name="emails")
    for fk in existing_fks:
        if fk.get("name"):
            op.drop_constraint(fk["name"], "emails", type_="foreignkey")
    if "ck_emails_provider" in existing_cks:
        op.drop_constraint("ck_emails_provider", "emails", type_="check")
    if "account_id" in existing_cols:
        op.drop_column("emails", "account_id")
    if "provider" in existing_cols:
        op.drop_column("emails", "provider")


def upgrade() -> None:
    bind = op.get_bind()

    _create_email_accounts(bind)
    _upgrade_emails(bind)
    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()

    _downgrade_emails(bind)
    if _has_table(bind, "email_accounts"):
        if "ix_email_accounts_user_id" in _index_names(bind, "email_accounts"):
            op.drop_index("ix_email_accounts_user_id", table_name="email_accounts")
        op.drop_table("email_accounts")

    _verify_sqlite_integrity(bind)

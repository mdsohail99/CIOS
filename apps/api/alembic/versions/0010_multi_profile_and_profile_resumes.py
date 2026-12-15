"""0010_multi_profile_and_profile_resumes — multiple profiles per user and per-profile resumes.

Changes:
- ``profiles``: drop ``unique=True`` on ``user_id`` so one user can have multiple
  career profiles; add ``name``, ``is_active``, ``min_match``,
  ``allow_auto_apply_undisclosed_salary``.
- ``resumes``: add nullable ``profile_id`` FK to ``profiles.id`` and backfill
  existing resumes onto the user's active profile.
- ``applications``: add nullable ``profile_id`` FK to ``profiles.id``.

Idempotent on both fresh DBs (where ``create_all`` runs first) and upgraded DBs.

Revision ID: 0010_multi_profile_and_profile_resumes
Revises: 0009_rename_cost_cap_key
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0010_multi_profile_and_profile_resumes"
down_revision = "0009_rename_cost_cap_key"
branch_labels = None
depends_on = None


def _has_table(table: str) -> bool:
    return table in sa.inspect(op.get_bind()).get_table_names()


def _has_column(table: str, column: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return column in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()

    if _has_table("profiles"):
        profile_cols: list[tuple[str, sa.Column]] = [
            ("name", sa.Column("name", sa.String(120), server_default="Default", nullable=False)),
            ("is_active", sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False)),
            ("min_match", sa.Column("min_match", sa.Integer(), nullable=True)),
            ("allow_auto_apply_undisclosed_salary",
             sa.Column("allow_auto_apply_undisclosed_salary", sa.Boolean(), server_default=sa.false(), nullable=False)),
        ]
        for col_name, col_def in profile_cols:
            if not _has_column("profiles", col_name):
                op.add_column("profiles", col_def)

        insp = sa.inspect(bind)
        for idx in insp.get_indexes("profiles"):
            if idx.get("unique") and idx.get("column_names") == ["user_id"]:
                idx_name = idx.get("name")
                if idx_name and not str(idx_name).startswith("sqlite_autoindex_"):
                    op.drop_index(idx_name, table_name="profiles")

        insp = sa.inspect(bind)
        if not any(i.get("column_names") == ["user_id"] and not i.get("unique")
                   for i in insp.get_indexes("profiles")):
            existing_names = {i.get("name") for i in insp.get_indexes("profiles")}
            if "ix_profiles_user_id" not in existing_names:
                op.create_index("ix_profiles_user_id", "profiles", ["user_id"], unique=False)

        # Ensure every user with profiles has at least one active profile.
        rows = bind.execute(
            sa.text("SELECT id, user_id, is_active FROM profiles ORDER BY created_at ASC")
        ).fetchall()
        by_user: dict[str, list[tuple[str, bool]]] = {}
        for pid, uid, active in rows:
            by_user.setdefault(str(uid), []).append((str(pid), bool(active)))
        for _uid, items in by_user.items():
            if items and not any(active for _, active in items):
                first_id = items[0][0]
                bind.execute(sa.text("UPDATE profiles SET is_active = 1 WHERE id = :id"), {"id": first_id})

    if _has_table("resumes"):
        if not _has_column("resumes", "profile_id"):
            op.add_column("resumes", sa.Column("profile_id", sa.String(36), nullable=True))
        insp = sa.inspect(bind)
        existing_res_idx = {i.get("name") for i in insp.get_indexes("resumes")}
        if "ix_resumes_profile_id" not in existing_res_idx:
            op.create_index("ix_resumes_profile_id", "resumes", ["profile_id"], unique=False)

        if _has_table("profiles"):
            active_rows = bind.execute(
                sa.text("SELECT user_id, id FROM profiles WHERE is_active = 1")
            ).fetchall()
            active_by_user = {str(uid): str(pid) for uid, pid in active_rows}
            null_resumes = bind.execute(
                sa.text("SELECT id, user_id FROM resumes WHERE profile_id IS NULL")
            ).fetchall()
            for rid, uid in null_resumes:
                pid = active_by_user.get(str(uid))
                if pid:
                    bind.execute(
                        sa.text("UPDATE resumes SET profile_id = :pid WHERE id = :rid"),
                        {"pid": pid, "rid": rid},
                    )

    if _has_table("applications"):
        if not _has_column("applications", "profile_id"):
            op.add_column("applications", sa.Column("profile_id", sa.String(36), nullable=True))
        insp = sa.inspect(bind)
        existing_app_idx = {i.get("name") for i in insp.get_indexes("applications")}
        if "ix_applications_profile_id" not in existing_app_idx:
            op.create_index("ix_applications_profile_id", "applications", ["profile_id"], unique=False)


def downgrade() -> None:
    if _has_table("applications"):
        insp = sa.inspect(op.get_bind())
        if "ix_applications_profile_id" in {i.get("name") for i in insp.get_indexes("applications")}:
            op.drop_index("ix_applications_profile_id", table_name="applications")
        if _has_column("applications", "profile_id"):
            with op.batch_alter_table("applications", recreate="always") as batch_op:
                batch_op.drop_column("profile_id")
    if _has_table("resumes"):
        insp = sa.inspect(op.get_bind())
        if "ix_resumes_profile_id" in {i.get("name") for i in insp.get_indexes("resumes")}:
            op.drop_index("ix_resumes_profile_id", table_name="resumes")
        if _has_column("resumes", "profile_id"):
            with op.batch_alter_table("resumes", recreate="always") as batch_op:
                batch_op.drop_column("profile_id")
    if _has_table("profiles"):
        cols = [c for c in ("allow_auto_apply_undisclosed_salary", "min_match", "is_active", "name")
                if _has_column("profiles", c)]
        if cols:
            with op.batch_alter_table("profiles", recreate="always") as batch_op:
                for col in cols:
                    batch_op.drop_column(col)

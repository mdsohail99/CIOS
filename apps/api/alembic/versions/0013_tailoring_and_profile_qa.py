"""0013_tailoring_and_profile_qa — Phase 2 tailoring metadata & profile Q&A defaults.

Adds columns for Section 2.2 (multi-stage resume/cover-letter tailoring,
judge scores/feedback, grounding, recruiter review, PDF/DOCX artifact keys,
and cover-letter profile scoping) and Section 2.4 (profile Q&A defaults):
- ``resumes``: ``language``, ``judge_score`` (CHECK 0..100), ``judge_feedback``,
  ``grounding_report``, ``recruiter_review``, ``pdf_artifact_key``,
  ``docx_artifact_key``
- ``cover_letters``: ``profile_id`` (FK ``profiles.id`` ON DELETE SET NULL +
  ``ix_cover_letters_profile_id``), ``language``, ``judge_score``
  (CHECK 0..100), ``judge_feedback``, ``grounding_report``,
  ``pdf_artifact_key``, ``docx_artifact_key``
- ``profiles``: ``work_authorization``, ``requires_sponsorship``,
  ``notice_period``, ``willing_to_relocate``, ``eeo_defaults``, ``phone``,
  ``linkedin_url``, ``portfolio_url``

Idempotent on both fresh DBs (where 0001 ``create_all`` creates the schema
from models.py) and upgraded pre-0013 DBs.

Revision ID: 0013_tailoring_and_profile_qa
Revises: 0012_job_language_and_quality
Create Date: 2026-12-03
"""
from __future__ import annotations

import re
from collections.abc import Callable

import sqlalchemy as sa

from alembic import op

revision = "0013_tailoring_and_profile_qa"
down_revision = "0012_job_language_and_quality"
branch_labels = None
depends_on = None

_STALE_TOKEN_RE = re.compile(
    r"[A-Za-z_][\w$]*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)

_RESUME_CK = "ck_resumes_judge_score"
_COVER_CK = "ck_cover_letters_judge_score"
_COVER_FK = "fk_cover_letters_profile_id"
_COVER_IX = "ix_cover_letters_profile_id"
_JUDGE_CHECK_SQL = "judge_score IS NULL OR (judge_score >= 0 AND judge_score <= 100)"

_RESUME_COLUMNS: tuple[tuple[str, Callable[[], sa.Column]], ...] = (
    ("language", lambda: sa.Column("language", sa.String(10), nullable=True)),
    ("judge_score", lambda: sa.Column("judge_score", sa.Integer(), nullable=True)),
    ("judge_feedback", lambda: sa.Column("judge_feedback", sa.JSON(), nullable=True)),
    ("grounding_report", lambda: sa.Column("grounding_report", sa.JSON(), nullable=True)),
    ("recruiter_review", lambda: sa.Column("recruiter_review", sa.JSON(), nullable=True)),
    ("pdf_artifact_key", lambda: sa.Column("pdf_artifact_key", sa.String(500), nullable=True)),
    ("docx_artifact_key", lambda: sa.Column("docx_artifact_key", sa.String(500), nullable=True)),
)

_COVER_LETTER_COLUMNS: tuple[tuple[str, Callable[[], sa.Column]], ...] = (
    ("profile_id", lambda: sa.Column("profile_id", sa.String(36), nullable=True)),
    ("language", lambda: sa.Column("language", sa.String(10), nullable=True)),
    ("judge_score", lambda: sa.Column("judge_score", sa.Integer(), nullable=True)),
    ("judge_feedback", lambda: sa.Column("judge_feedback", sa.JSON(), nullable=True)),
    ("grounding_report", lambda: sa.Column("grounding_report", sa.JSON(), nullable=True)),
    ("pdf_artifact_key", lambda: sa.Column("pdf_artifact_key", sa.String(500), nullable=True)),
    ("docx_artifact_key", lambda: sa.Column("docx_artifact_key", sa.String(500), nullable=True)),
)

_PROFILE_COLUMNS: tuple[tuple[str, Callable[[], sa.Column]], ...] = (
    ("work_authorization", lambda: sa.Column("work_authorization", sa.String(120), nullable=True)),
    ("requires_sponsorship", lambda: sa.Column("requires_sponsorship", sa.Boolean(), nullable=True)),
    ("notice_period", lambda: sa.Column("notice_period", sa.String(80), nullable=True)),
    ("willing_to_relocate", lambda: sa.Column("willing_to_relocate", sa.Boolean(), nullable=True)),
    ("eeo_defaults", lambda: sa.Column("eeo_defaults", sa.JSON(), nullable=True)),
    ("phone", lambda: sa.Column("phone", sa.String(40), nullable=True)),
    ("linkedin_url", lambda: sa.Column("linkedin_url", sa.String(500), nullable=True)),
    ("portfolio_url", lambda: sa.Column("portfolio_url", sa.String(500), nullable=True)),
)


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _column_names(bind, table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    return {idx["name"] for idx in sa.inspect(bind).get_indexes(table) if idx.get("name")}


def _has_judge_check(bind, table: str, expected_name: str) -> bool:
    for ck in sa.inspect(bind).get_check_constraints(table):
        if ck.get("name") == expected_name or "judge_score" in (ck.get("sqltext") or ""):
            return True
    return False


def _cover_profile_fk_names(bind) -> list[str | None]:
    return [
        fk.get("name")
        for fk in sa.inspect(bind).get_foreign_keys("cover_letters")
        if fk.get("referred_table") == "profiles"
        and fk.get("constrained_columns") == ["profile_id"]
    ]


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
        raise RuntimeError(f"0013: stale table reference(s) found: {stale[:5]}")
    violations = bind.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(
            f"0013: foreign_key_check found {len(violations)} violation(s): {violations[:5]}"
        )


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    if is_sqlite:
        bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        if _has_table(bind, "resumes"):
            existing_cols = _column_names(bind, "resumes")
            missing = [(n, f) for n, f in _RESUME_COLUMNS if n not in existing_cols]
            need_ck = not _has_judge_check(bind, "resumes", _RESUME_CK)
            if missing or need_ck:
                with op.batch_alter_table("resumes") as batch_op:
                    for _col_name, make_col in missing:
                        batch_op.add_column(make_col())
                    if need_ck:
                        batch_op.create_check_constraint(_RESUME_CK, _JUDGE_CHECK_SQL)

        if _has_table(bind, "cover_letters"):
            existing_cols = _column_names(bind, "cover_letters")
            missing = [(n, f) for n, f in _COVER_LETTER_COLUMNS if n not in existing_cols]
            need_fk = _has_table(bind, "profiles") and not _cover_profile_fk_names(bind)
            need_ck = not _has_judge_check(bind, "cover_letters", _COVER_CK)
            if missing or need_fk or need_ck:
                with op.batch_alter_table("cover_letters") as batch_op:
                    for _col_name, make_col in missing:
                        batch_op.add_column(make_col())
                    if need_fk:
                        batch_op.create_foreign_key(
                            _COVER_FK,
                            "profiles",
                            ["profile_id"],
                            ["id"],
                            ondelete="SET NULL",
                        )
                    if need_ck:
                        batch_op.create_check_constraint(_COVER_CK, _JUDGE_CHECK_SQL)
            if "profile_id" in _column_names(bind, "cover_letters") and (
                _COVER_IX not in _index_names(bind, "cover_letters")
            ):
                op.create_index(_COVER_IX, "cover_letters", ["profile_id"], unique=False)

        if _has_table(bind, "profiles"):
            existing_cols = _column_names(bind, "profiles")
            missing = [(n, f) for n, f in _PROFILE_COLUMNS if n not in existing_cols]
            if missing:
                with op.batch_alter_table("profiles") as batch_op:
                    for _col_name, make_col in missing:
                        batch_op.add_column(make_col())
    finally:
        if is_sqlite:
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")
            bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")

    _verify_sqlite_integrity(bind)


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    if is_sqlite:
        bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        if _has_table(bind, "profiles"):
            existing_cols = _column_names(bind, "profiles")
            to_drop = [n for n, _ in reversed(_PROFILE_COLUMNS) if n in existing_cols]
            if to_drop:
                with op.batch_alter_table("profiles") as batch_op:
                    for col_name in to_drop:
                        batch_op.drop_column(col_name)

        if _has_table(bind, "cover_letters"):
            if _COVER_IX in _index_names(bind, "cover_letters"):
                op.drop_index(_COVER_IX, table_name="cover_letters")
            existing_cols = _column_names(bind, "cover_letters")
            to_drop = [n for n, _ in reversed(_COVER_LETTER_COLUMNS) if n in existing_cols]
            fk_names = [name for name in _cover_profile_fk_names(bind) if name]
            ck_names = [
                ck["name"]
                for ck in sa.inspect(bind).get_check_constraints("cover_letters")
                if ck.get("name")
                and (ck["name"] == _COVER_CK or "judge_score" in (ck.get("sqltext") or ""))
            ]
            if to_drop or fk_names or ck_names:
                with op.batch_alter_table("cover_letters") as batch_op:
                    for ck_name in ck_names:
                        batch_op.drop_constraint(ck_name, type_="check")
                    for fk_name in fk_names:
                        batch_op.drop_constraint(fk_name, type_="foreignkey")
                    for col_name in to_drop:
                        batch_op.drop_column(col_name)

        if _has_table(bind, "resumes"):
            existing_cols = _column_names(bind, "resumes")
            to_drop = [n for n, _ in reversed(_RESUME_COLUMNS) if n in existing_cols]
            ck_names = [
                ck["name"]
                for ck in sa.inspect(bind).get_check_constraints("resumes")
                if ck.get("name")
                and (ck["name"] == _RESUME_CK or "judge_score" in (ck.get("sqltext") or ""))
            ]
            if to_drop or ck_names:
                with op.batch_alter_table("resumes") as batch_op:
                    for ck_name in ck_names:
                        batch_op.drop_constraint(ck_name, type_="check")
                    for col_name in to_drop:
                        batch_op.drop_column(col_name)
    finally:
        if is_sqlite:
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")
            bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")

    _verify_sqlite_integrity(bind)

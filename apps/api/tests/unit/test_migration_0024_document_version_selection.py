"""Migration 0024: per-job selected flag on resumes and cover_letters."""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

from alembic.config import Config

from alembic import command

API_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = API_DIR / "alembic.ini"


def _upgrade(path: Path, revision: str = "head") -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path.as_posix()}")
    command.upgrade(cfg, revision)


def _downgrade(path: Path, revision: str) -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path.as_posix()}")
    command.downgrade(cfg, revision)


def test_0024_document_version_selection_roundtrip(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "roundtrip-0024.db"
    monkeypatch.setenv("CIOS_DATABASE_URL", f"sqlite:///{path.as_posix()}")
    _upgrade(path)

    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == (
            "0024_document_version_selection"
        )
        for table in ("resumes", "cover_letters"):
            cols = {r[1]: r for r in conn.execute(f"PRAGMA table_info('{table}')")}
            assert "selected" in cols
            assert cols["selected"][3] == 1  # NOT NULL

        # Defaults to 0 for pre-existing / newly inserted rows.
        user_id, resume_id, cover_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        conn.execute(
            "INSERT INTO users (id, email, role, created_at, updated_at) VALUES (?, ?, 'user', datetime('now'), datetime('now'))",
            (user_id, f"m0024-{uuid.uuid4().hex[:8]}@example.com"),
        )
        conn.execute(
            "INSERT INTO resumes (id, user_id, kind, version, approved, content, created_at, updated_at) "
            "VALUES (?, ?, 'master', 1, 0, '{}', datetime('now'), datetime('now'))",
            (resume_id, user_id),
        )
        conn.execute(
            "INSERT INTO cover_letters (id, user_id, kind, version, approved, content, created_at, updated_at) "
            "VALUES (?, ?, 'master', 1, 0, '{}', datetime('now'), datetime('now'))",
            (cover_id, user_id),
        )
        assert conn.execute("SELECT selected FROM resumes WHERE id=?", (resume_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT selected FROM cover_letters WHERE id=?", (cover_id,)).fetchone()[0] == 0
        conn.commit()
    finally:
        conn.close()

    _downgrade(path, "0023_tailoring_history_and_crm_activity")
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == (
            "0023_tailoring_history_and_crm_activity"
        )
        for table in ("resumes", "cover_letters"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info('{table}')")}
            assert "selected" not in cols
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    _upgrade(path)
    conn = sqlite3.connect(path)
    try:
        for table in ("resumes", "cover_letters"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info('{table}')")}
            assert "selected" in cols
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

"""Database URL precedence (W4-8): process env > .env > default.

``src/core/database.py`` wires ``DATABASE_URL`` to the settings object
(which loads ``.env``), so a ``CIOS_DATABASE_URL`` set in
``apps/api/.env`` is honoured — it used to be silently ignored because
``database.py`` read ``os.environ`` directly. Each case runs a fresh
interpreter (module-level ``DATABASE_URL`` / settings are read once at
import, exactly as a real process reads them) against throwaway paths
under ``tmp_path`` only; no live DB is touched. The env-var case also
guards the precedence rule: a test/operator override must never lose
to a stale ``.env`` value.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

API_DIR = Path(__file__).resolve().parents[2]  # apps/api
_SECRETS = {"CIOS_INSTALL_TOKEN": "test-install-token-01",
            "CIOS_JWT_SECRET": "test-jwt-secret-1234"}

_CODE_URL = ("from src.core.database import DATABASE_URL; "
             "print('DATABASE_URL=' + DATABASE_URL)")
_CODE_INIT = ("from src.core.database import DATABASE_URL, init_db; "
              "print('DATABASE_URL=' + DATABASE_URL); init_db(); print('init_db OK')")


def _run(*, cwd, env_extra, code):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CIOS_")}
    env.update(_SECRETS)
    env["PYTHONPATH"] = str(API_DIR)
    env.update(env_extra)
    return subprocess.run([sys.executable, "-c", code], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=300, check=False)


def test_process_env_wins_over_dotenv(tmp_path):
    """Explicit process-environment CIOS_DATABASE_URL beats .env."""
    dotenv_db = tmp_path / "dotenv.db"
    env_db = tmp_path / "env.db"
    (tmp_path / ".env").write_text(f"CIOS_DATABASE_URL=sqlite:///{dotenv_db}\n")
    r = _run(cwd=tmp_path, env_extra={"CIOS_DATABASE_URL": f"sqlite:///{env_db}"},
             code=_CODE_URL)
    assert r.returncode == 0, r.stderr
    assert f"DATABASE_URL=sqlite:///{env_db}" in r.stdout


def test_dotenv_value_is_honoured(tmp_path):
    """CIOS_DATABASE_URL from apps/api/.env is honoured with no env var set."""
    dotenv_db = tmp_path / "dotenv.db"
    (tmp_path / ".env").write_text(f"CIOS_DATABASE_URL=sqlite:///{dotenv_db}\n")
    r = _run(cwd=tmp_path, env_extra={}, code=_CODE_URL)
    assert r.returncode == 0, r.stderr
    assert f"DATABASE_URL=sqlite:///{dotenv_db}" in r.stdout


def test_default_unchanged_when_nothing_set(tmp_path):
    """No env var, no .env → the existing default sqlite:///./cios.db."""
    r = _run(cwd=tmp_path, env_extra={}, code=_CODE_URL)
    assert r.returncode == 0, r.stderr
    assert "DATABASE_URL=sqlite:///./cios.db" in r.stdout


def test_init_db_converges_on_throwaway_db(tmp_path):
    """A fresh init_db() on a throwaway DB converges on Alembic head.

    Runs with cwd=apps/api because alembic.ini's script_location is
    relative and resolves against the process cwd (real startup runs
    from apps/api). The env var points at the throwaway file, and
    alembic/env.py prefers the env var, so the upgrade targets the
    throwaway DB only; apps/api has no .env file.
    """
    db_path = tmp_path / "init.db"
    r = _run(cwd=API_DIR,
             env_extra={"CIOS_DATABASE_URL": f"sqlite:///{db_path}"},
             code=_CODE_INIT)
    assert r.returncode == 0, r.stderr
    assert "init_db OK" in r.stdout
    conn = sqlite3.connect(db_path)
    tables = [t[0] for t in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    (ver,) = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    data_rows = sum(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                    for t in tables if t != "alembic_version")
    conn.close()
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    expected_head = ScriptDirectory.from_config(cfg).get_current_head()
    assert expected_head is not None
    assert ver == expected_head
    assert "qa_memories" in tables
    assert "agent_playbooks" in tables
    assert {"application_batches", "application_batch_items", "networking_contacts",
            "rejection_learning_events", "email_accounts"} <= set(tables)
    assert {"agent_threads", "agent_messages", "agent_input_requests",
            "automation_rules", "follow_up_templates"} <= set(tables)
    assert {"channel_cards", "channel_cursors", "follow_up_schedule"} <= set(tables)
    assert {"tailoring_runs", "tailoring_artifacts", "contact_activity",
            "contact_proposals"} <= set(tables)
    assert len(tables) == 50  # 49 data tables + alembic_version
    assert data_rows == 0

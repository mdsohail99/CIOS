from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from alembic import command
from src.core.audit import verify_chain, write_audit
from src.core.backup import create_backup, restore_backup
from src.models.models import (
    AgentPlaybook,
    Application,
    ApplicationBatch,
    ApplicationBatchItem,
    ApplicationEvent,
    AuditLog,
    ChannelCard,
    ChannelCursor,
    ContactActivity,
    ContactProposal,
    CoverLetter,
    Email,
    EmailAccount,
    FollowUp,
    FollowUpSchedule,
    Interview,
    InterviewPrep,
    Job,
    JobSkill,
    NetworkingContact,
    Offer,
    Profile,
    QaMemory,
    RejectionLearningEvent,
    Resume,
    Skill,
    TailoringArtifact,
    TailoringRun,
    User,
    VoiceSession,
)

API_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = API_DIR / "alembic.ini"


def _own_db_url(monkeypatch, path: Path) -> None:
    """Pin CIOS_DATABASE_URL to this test's DB.

    ``alembic/env.py`` prefers the process environment over the URL in
    the Config object, so without this an ambient CIOS_DATABASE_URL
    (operator or CI) would migrate that database instead of tmp_path.
    """
    monkeypatch.setenv("CIOS_DATABASE_URL", f"sqlite:///{path.as_posix()}")


def _upgrade(path: Path, revision: str = "head") -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path.as_posix()}")
    command.upgrade(cfg, revision)


def _fk_engine(path: Path):
    engine = create_engine(
        f"sqlite:///{path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 5.0},
    )

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine


def _seed_fk_rows(session):
    user_id, profile_id, job_id, skill_id = (str(uuid.uuid4()) for _ in range(4))
    resume_id, cover_id, app_id = (str(uuid.uuid4()) for _ in range(3))
    user = User(id=user_id, email=f"{user_id}@example.test")
    profile = Profile(id=profile_id, user_id=user_id, name="Primary")
    job = Job(
        id=job_id, source="test", external_id=job_id, content_hash=job_id,
        title="Engineer", company="Example", location="Remote",
    )
    skill = Skill(id=skill_id, name=f"skill-{skill_id}")
    session.add(user)
    session.flush()
    session.add_all([profile, job, skill])
    session.flush()

    resume = Resume(id=resume_id, user_id=user_id, profile_id=profile_id,
                    kind="master", content={"version": 1})
    cover = CoverLetter(id=cover_id, user_id=user_id, kind="master",
                        content={"version": 1})
    job_skill = JobSkill(id=str(uuid.uuid4()), job_id=job_id, skill_id=skill_id)
    application = Application(
        id=app_id, user_id=user_id, profile_id=profile_id, job_id=job_id,
        resume_id=resume_id, cover_letter_id=cover_id, status="draft",
    )
    session.add_all([resume, cover, job_skill])
    session.flush()
    session.add(application)
    session.flush()

    children = [
        ApplicationEvent(id=str(uuid.uuid4()), application_id=app_id,
                         user_id=user_id, event_type="created", to_status="draft"),
        Email(id=str(uuid.uuid4()), user_id=user_id, gmail_id=f"mail-{app_id}",
              application_id=app_id),
        Interview(id=str(uuid.uuid4()), user_id=user_id, application_id=app_id),
        InterviewPrep(id=str(uuid.uuid4()), user_id=user_id,
                      application_id=app_id),
        FollowUp(id=str(uuid.uuid4()), user_id=user_id, application_id=app_id),
        Offer(id=str(uuid.uuid4()), user_id=user_id, application_id=app_id),
        VoiceSession(id=str(uuid.uuid4()), user_id=user_id,
                     application_id=app_id, transcript={"text": "hello"}),
    ]
    session.add_all(children)
    session.flush()
    return {
        "user": user, "profile": profile, "job": job, "skill": skill,
        "resume": resume, "cover": cover, "job_skill": job_skill,
        "application": application, "children": children,
    }


def test_fresh_migrations_preserve_writable_foreign_keys(tmp_path, monkeypatch):
    path = tmp_path / "fresh.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path)
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    with Session() as session:
        rows = _seed_fk_rows(session)
        rows["resume"].content = {"version": 2}
        rows["cover"].content = {"version": 2}
        rows["job_skill"].required = False
        rows["application"].status = "applied"
        for child in rows["children"]:
            if isinstance(child, ApplicationEvent):
                child.to_status = "applied"
            elif isinstance(child, Email):
                child.subject = "Updated"
            elif isinstance(child, Interview):
                child.notes = "Updated"
            elif isinstance(child, InterviewPrep):
                child.company_research = "Updated"
            elif isinstance(child, FollowUp):
                child.subject = "Updated"
            elif isinstance(child, Offer):
                child.growth_notes = "Updated"
            elif isinstance(child, VoiceSession):
                child.feedback = "Updated"
        session.commit()

    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert connection.exec_driver_sql("PRAGMA journal_mode").scalar().lower() == "wal"
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert connection.execute(text("SELECT status FROM applications")).scalar() == "applied"
        assert connection.execute(text("SELECT COUNT(*) FROM application_events")).scalar() == 1
    engine.dispose()


def test_pre_0011_stale_foreign_keys_and_unique_profile_index_are_repaired(tmp_path, monkeypatch):
    path = tmp_path / "pre-0011.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0010_multi_profile_and_profile_resumes")
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        rows = _seed_fk_rows(session)
        user_id, profile_id = rows["user"].id, rows["profile"].id
        expected = {
            "resumes": rows["resume"].id,
            "cover_letters": rows["cover"].id,
            "job_skills": rows["job_skill"].id,
            "applications": rows["application"].id,
            "application_events": rows["children"][0].id,
            "emails": rows["children"][1].id,
            "interviews": rows["children"][2].id,
            "interview_prep": rows["children"][3].id,
            "follow_ups": rows["children"][4].id,
            "offers": rows["children"][5].id,
            "voice_sessions": rows["children"][6].id,
        }
        session.commit()

    raw = sqlite3.connect(path)
    raw.execute("PRAGMA foreign_keys=OFF")
    raw.execute("PRAGMA legacy_alter_table=ON")
    raw.execute("CREATE UNIQUE INDEX uq_profiles_user_id ON profiles(user_id)")
    for table in ("resumes", "cover_letters", "job_skills", "applications"):
        ddl = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
        stale_ddl = re.sub(
            rf"CREATE TABLE {table}\b", f"CREATE TABLE {table}__stale", ddl, count=1
        ).replace("REFERENCES jobs", "REFERENCES jobs_migration_old")
        raw.execute(stale_ddl)
        columns = ", ".join(
            f'"{row[1]}"' for row in raw.execute(f'PRAGMA table_info("{table}")')
        )
        raw.execute(
            f'INSERT INTO "{table}__stale" ({columns}) SELECT {columns} FROM "{table}"'
        )
        raw.execute(f'DROP TABLE "{table}"')
        raw.execute(f'ALTER TABLE "{table}__stale" RENAME TO "{table}"')
    raw.execute("PRAGMA legacy_alter_table=OFF")
    raw.commit()
    raw.close()
    engine.dispose()

    _upgrade(path)
    upgraded = sqlite3.connect(path)
    try:
        ddl_rows = upgraded.execute(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
        ).fetchall()
        assert not [
            (name, sql) for name, sql in ddl_rows
            if re.search(r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b", sql)
        ]
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []
        assert upgraded.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        for table, row_id in expected.items():
            assert upgraded.execute(
                f'SELECT id FROM "{table}"'
            ).fetchone()[0] == row_id
        upgraded.execute(
            "INSERT INTO profiles (id, user_id, name, is_active, location, job_types, "
            "industries, roles, salary_must_be_disclosed, allow_auto_apply_undisclosed_salary, "
            "blocklisted_companies, blocklisted_keywords, notification_preferences, created_at, updated_at) "
            "VALUES (?, ?, 'Second', 1, '[]', '[]', '[]', '[]', 0, 0, '[]', '[]', '{}', "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (str(uuid.uuid4()), user_id),
        )
        assert upgraded.execute(
            "SELECT COUNT(*) FROM profiles WHERE user_id=?", (user_id,)
        ).fetchone()[0] == 2
        assert upgraded.execute("SELECT id FROM profiles WHERE id=?", (profile_id,)).fetchone()
    finally:
        upgraded.close()


def test_concurrent_audit_writes_are_serialized_on_wal_sqlite(tmp_path, monkeypatch):
    path = tmp_path / "audit.db"
    _own_db_url(monkeypatch, path)
    engine = _fk_engine(path)
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        User.__table__.create(connection)
        AuditLog.__table__.create(connection)
    engine.dispose()
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    barrier = threading.Barrier(10)

    def write_many(worker: int) -> None:
        barrier.wait()
        with Session() as session:
            for entry in range(10):
                write_audit(
                    session, actor=f"worker:{worker}", action="test.write",
                    entity_type="test", entity_id=f"{worker}:{entry}",
                )
            session.commit()

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(write_many, range(10)))

    with Session() as session:
        sequences = [row[0] for row in session.query(AuditLog.seq).order_by(AuditLog.seq)]
        assert sequences == list(range(1, 101))
        assert verify_chain(session)[0] is True
    engine.dispose()


def test_wal_backup_restore_copies_committed_data_and_removes_sidecars(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    _own_db_url(monkeypatch, source)
    connection = sqlite3.connect(source)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT)")
    connection.execute("INSERT INTO records VALUES (1, 'from-wal')")
    connection.commit()
    assert Path(f"{source}-wal").exists()

    info = create_backup(source, tmp_path / "backups")
    connection.execute("INSERT INTO records VALUES (2, 'discard-me')")
    connection.commit()
    connection.close()

    Path(f"{source}-wal").write_bytes(b"stale wal")
    Path(f"{source}-shm").write_bytes(b"stale shm")
    result = restore_backup(tmp_path / "backups" / info.filename, source)
    assert result["restored"] is True
    assert not Path(f"{source}-wal").exists()
    assert not Path(f"{source}-shm").exists()
    restored = sqlite3.connect(source)
    try:
        assert restored.execute("SELECT value FROM records").fetchall() == [("from-wal",)]
    finally:
        restored.close()


_OWNER_CODE = """
import json
from sqlalchemy import text
from src.core import database

calls = []
database.restrict_owner_only = lambda path: calls.append(str(path))
for _ in range(5):
    with database.engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    database.engine.dispose()
print("CALLS=" + json.dumps(calls))
"""


def test_owner_restriction_hits_db_file_once_and_never_the_parent_dir(tmp_path, monkeypatch):
    """The SQLite ``connect`` listener must not ACL the DB's parent dir
    (the code checkout for the default url) and must restrict the file at
    most once per process, not on every connection."""
    db_path = tmp_path / "owner.db"
    # Fake a checkout: the parent dir is repo-owned, so it must be skipped.
    (tmp_path / ".git").mkdir()
    _own_db_url(monkeypatch, db_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CIOS_")}
    env.update({
        "CIOS_DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "CIOS_INSTALL_TOKEN": "test-install-token-01",
        "CIOS_JWT_SECRET": "test-jwt-secret-1234",
        "PYTHONPATH": str(API_DIR),
    })
    r = subprocess.run([sys.executable, "-c", _OWNER_CODE], check=False, cwd=str(API_DIR),
                       env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    (line,) = [ln for ln in r.stdout.splitlines() if ln.startswith("CALLS=")]
    calls = json.loads(line[len("CALLS="):])
    restricted = {os.path.normcase(os.path.abspath(p)) for p in calls}
    # The DB file is restricted exactly once; WAL sidecars may exist
    # after the first connection and are then restricted once each.
    assert os.path.normcase(str(db_path.resolve())) in restricted
    assert len(calls) == len(restricted)  # no path restricted twice
    allowed = {os.path.normcase(str(db_path.resolve()))} | {
        os.path.normcase(str(Path(f"{db_path}-{suffix}").resolve()))
        for suffix in ("wal", "shm")
    }
    assert restricted <= allowed
    assert os.path.normcase(str(tmp_path.resolve())) not in restricted


def _audit_tables(path: Path):
    engine = _fk_engine(path)
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        User.__table__.create(connection)
        AuditLog.__table__.create(connection)
    engine.dispose()
    return _fk_engine(path)


def test_write_audit_rolls_back_savepoint_when_flush_fails(tmp_path, monkeypatch):
    """A failure inside an existing transaction must release the savepoint.

    Without the cleanup the ``audit_seq_write`` savepoint (and the SQLite
    transaction it opened) stayed on the connection after the exception.
    """
    path = tmp_path / "audit-savepoint.db"
    _own_db_url(monkeypatch, path)
    engine = _audit_tables(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    with Session() as session:
        session.add(User(id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test"))
        session.flush()  # an explicit transaction now exists -> savepoint path
        write_audit(session, actor="test", action="ok", entity_type="t", entity_id="1")
        session.commit()
        baseline = session.query(AuditLog).count()

        # Re-open a caller transaction; write_audit must leave it open.
        session.add(User(id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test"))
        session.flush()
        raw = session.connection().connection.driver_connection
        assert raw.in_transaction is True

        def boom(*_args, **_kwargs):
            raise RuntimeError("flush exploded")

        monkeypatch.setattr(session, "flush", boom)
        with pytest.raises(RuntimeError, match="flush exploded"):
            write_audit(session, actor="test", action="fail", entity_type="t", entity_id="2")

        assert raw.in_transaction is True  # the caller's transaction is still open
        with pytest.raises(sqlite3.OperationalError, match="no such savepoint"):
            raw.execute("ROLLBACK TO SAVEPOINT audit_seq_write")
        assert raw.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] == baseline
    engine.dispose()


def test_write_audit_rolls_back_its_own_begin_when_flush_fails(tmp_path, monkeypatch):
    """When write_audit opened ``BEGIN IMMEDIATE`` itself, a failure must
    roll that transaction back, not leave it open on the connection."""
    path = tmp_path / "audit-begin.db"
    _own_db_url(monkeypatch, path)
    engine = _audit_tables(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    with Session() as session:
        def boom(*_args, **_kwargs):
            raise RuntimeError("flush exploded")

        monkeypatch.setattr(session, "flush", boom)
        with pytest.raises(RuntimeError, match="flush exploded"):
            write_audit(session, actor="test", action="fail", entity_type="t", entity_id="1")
        raw = session.connection().connection.driver_connection
        assert raw.in_transaction is False
    engine.dispose()

    check = sqlite3.connect(path)
    try:
        assert check.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] == 0
    finally:
        check.close()


def test_wal_backup_under_open_write_transaction(tmp_path, monkeypatch):
    """Online backup of a WAL DB must ignore an uncommitted writer.

    The backup API reads through WAL: the backup holds committed data
    only, is internally consistent, and uncommitted rows never leak in.
    """
    source = tmp_path / "live.db"
    _own_db_url(monkeypatch, source)
    _upgrade(source)
    engine = _fk_engine(source)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        rows = _seed_fk_rows(session)
        rows["user"].name = "Committed Name"
        session.commit()
        user_id = rows["user"].id
    engine.dispose()

    writer = sqlite3.connect(source, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE users SET name='UNCOMMITTED-PROBE'")
        assert writer.execute(
            "SELECT name FROM users WHERE id=?", (user_id,)
        ).fetchone()[0] == "UNCOMMITTED-PROBE"
        info = create_backup(source, tmp_path / "backups")
    finally:
        writer.execute("ROLLBACK")
        writer.close()

    check = sqlite3.connect(tmp_path / "backups" / info.filename)
    try:
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert check.execute(
            "SELECT name FROM users WHERE id=?", (user_id,)
        ).fetchone()[0] == "Committed Name"
        assert check.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        check.close()


def test_owner_restriction_covers_sidecars_but_not_repo_parent_dir(tmp_path, monkeypatch):
    """The DB file and WAL sidecars are restricted; a repo-owned parent
    directory (one with a ``.git`` ancestor) never is."""
    from src.core import database as database_module

    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    data_dir = checkout / "data"
    data_dir.mkdir()
    db_path = data_dir / "owned.db"
    db_path.touch()  # the connect listener always runs against an existing file

    calls: list[str] = []
    monkeypatch.setattr(database_module, "restrict_owner_only",
                        lambda path: calls.append(str(path)))
    monkeypatch.setattr(database_module, "DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setattr(database_module, "_owner_restricted", set())
    monkeypatch.setattr(database_module, "_sidecar_checks", 0)
    monkeypatch.setattr(database_module, "_dir_restricted", False)

    database_module._restrict_db_file_once()
    assert calls == [str(db_path.resolve())]  # sidecars not created yet

    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE probe (value TEXT)")
        connection.execute("INSERT INTO probe VALUES ('wal')")
        connection.commit()
        assert Path(f"{db_path}-wal").exists()
        database_module._restrict_db_file_once()
    finally:
        connection.close()

    restricted = {os.path.normcase(str(Path(p).resolve())) for p in calls}
    assert os.path.normcase(str(db_path.resolve())) in restricted
    assert os.path.normcase(str(Path(f"{db_path}-wal").resolve())) in restricted
    assert os.path.normcase(str(data_dir.resolve())) not in restricted


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL semantics only")
def test_restrict_owner_only_directory_grant_is_inherited_by_new_children(tmp_path, monkeypatch):
    """A directory grant without (OI)(CI) leaves files created in it later
    with no owner ACE, so the owner can be locked out of its own new files."""
    from src.core.database import restrict_owner_only

    _own_db_url(monkeypatch, tmp_path / "ambient.db")  # an ambient URL must not matter
    identity = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True, text=True, check=True,
    ).stdout
    sid = re.search(r"S-1-[\d-]+", identity).group()
    user = identity.strip().split(",")[0].strip('"')

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    restrict_owner_only(data_dir)

    created = data_dir / "created-after.log"
    created.write_text("owner-readable")
    assert created.read_text() == "owner-readable"

    def icacls(*args: str) -> str:
        return subprocess.run(
            ["icacls", *args], capture_output=True, text=True, check=True
        ).stdout

    assert "(OI)(CI)" in icacls(str(data_dir))
    # icacls prints trustee names; (I) marks the ACE as inherited.
    assert re.search(rf"{re.escape(user)}:\(I\)\(F\)", icacls(str(created)), re.IGNORECASE)
    # /save prints the raw SDDL: the SID with the FA (full control, "(F)") mask.
    saved = tmp_path / "created-after.acl"
    icacls(str(created), "/save", str(saved))
    assert f"(A;ID;FA;;;{sid})" in saved.read_bytes().decode("utf-16-le")


def _downgrade(path: Path, revision: str) -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path.as_posix()}")
    command.downgrade(cfg, revision)


def _stamp(path: Path, revision: str) -> None:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path.as_posix()}")
    command.stamp(cfg, revision)


def test_0012_job_language_and_quality_upgrade_idempotent_and_downgrade(tmp_path, monkeypatch):
    path = tmp_path / "pre-0012.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0011_fix_jobs_fk")

    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        rows = _seed_fk_rows(session)
        expected = {
            "jobs": rows["job"].id,
            "resumes": rows["resume"].id,
            "cover_letters": rows["cover"].id,
            "job_skills": rows["job_skill"].id,
            "applications": rows["application"].id,
            "application_events": rows["children"][0].id,
            "emails": rows["children"][1].id,
            "interviews": rows["children"][2].id,
            "interview_prep": rows["children"][3].id,
            "follow_ups": rows["children"][4].id,
            "offers": rows["children"][5].id,
            "voice_sessions": rows["children"][6].id,
        }
        session.commit()
    engine.dispose()

    # Strip the 0012 columns/index so we test upgrading an authentic pre-0012 DB.
    raw = sqlite3.connect(path)
    try:
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("PRAGMA legacy_alter_table=ON")
        raw.execute("DROP INDEX IF EXISTS ix_jobs_language")
        for col in ("expires_at", "quality_status", "language"):
            raw.execute(f'ALTER TABLE jobs DROP COLUMN "{col}"')
        raw.commit()
        pre_cols = {row[1] for row in raw.execute("PRAGMA table_info('jobs')")}
        assert not ({"language", "quality_status", "expires_at"} & pre_cols)
        pre_indexes = {row[1] for row in raw.execute("PRAGMA index_list('jobs')")}
        assert "ix_jobs_language" not in pre_indexes
    finally:
        raw.execute("PRAGMA legacy_alter_table=OFF")
        raw.execute("PRAGMA foreign_keys=ON")
        raw.close()

    _upgrade(path, "0012_job_language_and_quality")

    def _assert_upgraded_state() -> None:
        conn = sqlite3.connect(path)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0012_job_language_and_quality"
            )
            cols = {row[1] for row in conn.execute("PRAGMA table_info('jobs')")}
            assert {"language", "quality_status", "expires_at"} <= cols
            indexes = {row[1]: row[2] for row in conn.execute("PRAGMA index_list('jobs')")}
            assert "ix_jobs_language" in indexes
            assert indexes["ix_jobs_language"] == 0  # non-unique index
            idx_cols = [row[2] for row in conn.execute("PRAGMA index_info('ix_jobs_language')")]
            assert idx_cols == ["language"]

            ddl_rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()
            assert not [
                (name, sql)
                for name, sql in ddl_rows
                if re.search(r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b", sql)
            ]
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            for table, row_id in expected.items():
                assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
        finally:
            conn.close()

    _assert_upgraded_state()

    # Idempotency: running upgrade again at 0012 AND re-running 0012 after re-stamping 0011.
    _upgrade(path, "0012_job_language_and_quality")
    _stamp(path, "0011_fix_jobs_fk")
    _upgrade(path, "0012_job_language_and_quality")
    _assert_upgraded_state()

    # Verify writable columns + FK enforcement after 0012.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        job = session.get(Job, expected["jobs"])
        assert job is not None
        job.language = "de"
        job.quality_status = "clean"
        job.expires_at = datetime(2026, 12, 31, tzinfo=UTC)
        session.commit()
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT language, quality_status, expires_at FROM jobs WHERE id = :id"),
            {"id": expected["jobs"]},
        ).one()
        assert row[0] == "de"
        assert row[1] == "clean"
        assert row[2] is not None
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()

    # Verify clean downgrade removes index and 3 columns while keeping rows & FKs intact.
    _downgrade(path, "0011_fix_jobs_fk")
    conn = sqlite3.connect(path)
    try:
        assert (
            conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "0011_fix_jobs_fk"
        )
        cols = {row[1] for row in conn.execute("PRAGMA table_info('jobs')")}
        assert not ({"language", "quality_status", "expires_at"} & cols)
        indexes = {row[1] for row in conn.execute("PRAGMA index_list('jobs')")}
        assert "ix_jobs_language" not in indexes
        ddl_rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
        ).fetchall()
        assert not [
            (name, sql)
            for name, sql in ddl_rows
            if re.search(r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b", sql)
        ]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        for table, row_id in expected.items():
            assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
    finally:
        conn.close()

    # Re-upgrading from downgraded 0011 back to 0012 converges cleanly.
    _upgrade(path, "0012_job_language_and_quality")
    _assert_upgraded_state()


def test_0013_tailoring_and_profile_qa_roundtrip_and_constraints(tmp_path, monkeypatch):
    """Verify clean upgrade and populated 0012 -> 0013 -> 0012 -> 0013 round-trip."""
    path = tmp_path / "roundtrip-0013.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0013_tailoring_and_profile_qa")

    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        rows = _seed_fk_rows(session)
        expected = {
            "users": rows["user"].id,
            "profiles": rows["profile"].id,
            "jobs": rows["job"].id,
            "resumes": rows["resume"].id,
            "cover_letters": rows["cover"].id,
            "job_skills": rows["job_skill"].id,
            "applications": rows["application"].id,
            "application_events": rows["children"][0].id,
            "emails": rows["children"][1].id,
            "interviews": rows["children"][2].id,
            "interview_prep": rows["children"][3].id,
            "follow_ups": rows["children"][4].id,
            "offers": rows["children"][5].id,
            "voice_sessions": rows["children"][6].id,
        }
        session.commit()
    engine.dispose()

    def _assert_0013_state() -> None:
        conn = sqlite3.connect(path)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0013_tailoring_and_profile_qa"
            )
            resume_cols = {r[1] for r in conn.execute("PRAGMA table_info('resumes')")}
            assert {
                "language", "judge_score", "judge_feedback", "grounding_report",
                "recruiter_review", "pdf_artifact_key", "docx_artifact_key",
            } <= resume_cols
            cover_cols = {r[1] for r in conn.execute("PRAGMA table_info('cover_letters')")}
            assert {
                "profile_id", "language", "judge_score", "judge_feedback",
                "grounding_report", "pdf_artifact_key", "docx_artifact_key",
            } <= cover_cols
            profile_cols = {r[1] for r in conn.execute("PRAGMA table_info('profiles')")}
            assert {
                "work_authorization", "requires_sponsorship", "notice_period",
                "willing_to_relocate", "eeo_defaults", "phone", "linkedin_url",
                "portfolio_url",
            } <= profile_cols

            cover_indexes = {r[1]: r[2] for r in conn.execute("PRAGMA index_list('cover_letters')")}
            assert "ix_cover_letters_profile_id" in cover_indexes
            assert cover_indexes["ix_cover_letters_profile_id"] == 0

            ddl_rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()
            assert not [
                (name, sql)
                for name, sql in ddl_rows
                if re.search(
                    r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_]\w*",
                    sql,
                )
            ]
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            for table, row_id in expected.items():
                assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
        finally:
            conn.close()

        check_engine = _fk_engine(path)
        try:
            insp = inspect(check_engine)
            cover_fks = [
                fk for fk in insp.get_foreign_keys("cover_letters")
                if fk.get("referred_table") == "profiles"
                and fk.get("constrained_columns") == ["profile_id"]
            ]
            assert len(cover_fks) == 1
            assert cover_fks[0].get("options", {}).get("ondelete", "").upper() == "SET NULL"
            resume_cks = insp.get_check_constraints("resumes")
            assert any("judge_score" in (ck.get("sqltext") or "") for ck in resume_cks)
            cover_cks = insp.get_check_constraints("cover_letters")
            assert any("judge_score" in (ck.get("sqltext") or "") for ck in cover_cks)
        finally:
            check_engine.dispose()

    def _assert_0012_state() -> None:
        conn = sqlite3.connect(path)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0012_job_language_and_quality"
            )
            resume_cols = {r[1] for r in conn.execute("PRAGMA table_info('resumes')")}
            assert not ({
                "language", "judge_score", "judge_feedback", "grounding_report",
                "recruiter_review", "pdf_artifact_key", "docx_artifact_key",
            } & resume_cols)
            cover_cols = {r[1] for r in conn.execute("PRAGMA table_info('cover_letters')")}
            assert not ({
                "profile_id", "language", "judge_score", "judge_feedback",
                "grounding_report", "pdf_artifact_key", "docx_artifact_key",
            } & cover_cols)
            profile_cols = {r[1] for r in conn.execute("PRAGMA table_info('profiles')")}
            assert not ({
                "work_authorization", "requires_sponsorship", "notice_period",
                "willing_to_relocate", "eeo_defaults", "phone", "linkedin_url",
                "portfolio_url",
            } & profile_cols)
            cover_indexes = {r[1] for r in conn.execute("PRAGMA index_list('cover_letters')")}
            assert "ix_cover_letters_profile_id" not in cover_indexes
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            for table, row_id in expected.items():
                assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
        finally:
            conn.close()

    # Fresh 0013 state check.
    _assert_0013_state()

    # Downgrade to 0012 -> authentic pre-0013 schema with populated rows -> upgrade to 0013.
    _downgrade(path, "0012_job_language_and_quality")
    _assert_0012_state()

    _upgrade(path, "0013_tailoring_and_profile_qa")
    _assert_0013_state()

    # Idempotency: re-run 0013 at 0013 and after re-stamping 0012.
    _upgrade(path, "0013_tailoring_and_profile_qa")
    _stamp(path, "0012_job_language_and_quality")
    _upgrade(path, "0013_tailoring_and_profile_qa")
    _assert_0013_state()

    # Verify writable columns, CheckConstraints, and FK SET NULL behavior.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        resume = session.get(Resume, expected["resumes"])
        cover = session.get(CoverLetter, expected["cover_letters"])
        profile = session.get(Profile, expected["profiles"])
        assert resume is not None and cover is not None and profile is not None
        resume.language = "en"
        resume.judge_score = 92
        resume.judge_feedback = {"clarity": 9}
        resume.grounding_report = {"verified": True}
        resume.recruiter_review = {"verdict": "strong"}
        resume.pdf_artifact_key = "artifacts/r1.pdf"
        resume.docx_artifact_key = "artifacts/r1.docx"

        cover.profile_id = profile.id
        cover.language = "en"
        cover.judge_score = 88
        cover.judge_feedback = {"tone": "fit"}
        cover.grounding_report = {"verified": True}
        cover.pdf_artifact_key = "artifacts/c1.pdf"
        cover.docx_artifact_key = "artifacts/c1.docx"

        profile.work_authorization = "US Citizen"
        profile.requires_sponsorship = False
        profile.notice_period = "2 weeks"
        profile.willing_to_relocate = True
        profile.eeo_defaults = {"veteran": "prefer_not"}
        profile.phone = "+1-555-0100"
        profile.linkedin_url = "https://linkedin.com/in/example"
        profile.portfolio_url = "https://example.dev"
        session.commit()

        # CheckConstraint rejects out-of-range judge_score (101 and -1).
        resume.judge_score = 101
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        cover = session.get(CoverLetter, expected["cover_letters"])
        assert cover is not None
        cover.judge_score = -1
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # Check ON DELETE SET NULL on cover_letters.profile_id.
        profile2 = Profile(id=str(uuid.uuid4()), user_id=expected["users"], name="Secondary")
        session.add(profile2)
        session.flush()
        cover = session.get(CoverLetter, expected["cover_letters"])
        assert cover is not None
        cover.profile_id = profile2.id
        session.commit()
        session.delete(profile2)
        session.commit()
        session.refresh(cover)
        assert cover.profile_id is None
    engine.dispose()

    # Complete 0013 -> 0012 -> 0013 round-trip after populated 0013 upgrades.
    _downgrade(path, "0012_job_language_and_quality")
    _assert_0012_state()
    _upgrade(path, "0013_tailoring_and_profile_qa")
    _assert_0013_state()


def test_0014_qa_memories_and_agent_playbooks_roundtrip_and_constraints(tmp_path, monkeypatch):
    """Verify 0014 on fresh DB, pre-0014 upgrade, constraints, FKs, and downgrade."""
    # 1) Fresh DB upgrade to 0014 creates both tables cleanly.
    fresh = tmp_path / "fresh-0014.db"
    _own_db_url(monkeypatch, fresh)
    _upgrade(fresh, "0014_qa_memories_and_agent_playbooks")

    # 2) Pre-0014 DB populated at 0013 -> upgrade to 0014 -> downgrade to 0013 -> upgrade to 0014.
    path = tmp_path / "upgrade-0014.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0013_tailoring_and_profile_qa")
    # Strip the 0014 tables if create_all in 0001 created them so we test true pre-0014 upgrade.
    _downgrade(path, "0013_tailoring_and_profile_qa")
    raw = sqlite3.connect(path)
    try:
        raw.execute("DROP TABLE IF EXISTS agent_playbooks")
        raw.execute("DROP TABLE IF EXISTS qa_memories")
        raw.commit()
    finally:
        raw.close()

    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        rows = _seed_fk_rows(session)
        expected = {
            "users": rows["user"].id,
            "profiles": rows["profile"].id,
            "jobs": rows["job"].id,
            "resumes": rows["resume"].id,
            "cover_letters": rows["cover"].id,
            "job_skills": rows["job_skill"].id,
            "applications": rows["application"].id,
        }
        session.commit()
    engine.dispose()

    def _assert_0014_state(db_file: Path) -> None:
        conn = sqlite3.connect(db_file)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0014_qa_memories_and_agent_playbooks"
            )
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert {"qa_memories", "agent_playbooks"} <= tables

            qa_cols = {r[1] for r in conn.execute("PRAGMA table_info('qa_memories')")}
            assert {
                "id", "user_id", "profile_id", "question_hash", "question_text",
                "answer_text", "field_category", "source", "confidence",
                "use_count", "created_at", "updated_at",
            } <= qa_cols
            pb_cols = {r[1] for r in conn.execute("PRAGMA table_info('agent_playbooks')")}
            assert {
                "id", "user_id", "profile_id", "ats_family", "domain_pattern",
                "rule_key", "rule_payload", "wins", "failures", "last_outcome",
                "created_at", "updated_at",
            } <= pb_cols

            qa_idx = {r[1] for r in conn.execute("PRAGMA index_list('qa_memories')")}
            assert {"ix_qa_memories_user_id", "ix_qa_memories_profile_id"} <= qa_idx
            pb_idx = {r[1] for r in conn.execute("PRAGMA index_list('agent_playbooks')")}
            assert {"ix_agent_playbooks_user_id", "ix_agent_playbooks_profile_id"} <= pb_idx

            ddl_rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()
            assert not [
                (name, sql)
                for name, sql in ddl_rows
                if re.search(
                    r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_]\w*",
                    sql,
                )
            ]
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            conn.close()

        check_engine = _fk_engine(db_file)
        try:
            insp = inspect(check_engine)
            for tbl in ("qa_memories", "agent_playbooks"):
                fks = insp.get_foreign_keys(tbl)
                user_fk = [
                    fk for fk in fks
                    if fk.get("referred_table") == "users" and fk.get("constrained_columns") == ["user_id"]
                ]
                profile_fk = [
                    fk for fk in fks
                    if fk.get("referred_table") == "profiles" and fk.get("constrained_columns") == ["profile_id"]
                ]
                assert len(user_fk) == 1
                assert user_fk[0].get("options", {}).get("ondelete", "").upper() == "CASCADE"
                assert len(profile_fk) == 1
                assert profile_fk[0].get("options", {}).get("ondelete", "").upper() == "SET NULL"

            qa_uqs = insp.get_unique_constraints("qa_memories")
            assert any(
                uq.get("column_names") == ["user_id", "profile_id", "question_hash"]
                for uq in qa_uqs
            )
            pb_uqs = insp.get_unique_constraints("agent_playbooks")
            assert any(
                uq.get("column_names") == ["user_id", "profile_id", "ats_family", "rule_key"]
                for uq in pb_uqs
            )
            qa_cks = insp.get_check_constraints("qa_memories")
            assert len(qa_cks) >= 3
            pb_cks = insp.get_check_constraints("agent_playbooks")
            assert len(pb_cks) >= 2
        finally:
            check_engine.dispose()

    _assert_0014_state(fresh)

    _upgrade(path, "0014_qa_memories_and_agent_playbooks")
    _assert_0014_state(path)

    # Idempotency: re-run at 0014 AND after re-stamping 0013.
    _upgrade(path, "0014_qa_memories_and_agent_playbooks")
    _stamp(path, "0013_tailoring_and_profile_qa")
    _upgrade(path, "0014_qa_memories_and_agent_playbooks")
    _assert_0014_state(path)

    # Existing rows preserved on pre-0014 upgrade.
    conn = sqlite3.connect(path)
    try:
        for table, row_id in expected.items():
            assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
    finally:
        conn.close()

    # Check constraints, unique constraints, and FK ON DELETE SET NULL / CASCADE behavior.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        p2 = Profile(id=str(uuid.uuid4()), user_id=expected["users"], name="Extra")
        session.add(p2)
        session.flush()

        mem = QaMemory(
            user_id=expected["users"],
            profile_id=p2.id,
            question_hash="a" * 64,
            question_text="Are you authorized to work?",
            answer_text="Yes",
            field_category="work_authorization",
            source="user",
            confidence=0.95,
            use_count=1,
        )
        pb = AgentPlaybook(
            user_id=expected["users"],
            profile_id=p2.id,
            ats_family="greenhouse",
            domain_pattern="*.greenhouse.io",
            rule_key="submit_button",
            rule_payload={"selector": "button[type=submit]"},
            wins=2,
            failures=0,
            last_outcome="submitted",
        )
        session.add_all([mem, pb])
        session.commit()

        # Unique constraint enforcement.
        session.add(
            QaMemory(
                user_id=expected["users"],
                profile_id=p2.id,
                question_hash="a" * 64,
                question_text="Dup?",
                answer_text="No",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            AgentPlaybook(
                user_id=expected["users"],
                profile_id=p2.id,
                ats_family="greenhouse",
                rule_key="submit_button",
                rule_payload={},
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # CheckConstraint enforcement.
        for bad_kwargs in (
            {"source": "bot"},
            {"confidence": 1.1},
            {"confidence": -0.1},
            {"use_count": -1},
        ):
            session.add(
                QaMemory(
                    user_id=expected["users"],
                    profile_id=p2.id,
                    question_hash="b" * 64,
                    question_text="Q",
                    answer_text="A",
                    **bad_kwargs,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        for bad_kwargs in ({"wins": -1}, {"failures": -1}):
            session.add(
                AgentPlaybook(
                    user_id=expected["users"],
                    profile_id=p2.id,
                    ats_family="lever",
                    rule_key="k",
                    rule_payload={},
                    **bad_kwargs,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # Deleting profile sets profile_id = NULL (ON DELETE SET NULL).
        session.delete(p2)
        session.commit()
        session.expire_all()
        mem = session.get(QaMemory, mem.id)
        pb = session.get(AgentPlaybook, pb.id)
        assert mem is not None and mem.profile_id is None
        assert pb is not None and pb.profile_id is None

        # Separate user deleted -> CASCADE removes its rows.
        u2 = User(id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")
        session.add(u2)
        session.flush()
        mem2 = QaMemory(
            user_id=u2.id,
            question_hash="c" * 64,
            question_text="Q2",
            answer_text="A2",
        )
        pb2 = AgentPlaybook(
            user_id=u2.id,
            ats_family="workday",
            rule_key="step_1",
            rule_payload={},
        )
        session.add_all([mem2, pb2])
        session.commit()
        mem2_id, pb2_id = mem2.id, pb2.id
        session.delete(u2)
        session.commit()
        session.expire_all()
        assert session.get(QaMemory, mem2_id) is None
        assert session.get(AgentPlaybook, pb2_id) is None
    engine.dispose()

    # Clean downgrade to 0013 and re-upgrade to 0014.
    _downgrade(path, "0013_tailoring_and_profile_qa")
    conn = sqlite3.connect(path)
    try:
        assert (
            conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "0013_tailoring_and_profile_qa"
        )
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "qa_memories" not in tables
        assert "agent_playbooks" not in tables
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    _upgrade(path, "0014_qa_memories_and_agent_playbooks")
    _assert_0014_state(path)


def test_0015_verified_submit_statuses_preserves_all_7_child_fks(tmp_path, monkeypatch):
    """Verify 0015 rebuild preserves all 7 child FKs, rows, and constraints."""
    child_tables = (
        "application_events",
        "emails",
        "interviews",
        "interview_prep",
        "follow_ups",
        "offers",
        "voice_sessions",
    )

    # 1) Fresh DB at 0015 (head at the time) has 14 statuses + 2 new columns + intact FKs.
    fresh = tmp_path / "fresh-0015.db"
    _own_db_url(monkeypatch, fresh)
    _upgrade(fresh, "0015_verified_submit_statuses")

    # 2) Seed a populated DB with User, Profile, Job, Application, and all 7 child tables,
    #    downgrade to authentic pre-0015 schema at 0014 (11 statuses, no receipt/screenshot cols),
    #    then upgrade back to 0015 and verify every child FK and row survives rebuild.
    path = tmp_path / "pre-0015.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0015_verified_submit_statuses")

    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        rows = _seed_fk_rows(session)
        user_id = rows["user"].id
        profile_id = rows["profile"].id
        app_id = rows["application"].id
        child_ids = {
            "application_events": rows["children"][0].id,
            "emails": rows["children"][1].id,
            "interviews": rows["children"][2].id,
            "interview_prep": rows["children"][3].id,
            "follow_ups": rows["children"][4].id,
            "offers": rows["children"][5].id,
            "voice_sessions": rows["children"][6].id,
        }
        session.commit()
    engine.dispose()

    # Downgrade 0015 -> 0014 strips the 2 cols and reverts status CHECK to the 11-status list.
    _downgrade(path, "0014_qa_memories_and_agent_playbooks")
    conn = sqlite3.connect(path)
    try:
        assert (
            conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "0014_qa_memories_and_agent_playbooks"
        )
        pre_cols = {r[1] for r in conn.execute("PRAGMA table_info('applications')")}
        assert "submission_receipt_json" not in pre_cols
        assert "confirmation_screenshot_key" not in pre_cols
        pre_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='applications'"
        ).fetchone()[0]
        assert "submission-unknown" not in pre_sql
    finally:
        conn.close()

    def _assert_0015_state(db_file: Path, *, check_rows: bool) -> None:
        c = sqlite3.connect(db_file)
        try:
            assert (
                c.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0015_verified_submit_statuses"
            )
            app_cols = {r[1] for r in c.execute("PRAGMA table_info('applications')")}
            assert {"submission_receipt_json", "confirmation_screenshot_key"} <= app_cols

            app_idx = {r[1] for r in c.execute("PRAGMA index_list('applications')")}
            assert {
                "ix_applications_user_id",
                "ix_applications_profile_id",
                "ix_applications_job_id",
            } <= app_idx

            ddl_rows = c.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()
            assert not [
                (name, sql)
                for name, sql in ddl_rows
                if re.search(
                    r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_]\w*|__v3_rebuild",
                    sql,
                )
            ]
            # Explicitly verify all 7 child table DDLs still reference "applications", not stale names.
            for tbl in child_tables:
                tbl_sql = c.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
                ).fetchone()[0]
                assert "REFERENCES applications" in tbl_sql or 'REFERENCES "applications"' in tbl_sql
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []

            if check_rows:
                assert c.execute("SELECT id FROM applications").fetchone()[0] == app_id
                for tbl in child_tables:
                    row = c.execute(
                        f'SELECT c.id FROM "{tbl}" c JOIN applications a ON c.application_id = a.id WHERE c.id = ?',
                        (child_ids[tbl],),
                    ).fetchone()
                    assert row is not None and row[0] == child_ids[tbl]
        finally:
            c.close()

        check_engine = _fk_engine(db_file)
        try:
            insp = inspect(check_engine)
            for tbl in child_tables:
                app_fks = [
                    fk for fk in insp.get_foreign_keys(tbl)
                    if fk.get("constrained_columns") == ["application_id"]
                ]
                assert len(app_fks) == 1
                assert app_fks[0]["referred_table"] == "applications"
            app_cks = insp.get_check_constraints("applications")
            assert any(
                all(s in (ck.get("sqltext") or "") for s in ("expired", "submission-unknown", "waiting-for-user"))
                for ck in app_cks
            )
        finally:
            check_engine.dispose()

    _assert_0015_state(fresh, check_rows=False)

    # Upgrade populated 0014 DB -> 0015, then run a second upgrade 0015 (idempotency).
    _upgrade(path, "0015_verified_submit_statuses")
    _assert_0015_state(path, check_rows=True)
    _upgrade(path, "0015_verified_submit_statuses")
    _assert_0015_state(path, check_rows=True)

    # Also test direct re-run of 0015 after stamping back to 0014.
    _stamp(path, "0014_qa_memories_and_agent_playbooks")
    _upgrade(path, "0015_verified_submit_statuses")
    _assert_0015_state(path, check_rows=True)

    # Verify the 3 new statuses insert cleanly, bogus-status fails CheckConstraint,
    # and the two new columns persist cleanly with PRAGMA foreign_keys=ON.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        for new_status in ("expired", "submission-unknown", "waiting-for-user"):
            j = Job(
                id=str(uuid.uuid4()),
                source="test",
                external_id=str(uuid.uuid4()),
                content_hash=str(uuid.uuid4()),
                title=f"Role {new_status}",
                company="Example",
                location="Remote",
            )
            session.add(j)
            session.flush()
            a = Application(
                id=str(uuid.uuid4()),
                user_id=user_id,
                profile_id=profile_id,
                job_id=j.id,
                status=new_status,
                submission_receipt_json={"status": new_status},
                confirmation_screenshot_key=f"shots/{new_status}.png",
            )
            session.add(a)
            session.commit()
            session.delete(a)
            session.delete(j)
            session.commit()

        bad_job = Job(
            id=str(uuid.uuid4()),
            source="test",
            external_id=str(uuid.uuid4()),
            content_hash=str(uuid.uuid4()),
            title="Bad status role",
            company="Example",
            location="Remote",
        )
        session.add(bad_job)
        session.flush()
        session.add(
            Application(
                id=str(uuid.uuid4()),
                user_id=user_id,
                profile_id=profile_id,
                job_id=bad_job.id,
                status="bogus-status",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
    engine.dispose()

    # Clean downgrade -> 0014 -> upgrade -> 0015 roundtrip on populated DB.
    _downgrade(path, "0014_qa_memories_and_agent_playbooks")
    c = sqlite3.connect(path)
    try:
        assert (
            c.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "0014_qa_memories_and_agent_playbooks"
        )
        cols = {r[1] for r in c.execute("PRAGMA table_info('applications')")}
        assert "submission_receipt_json" not in cols
        assert "confirmation_screenshot_key" not in cols
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        for tbl in child_tables:
            tbl_sql = c.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone()[0]
            assert "REFERENCES applications" in tbl_sql or 'REFERENCES "applications"' in tbl_sql
            assert c.execute(f'SELECT id FROM "{tbl}"').fetchone()[0] == child_ids[tbl]
    finally:
        c.close()

    _upgrade(path, "0015_verified_submit_statuses")
    _assert_0015_state(path, check_rows=True)


def test_0016_batches_contacts_and_rejections_adds_tables_without_moving_child_fks(
    tmp_path, monkeypatch
):
    """0016 only creates tables: applications' 7 child FKs must not move."""
    child_tables = (
        "application_events",
        "emails",
        "interviews",
        "interview_prep",
        "follow_ups",
        "offers",
        "voice_sessions",
    )
    new_tables = (
        "application_batches",
        "application_batch_items",
        "networking_contacts",
        "rejection_learning_events",
    )

    path = tmp_path / "pre-0016.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0015_verified_submit_statuses")
    raw = sqlite3.connect(path)
    try:
        # 0001 create_all builds the tables from models.py; drop them so this
        # is a genuine pre-0016 upgrade.
        for table in reversed(new_tables):
            raw.execute(f'DROP TABLE IF EXISTS "{table}"')
        raw.commit()
    finally:
        raw.close()

    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        rows = _seed_fk_rows(session)
        expected = {
            "users": rows["user"].id,
            "profiles": rows["profile"].id,
            "jobs": rows["job"].id,
            "applications": rows["application"].id,
        }
        session.commit()
    engine.dispose()

    def _assert_0016_state(*, check_rows: bool) -> None:
        conn = sqlite3.connect(path)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0016_batches_contacts_and_rejections"
            )
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert set(new_tables) <= tables

            def _cols(table: str) -> set[str]:
                return {r[1] for r in conn.execute(f"PRAGMA table_info('{table}')")}

            assert {
                "id", "user_id", "profile_id", "mode", "status", "consent_confirmed",
                "max_items", "total", "completed", "ready_to_submit", "applied",
                "waiting_for_user", "expired", "submission_unknown", "failed",
                "created_at", "updated_at",
            } <= _cols("application_batches")
            assert {
                "id", "batch_id", "user_id", "job_id", "application_id", "status",
                "detail", "created_at", "updated_at",
            } <= _cols("application_batch_items")
            assert {
                "id", "user_id", "application_id", "name", "role", "company",
                "linkedin_url", "email", "tags", "notes", "outreach_status",
                "created_at", "updated_at",
            } <= _cols("networking_contacts")
            assert {
                "id", "user_id", "profile_id", "application_id", "job_id",
                "reason_category", "evidence", "suggested_rule", "status",
                "created_at", "updated_at",
            } <= _cols("rejection_learning_events")

            index_names = {
                (table, r[1])
                for table in new_tables
                for r in conn.execute(f"PRAGMA index_list('{table}')")
            }
            assert {
                ("application_batches", "ix_application_batches_user_status"),
                ("application_batch_items", "ix_application_batch_items_batch_id"),
                ("networking_contacts", "ix_networking_contacts_user_id"),
                ("rejection_learning_events", "ix_rejection_learning_events_user_id"),
            } <= index_names
            assert [
                r[2] for r in conn.execute("PRAGMA index_info('ix_application_batches_user_status')")
            ] == ["user_id", "status"]

            ddl_rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()
            assert not [
                (name, sql)
                for name, sql in ddl_rows
                if re.search(
                    r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_]\w*",
                    sql,
                )
            ]
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

            # applications' own outgoing FKs are untouched.
            assert {
                r[2] for r in conn.execute("PRAGMA foreign_key_list('applications')")
            } == {"users", "profiles", "jobs", "resumes", "cover_letters"}
            # Every child table still points at applications, not a stale name.
            for table in child_tables:
                assert "applications" in {
                    r[2] for r in conn.execute(f"PRAGMA foreign_key_list('{table}')")
                }

            if check_rows:
                for table, row_id in expected.items():
                    assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
        finally:
            conn.close()

        check_engine = _fk_engine(path)
        try:
            insp = inspect(check_engine)

            def _fk(table: str, column: str) -> dict:
                found = [
                    fk for fk in insp.get_foreign_keys(table)
                    if fk.get("constrained_columns") == [column]
                ]
                assert len(found) == 1
                ondelete = found[0].get("options", {}).get("ondelete", "").upper()
                return {"table": found[0]["referred_table"], "ondelete": ondelete}

            assert _fk("application_batches", "user_id") == {
                "table": "users", "ondelete": "CASCADE"
            }
            assert _fk("application_batches", "profile_id") == {
                "table": "profiles", "ondelete": "SET NULL"
            }
            assert _fk("application_batch_items", "batch_id") == {
                "table": "application_batches", "ondelete": "CASCADE"
            }
            assert _fk("application_batch_items", "user_id") == {
                "table": "users", "ondelete": "CASCADE"
            }
            assert _fk("application_batch_items", "job_id")["table"] == "jobs"
            assert _fk("application_batch_items", "application_id")["ondelete"] == "SET NULL"
            assert _fk("networking_contacts", "user_id")["ondelete"] == "CASCADE"
            assert _fk("networking_contacts", "application_id")["ondelete"] == "SET NULL"
            for column, referred, ondelete in (
                ("user_id", "users", "CASCADE"),
                ("profile_id", "profiles", "SET NULL"),
                ("application_id", "applications", "SET NULL"),
                ("job_id", "jobs", "SET NULL"),
            ):
                assert _fk("rejection_learning_events", column) == {
                    "table": referred, "ondelete": ondelete
                }
        finally:
            check_engine.dispose()

    _upgrade(path, "0016_batches_contacts_and_rejections")
    _assert_0016_state(check_rows=True)

    # Idempotency: re-run 0016, then re-run 0016 after re-stamping 0015.
    _upgrade(path, "0016_batches_contacts_and_rejections")
    _stamp(path, "0015_verified_submit_statuses")
    _upgrade(path, "0016_batches_contacts_and_rejections")
    _assert_0016_state(check_rows=True)

    # Downgrade drops only the new tables and keeps the child FKs intact.
    _downgrade(path, "0015_verified_submit_statuses")
    conn = sqlite3.connect(path)
    try:
        assert (
            conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "0015_verified_submit_statuses"
        )
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (set(new_tables) & tables)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        for table in child_tables:
            assert "applications" in {
                r[2] for r in conn.execute(f"PRAGMA foreign_key_list('{table}')")
            }
            assert conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 1
    finally:
        conn.close()

    _upgrade(path, "0016_batches_contacts_and_rejections")
    _assert_0016_state(check_rows=True)

    # Constraint enforcement and ON DELETE behavior on the real schema.
    # Use raw SQL for application_batches since idempotency_key is added in 0022.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        batch_id = str(uuid.uuid4())
        session.execute(
            text(
                "INSERT INTO application_batches "
                "(id, user_id, profile_id, mode, status, consent_confirmed, max_items, "
                "total, completed, ready_to_submit, applied, waiting_for_user, expired, "
                "submission_unknown, failed, created_at, updated_at) "
                "VALUES (:id, :user_id, :profile_id, 'hybrid', 'queued', 1, 5, "
                "0, 0, 0, 0, 0, 0, 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"id": batch_id, "user_id": expected["users"], "profile_id": expected["profiles"]},
        )
        item = ApplicationBatchItem(
            batch_id=batch_id,
            user_id=expected["users"],
            job_id=expected["jobs"],
            application_id=expected["applications"],
        )
        contact = NetworkingContact(
            user_id=expected["users"],
            name="Ada Recruiter",
            application_id=expected["applications"],
            tags=["alumni"],
            outreach_status="sent",
        )
        event = RejectionLearningEvent(
            user_id=expected["users"],
            profile_id=expected["profiles"],
            application_id=expected["applications"],
            job_id=expected["jobs"],
            reason_category="location",
            evidence="Role requires relocation",
            suggested_rule={"remote_only": True},
        )
        session.add_all([item, contact, event])
        session.commit()

        for sql, params in (
            ("UPDATE application_batches SET status = 'running-forever' WHERE id = :id", {"id": batch_id}),
            ("UPDATE application_batches SET mode = 'yolo' WHERE id = :id", {"id": batch_id}),
        ):
            with pytest.raises(IntegrityError):
                session.execute(text(sql), params)
                session.commit()
            session.rollback()

        for setter in (
            lambda: setattr(contact, "outreach_status", "ghosted"),
            lambda: setattr(event, "reason_category", "vibes"),
            lambda: setattr(event, "status", "maybe"),
        ):
            setter()
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # Deleting the profile clears the SET NULL links on batch and event.
        session.delete(session.get(Profile, expected["profiles"]))
        session.commit()
        session.expire_all()
        assert session.execute(
            text("SELECT profile_id FROM application_batches WHERE id = :id"),
            {"id": batch_id},
        ).scalar() is None
        assert session.get(RejectionLearningEvent, event.id).profile_id is None

        # Deleting the user cascades batch (and its items), contacts, and events.
        item_id, contact_id, event_id = item.id, contact.id, event.id
        session.delete(session.get(User, expected["users"]))
        session.commit()
        session.expire_all()
        assert session.execute(
            text("SELECT id FROM application_batches WHERE id = :id"),
            {"id": batch_id},
        ).first() is None
        assert session.get(ApplicationBatchItem, item_id) is None
        assert session.get(NetworkingContact, contact_id) is None
        assert session.get(RejectionLearningEvent, event_id) is None
    engine.dispose()


def test_0017_secondary_email_accounts_upgrade_downgrade_and_constraints(
    tmp_path, monkeypatch
):
    """0017 adds email_accounts + emails.provider/account_id without stale FKs."""
    stale_re = re.compile(
        r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
    )

    def _assert_0017_state(db_path: Path, *, expected_email_id: str | None = None) -> None:
        conn = sqlite3.connect(db_path)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0017_secondary_email_accounts"
            )
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert "email_accounts" in tables
            assert "emails" in tables

            account_cols = {
                r[1] for r in conn.execute("PRAGMA table_info('email_accounts')")
            }
            assert {
                "id",
                "user_id",
                "provider",
                "email_address",
                "imap_host",
                "imap_port",
                "use_ssl",
                "mailbox",
                "status",
                "enabled",
                "last_sync_at",
                "last_error",
                "watermark",
                "vault_secret_key",
                "created_at",
                "updated_at",
            } <= account_cols

            email_cols = {r[1] for r in conn.execute("PRAGMA table_info('emails')")}
            assert {"provider", "account_id"} <= email_cols

            account_indexes = {
                r[1] for r in conn.execute("PRAGMA index_list('email_accounts')")
            }
            assert "ix_email_accounts_user_id" in account_indexes
            email_indexes = {r[1] for r in conn.execute("PRAGMA index_list('emails')")}
            assert {"ix_emails_user_id", "ix_emails_account_id"} <= email_indexes

            ddl_rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
            ).fetchall()
            assert not [
                (name, sql) for name, sql in ddl_rows if stale_re.search(sql)
            ]
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

            if expected_email_id is not None:
                row = conn.execute(
                    "SELECT provider, account_id FROM emails WHERE id = ?",
                    (expected_email_id,),
                ).fetchone()
                assert row == ("gmail", None)

            email_fk_rows = [
                r for r in conn.execute("PRAGMA foreign_key_list('emails')")
                if r[3] == "account_id"
            ]
            assert len(email_fk_rows) == 1
            assert email_fk_rows[0][2] == "email_accounts"
            assert email_fk_rows[0][4] == "id"
            assert email_fk_rows[0][6].upper() == "SET NULL"
        finally:
            conn.close()

        check_engine = _fk_engine(db_path)
        try:
            insp = inspect(check_engine)
            account_fks = [
                fk
                for fk in insp.get_foreign_keys("email_accounts")
                if fk.get("constrained_columns") == ["user_id"]
            ]
            assert len(account_fks) == 1
            assert account_fks[0]["referred_table"] == "users"
            assert account_fks[0].get("options", {}).get("ondelete", "").upper() == "CASCADE"

            email_account_fks = [
                fk
                for fk in insp.get_foreign_keys("emails")
                if fk.get("constrained_columns") == ["account_id"]
            ]
            assert len(email_account_fks) == 1
            assert email_account_fks[0]["referred_table"] == "email_accounts"
            uq_names = {
                uq["name"] for uq in insp.get_unique_constraints("emails") if uq.get("name")
            }
            assert "uq_user_gmail" in uq_names
            account_uq_names = {
                uq["name"]
                for uq in insp.get_unique_constraints("email_accounts")
                if uq.get("name")
            }
            assert "uq_email_accounts_user_provider_email" in account_uq_names
        finally:
            check_engine.dispose()

    # 1) Fresh migrate to 0017.
    fresh = tmp_path / "fresh-0017.db"
    _own_db_url(monkeypatch, fresh)
    _upgrade(fresh, "0017_secondary_email_accounts")
    _assert_0017_state(fresh)

    # 2) Authentic pre-0017 database at 0016 with existing emails row.
    path = tmp_path / "pre-0017.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0017_secondary_email_accounts")
    _downgrade(path, "0016_batches_contacts_and_rejections")

    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        user_id = str(uuid.uuid4())
        email_id = str(uuid.uuid4())
        session.add(User(id=user_id, email=f"{user_id}@example.test"))
        session.flush()
        session.execute(
            text(
                "INSERT INTO emails "
                "(id, user_id, gmail_id, kind, received_at, confirmed, dismissed, created_at, updated_at) "
                "VALUES (:id, :user_id, :gmail_id, 'other', CURRENT_TIMESTAMP, 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"id": email_id, "user_id": user_id, "gmail_id": f"gmail-{email_id}"},
        )
        session.commit()
    engine.dispose()

    # Upgrade 0016 -> 0017 backfills provider='gmail' and account_id=NULL.
    _upgrade(path, "0017_secondary_email_accounts")
    _assert_0017_state(path, expected_email_id=email_id)

    # Idempotency: re-run 0017, then re-run 0017 after re-stamping 0016.
    _upgrade(path, "0017_secondary_email_accounts")
    _stamp(path, "0016_batches_contacts_and_rejections")
    _upgrade(path, "0017_secondary_email_accounts")
    _assert_0017_state(path, expected_email_id=email_id)

    # Downgrade to 0016 drops email_accounts and emails.provider/account_id cleanly.
    _downgrade(path, "0016_batches_contacts_and_rejections")
    conn = sqlite3.connect(path)
    try:
        assert (
            conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            == "0016_batches_contacts_and_rejections"
        )
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "email_accounts" not in tables
        pre_cols = {r[1] for r in conn.execute("PRAGMA table_info('emails')")}
        assert "provider" not in pre_cols
        assert "account_id" not in pre_cols
        ddl_rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
        ).fetchall()
        assert not [(name, sql) for name, sql in ddl_rows if stale_re.search(sql)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT id FROM emails WHERE id = ?", (email_id,)).fetchone() == (
            email_id,
        )
    finally:
        conn.close()

    # Re-upgrade back to 0017.
    _upgrade(path, "0017_secondary_email_accounts")
    _assert_0017_state(path, expected_email_id=email_id)

    # 3) CHECK constraints, UNIQUE constraint, SET NULL on account delete, CASCADE on user delete.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        acct = EmailAccount(
            user_id=user_id,
            provider="imap",
            email_address="secondary@example.test",
            imap_host="imap.example.test",
            imap_port=993,
            vault_secret_key=f"email_account:{user_id}:imap",
        )
        session.add(acct)
        session.flush()

        linked_email = Email(
            user_id=user_id,
            gmail_id=f"imap:{acct.id}:1",
            provider="imap",
            account_id=acct.id,
        )
        session.add(linked_email)
        session.commit()

        # Invalid CHECK constraint values must fail.
        for setter in (
            lambda: setattr(acct, "provider", "yahoo"),
            lambda: setattr(acct, "status", "unknown"),
            lambda: setattr(acct, "imap_port", 0),
            lambda: setattr(acct, "imap_port", 65536),
            lambda: setattr(linked_email, "provider", "yahoo"),
        ):
            setter()
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # Duplicate (user_id, provider, email_address) fails.
        session.add(
            EmailAccount(
                user_id=user_id,
                provider="imap",
                email_address="secondary@example.test",
                vault_secret_key="dup-key",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        # Deleting EmailAccount sets Email.account_id -> NULL while keeping Email row.
        acct_id = acct.id
        linked_email_id = linked_email.id
        session.delete(session.get(EmailAccount, acct_id))
        session.commit()
        session.expire_all()
        kept_email = session.get(Email, linked_email_id)
        assert kept_email is not None
        assert kept_email.account_id is None

        # Deleting User cascades to EmailAccount and Email.
        acct2 = EmailAccount(
            user_id=user_id,
            provider="outlook",
            email_address="outlook@example.test",
            vault_secret_key=f"email_account:{user_id}:outlook",
        )
        session.add(acct2)
        session.commit()
        acct2_id = acct2.id
        session.delete(session.get(User, user_id))
        session.commit()
        session.expire_all()
        assert session.get(EmailAccount, acct2_id) is None
        assert session.get(Email, linked_email_id) is None
        assert session.get(Email, email_id) is None
    engine.dispose()


_STALE_DDL_RE = re.compile(
    r"\b[A-Za-z_]\w*_(?:migration_old|old|new)\b|_alembic_tmp_[A-Za-z_][\w$]*"
)


def _assert_sqlite_clean(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        ddl_rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"
        ).fetchall()
        assert not [(n, s) for n, s in ddl_rows if _STALE_DDL_RE.search(s)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_0018_to_0021_upgrades_and_fk_integrity(tmp_path, monkeypatch):
    """Verify 0018, 0019, 0020, and 0021 upgrade cleanly with zero stale/broken FKs."""
    path = tmp_path / "seq-0018-0021.db"
    _own_db_url(monkeypatch, path)

    _upgrade(path, "0018_agent_threads")
    _assert_sqlite_clean(path)
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"agent_threads", "agent_messages"} <= tables
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0018_agent_threads"
    finally:
        conn.close()

    _upgrade(path, "0019_input_requests_and_rules")
    _assert_sqlite_clean(path)
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"agent_input_requests", "automation_rules", "follow_up_templates"} <= tables
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0019_input_requests_and_rules"
    finally:
        conn.close()

    _upgrade(path, "0020_application_soft_delete_notes_tags")
    _assert_sqlite_clean(path)
    conn = sqlite3.connect(path)
    try:
        app_cols = {r[1] for r in conn.execute("PRAGMA table_info('applications')")}
        assert {"deleted_at", "notes_json", "tags_json"} <= app_cols
        app_indexes = {r[1] for r in conn.execute("PRAGMA index_list('applications')")}
        assert "ix_applications_user_deleted" in app_indexes
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0020_application_soft_delete_notes_tags"
    finally:
        conn.close()

    _upgrade(path, "0021_email_kind_assessment")
    _assert_sqlite_clean(path)
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        user = User(id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")
        session.add(user)
        session.flush()
        session.add(
            Email(
                id=str(uuid.uuid4()),
                user_id=user.id,
                gmail_id=f"assess-{uuid.uuid4()}",
                kind="assessment",
            )
        )
        session.commit()
    engine.dispose()


def test_0022_wave2_parity_persistence_roundtrip_and_constraints(tmp_path, monkeypatch):
    """0022 adds channel_cards, channel_cursors, follow_up_schedule, batch idempotency_key,
    and applications.frozen_fields_json idempotently with clean downgrade->upgrade round-trip."""
    new_tables = ("channel_cards", "channel_cursors", "follow_up_schedule")
    app_child_tables = (
        "application_events",
        "emails",
        "interviews",
        "interview_prep",
        "follow_ups",
        "offers",
        "voice_sessions",
    )

    def _assert_0022_state(db_path: Path, expected: dict[str, str] | None = None) -> None:
        _assert_sqlite_clean(db_path)
        conn = sqlite3.connect(db_path)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0022_wave2_parity_persistence"
            )
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert set(new_tables) <= tables

            assert {
                "id", "user_id", "channel", "nonce_hash", "short_code", "application_id",
                "action", "payload_json", "expires_at", "consumed_at", "created_at",
            } <= {r[1] for r in conn.execute("PRAGMA table_info('channel_cards')")}
            assert {
                "id", "user_id", "channel", "cursor_value", "updated_at",
            } <= {r[1] for r in conn.execute("PRAGMA table_info('channel_cursors')")}
            assert {
                "id", "user_id", "application_id", "step", "due_at",
                "status", "snoozed_until", "completed_at", "created_at",
            } <= {r[1] for r in conn.execute("PRAGMA table_info('follow_up_schedule')")}
            assert "frozen_fields_json" in {
                r[1] for r in conn.execute("PRAGMA table_info('applications')")
            }
            assert "idempotency_key" in {
                r[1] for r in conn.execute("PRAGMA table_info('application_batches')")
            }

            card_idx = {r[1]: r[2] for r in conn.execute("PRAGMA index_list('channel_cards')")}
            assert "ix_channel_cards_user_id" in card_idx
            assert card_idx.get("ix_channel_cards_nonce_hash") == 1  # unique
            assert "ix_channel_cards_short_code" in card_idx

            batch_idx = {r[1]: r[2] for r in conn.execute("PRAGMA index_list('application_batches')")}
            assert batch_idx.get("uq_application_batches_user_idempotency") == 1

            fu_idx = {r[1] for r in conn.execute("PRAGMA index_list('follow_up_schedule')")}
            assert {
                "ix_follow_up_schedule_user_id",
                "ix_follow_up_schedule_application_id",
                "ix_follow_up_schedule_user_status_due",
            } <= fu_idx

            for table in app_child_tables:
                assert "applications" in {
                    r[2] for r in conn.execute(f"PRAGMA foreign_key_list('{table}')")
                }
            if expected:
                for table, row_id in expected.items():
                    assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
        finally:
            conn.close()

    # 1) Fresh 0001 -> 0022
    fresh = tmp_path / "fresh-0022.db"
    _own_db_url(monkeypatch, fresh)
    _upgrade(fresh, "0022_wave2_parity_persistence")
    _assert_0022_state(fresh)

    # 2) Pre-0022 database seeded with rows via raw SQL (0021 lacks frozen_fields_json),
    # then 0021 -> 0022 -> idempotent -> 0021 -> 0022
    path = tmp_path / "pre-0022.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0022_wave2_parity_persistence")
    _downgrade(path, "0021_email_kind_assessment")
    _assert_sqlite_clean(path)

    user_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    app_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    email_id = str(uuid.uuid4())
    interview_id = str(uuid.uuid4())
    prep_id = str(uuid.uuid4())
    followup_id = str(uuid.uuid4())
    offer_id = str(uuid.uuid4())
    voice_id = str(uuid.uuid4())
    expected = {
        "users": user_id,
        "applications": app_id,
        "application_events": event_id,
        "emails": email_id,
        "interviews": interview_id,
        "interview_prep": prep_id,
        "follow_ups": followup_id,
        "offers": offer_id,
        "voice_sessions": voice_id,
    }
    raw = sqlite3.connect(path)
    try:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO users (id, email, role, created_at, updated_at) "
            "VALUES (?, ?, 'user', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (user_id, f"{user_id}@example.test"),
        )
        raw.execute(
            "INSERT INTO jobs (id, source, external_id, content_hash, title, company, location, "
            "remote, salary_disclosed, description, url, scam_signals, scam_score, scam_override, "
            "is_active, created_at, updated_at) "
            "VALUES (?, 'test', ?, ?, 'Engineer', 'Example', 'Remote', 1, 0, '', '', '[]', 0, 0, 1, "
            "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (job_id, job_id, job_id),
        )
        raw.execute(
            "INSERT INTO applications (id, user_id, job_id, status, mode, notes_json, tags_json, "
            "created_at, updated_at) "
            "VALUES (?, ?, ?, 'draft', 'review', '[]', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (app_id, user_id, job_id),
        )
        raw.execute(
            "INSERT INTO application_events (id, application_id, user_id, event_type, to_status, "
            "actor, details, created_at) "
            "VALUES (?, ?, ?, 'created', 'draft', 'system', '{}', CURRENT_TIMESTAMP)",
            (event_id, app_id, user_id),
        )
        raw.execute(
            "INSERT INTO emails (id, user_id, gmail_id, provider, application_id, kind, "
            "received_at, confirmed, dismissed, created_at, updated_at) "
            "VALUES (?, ?, ?, 'gmail', ?, 'other', CURRENT_TIMESTAMP, 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (email_id, user_id, f"mail-{app_id}", app_id),
        )
        raw.execute(
            "INSERT INTO interviews (id, user_id, application_id, created_at, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (interview_id, user_id, app_id),
        )
        raw.execute(
            "INSERT INTO interview_prep (id, user_id, application_id, questions, questions_to_ask, "
            "checklist, created_at, updated_at) "
            "VALUES (?, ?, ?, '[]', '[]', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (prep_id, user_id, app_id),
        )
        raw.execute(
            "INSERT INTO follow_ups (id, user_id, application_id, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'draft', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (followup_id, user_id, app_id),
        )
        raw.execute(
            "INSERT INTO offers (id, user_id, application_id, remote, created_at, updated_at) "
            "VALUES (?, ?, ?, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (offer_id, user_id, app_id),
        )
        raw.execute(
            "INSERT INTO voice_sessions (id, user_id, application_id, transcript, created_at) "
            "VALUES (?, ?, ?, '{}', CURRENT_TIMESTAMP)",
            (voice_id, user_id, app_id),
        )
        raw.commit()
    finally:
        raw.close()

    _upgrade(path, "0022_wave2_parity_persistence")
    _assert_0022_state(path, expected=expected)

    # Idempotency: re-run 0022, then re-stamp 0021 and re-run 0022.
    _upgrade(path, "0022_wave2_parity_persistence")
    _stamp(path, "0021_email_kind_assessment")
    _upgrade(path, "0022_wave2_parity_persistence")
    _assert_0022_state(path, expected=expected)

    # Downgrade -> 0021 removes 0022 schema while keeping rows and all child FKs intact.
    _downgrade(path, "0021_email_kind_assessment")
    _assert_sqlite_clean(path)
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (set(new_tables) & tables)
        assert "frozen_fields_json" not in {
            r[1] for r in conn.execute("PRAGMA table_info('applications')")
        }
        assert "idempotency_key" not in {
            r[1] for r in conn.execute("PRAGMA table_info('application_batches')")
        }
        for table, row_id in expected.items():
            assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
    finally:
        conn.close()

    # Re-upgrade back to 0022.
    _upgrade(path, "0022_wave2_parity_persistence")
    _assert_0022_state(path, expected=expected)

    # 3) Constraints & ON DELETE behavior on migrated DB.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        user_id = expected["users"]
        app_id = expected["applications"]
        now = datetime.now(UTC)

        card = ChannelCard(
            user_id=user_id,
            channel="telegram",
            nonce_hash="a" * 64,
            short_code="AB23",
            application_id=app_id,
            action="approve_submit",
            payload_json='{"k":"v"}',
            expires_at=now,
        )
        cursor = ChannelCursor(user_id=user_id, channel="telegram", cursor_value="42")
        fu = FollowUpSchedule(user_id=user_id, application_id=app_id, step=1, due_at=now)
        b1 = ApplicationBatch(user_id=user_id, max_items=3, idempotency_key=None)
        b2 = ApplicationBatch(user_id=user_id, max_items=3, idempotency_key=None)
        b3 = ApplicationBatch(user_id=user_id, max_items=3, idempotency_key="idem-1")
        session.add_all([card, cursor, fu, b1, b2, b3])
        session.commit()

        # Duplicate nonce_hash, duplicate (user_id, channel) cursor, duplicate batch idempotency_key fail.
        for bad_row in (
            ChannelCard(
                user_id=user_id, channel="telegram", nonce_hash="a" * 64,
                action="approve_submit", expires_at=now,
            ),
            ChannelCursor(user_id=user_id, channel="telegram", cursor_value="99"),
            ApplicationBatch(user_id=user_id, max_items=2, idempotency_key="idem-1"),
            FollowUpSchedule(user_id=user_id, application_id=app_id, step=4, due_at=now),
            FollowUpSchedule(user_id=user_id, application_id=app_id, step=1, due_at=now, status="bad"),
        ):
            session.add(bad_row)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # frozen_fields_json is writable.
        app_row = session.get(Application, app_id)
        app_row.frozen_fields_json = '{"resume_id":"r1"}'
        session.commit()
        assert session.get(Application, app_id).frozen_fields_json == '{"resume_id":"r1"}'

        # Use a dedicated application without NO ACTION children (emails/voice_sessions)
        # to verify channel_cards SET NULL and follow_up_schedule CASCADE.
        job2 = Job(
            id=str(uuid.uuid4()), source="test", external_id=str(uuid.uuid4()),
            content_hash=str(uuid.uuid4()), title="Role 2", company="Co2", location="Remote",
        )
        app2 = Application(id=str(uuid.uuid4()), user_id=user_id, job_id=job2.id, status="draft")
        session.add_all([job2, app2])
        session.flush()
        card2 = ChannelCard(
            user_id=user_id, channel="telegram", nonce_hash="b" * 64,
            application_id=app2.id, action="approve_submit", expires_at=now,
        )
        fu2 = FollowUpSchedule(user_id=user_id, application_id=app2.id, step=2, due_at=now)
        session.add_all([card2, fu2])
        session.commit()

        card2_id, fu2_id = card2.id, fu2.id
        session.delete(app2)
        session.commit()
        session.expire_all()
        assert session.get(ChannelCard, card2_id).application_id is None
        assert session.get(FollowUpSchedule, fu2_id) is None

        # Deleting user cascades channel_cards and channel_cursors.
        card_id, cursor_id, fu_id = card.id, cursor.id, fu.id
        session.delete(session.get(User, user_id))
        session.commit()
        session.expire_all()
        assert session.get(ChannelCard, card_id) is None
        assert session.get(ChannelCard, card2_id) is None
        assert session.get(ChannelCursor, cursor_id) is None
        assert session.get(FollowUpSchedule, fu_id) is None
    engine.dispose()


def test_0023_tailoring_history_and_crm_activity_roundtrip(tmp_path, monkeypatch):
    """0023 adds tailoring_runs, tailoring_artifacts, contact_activity, and contact_proposals
    idempotently with clean downgrade->upgrade round-trip, CHECK/UNIQUE and ON DELETE rules."""
    new_tables = (
        "tailoring_runs",
        "tailoring_artifacts",
        "contact_activity",
        "contact_proposals",
    )

    def _assert_0023_state(db_path: Path, expected: dict[str, str] | None = None) -> None:
        _assert_sqlite_clean(db_path)
        conn = sqlite3.connect(db_path)
        try:
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == "0023_tailoring_history_and_crm_activity"
            )
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert set(new_tables) <= tables

            assert {
                "id", "user_id", "job_id", "profile_id", "kind", "status",
                "source_fingerprint", "judge_score", "ats_before", "ats_after",
                "error_message", "started_at", "finished_at", "created_at",
            } <= {r[1] for r in conn.execute("PRAGMA table_info('tailoring_runs')")}
            assert {
                "id", "run_id", "user_id", "job_id", "version", "kind",
                "content_json", "sha256", "artifact_key", "created_at",
            } <= {r[1] for r in conn.execute("PRAGMA table_info('tailoring_artifacts')")}
            assert {
                "id", "user_id", "contact_id", "kind", "summary", "details_json", "created_at",
            } <= {r[1] for r in conn.execute("PRAGMA table_info('contact_activity')")}
            assert {
                "id", "user_id", "email_id", "application_id", "name", "email",
                "company", "role", "status", "created_at", "resolved_at",
            } <= {r[1] for r in conn.execute("PRAGMA table_info('contact_proposals')")}

            assert {
                "ix_tailoring_runs_user_id",
                "ix_tailoring_runs_job_id",
            } <= {r[1] for r in conn.execute("PRAGMA index_list('tailoring_runs')")}
            assert {
                "ix_tailoring_artifacts_run_id",
                "ix_tailoring_artifacts_user_id",
                "ix_tailoring_artifacts_job_id",
            } <= {r[1] for r in conn.execute("PRAGMA index_list('tailoring_artifacts')")}
            assert {
                "ix_contact_activity_user_id",
                "ix_contact_activity_contact_id",
            } <= {r[1] for r in conn.execute("PRAGMA index_list('contact_activity')")}
            assert "ix_contact_proposals_user_id" in {
                r[1] for r in conn.execute("PRAGMA index_list('contact_proposals')")
            }

            if expected:
                for table, row_id in expected.items():
                    assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
        finally:
            conn.close()

    # 1) Fresh 0001 -> 0023 (this revision's target; later revisions are tested separately)
    fresh = tmp_path / "fresh-0023.db"
    _own_db_url(monkeypatch, fresh)
    _upgrade(fresh, "0023_tailoring_history_and_crm_activity")
    _assert_0023_state(fresh)

    # 2) Pre-0023 database seeded with parent rows: 0022 -> 0023 -> idempotent -> 0022 -> 0023
    path = tmp_path / "pre-0023.db"
    _own_db_url(monkeypatch, path)
    _upgrade(path, "0022_wave2_parity_persistence")
    _assert_sqlite_clean(path)

    user_id = str(uuid.uuid4())
    profile_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    app_id = str(uuid.uuid4())
    email_id = str(uuid.uuid4())
    contact_id = str(uuid.uuid4())
    expected = {
        "users": user_id,
        "profiles": profile_id,
        "jobs": job_id,
        "applications": app_id,
        "emails": email_id,
        "networking_contacts": contact_id,
    }
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        session.add(User(id=user_id, email=f"{user_id}@example.test"))
        session.flush()
        session.add_all([
            Profile(id=profile_id, user_id=user_id, name="Primary"),
            Job(
                id=job_id, source="test", external_id=job_id, content_hash=job_id,
                title="Engineer", company="Example", location="Remote",
            ),
        ])
        session.flush()
        session.add(Application(id=app_id, user_id=user_id, profile_id=profile_id, job_id=job_id, status="draft"))
        session.flush()
        session.add_all([
            Email(id=email_id, user_id=user_id, gmail_id=f"mail-{app_id}", application_id=app_id),
            NetworkingContact(id=contact_id, user_id=user_id, application_id=app_id, name="Alice"),
        ])
        session.commit()
    engine.dispose()

    _upgrade(path, "0023_tailoring_history_and_crm_activity")
    _assert_0023_state(path, expected=expected)

    # Idempotency: re-run 0023, then re-stamp 0022 and re-run 0023.
    _upgrade(path, "0023_tailoring_history_and_crm_activity")
    _stamp(path, "0022_wave2_parity_persistence")
    _upgrade(path, "0023_tailoring_history_and_crm_activity")
    _assert_0023_state(path, expected=expected)

    # Downgrade -> 0022 removes 0023 tables while preserving parent rows & FKs.
    _downgrade(path, "0022_wave2_parity_persistence")
    _assert_sqlite_clean(path)
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not (set(new_tables) & tables)
        for table, row_id in expected.items():
            assert conn.execute(f'SELECT id FROM "{table}"').fetchone()[0] == row_id
    finally:
        conn.close()

    # Re-upgrade back to 0023.
    _upgrade(path, "0023_tailoring_history_and_crm_activity")
    _assert_0023_state(path, expected=expected)

    # 3) CHECK, UNIQUE, CASCADE, and SET NULL constraints on migrated DB.
    engine = _fk_engine(path)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        run = TailoringRun(
            user_id=user_id,
            job_id=job_id,
            profile_id=profile_id,
            kind="resume",
            status="queued",
            source_fingerprint="f" * 64,
            judge_score=0.91,
            ats_before=0.55,
            ats_after=0.88,
        )
        session.add(run)
        session.flush()
        art = TailoringArtifact(
            run_id=run.id,
            user_id=user_id,
            job_id=job_id,
            version=1,
            kind="resume",
            content_json='{"summary":"v1"}',
            sha256="a" * 64,
        )
        act = ContactActivity(
            user_id=user_id,
            contact_id=contact_id,
            kind="email_sent",
            summary="Sent intro email",
        )
        prop = ContactProposal(
            user_id=user_id,
            email_id=email_id,
            application_id=app_id,
            name="Bob Recruiter",
            email="bob@example.test",
            company="Example",
            role="Recruiter",
        )
        session.add_all([art, act, prop])
        session.commit()

        # Invalid CHECK values and duplicate (run_id, version, kind) must fail.
        for bad_row in (
            TailoringRun(user_id=user_id, job_id=job_id, kind="bio", status="queued"),
            TailoringRun(user_id=user_id, job_id=job_id, kind="resume", status="unknown"),
            TailoringArtifact(
                run_id=run.id, user_id=user_id, job_id=job_id,
                version=1, kind="resume", sha256="b" * 64,
            ),
            TailoringArtifact(
                run_id=run.id, user_id=user_id, job_id=job_id,
                version=2, kind="bio", sha256="c" * 64,
            ),
            ContactProposal(user_id=user_id, name="Bad Status", status="archived"),
        ):
            session.add(bad_row)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        run_id, art_id, act_id, prop_id = run.id, art.id, act.id, prop.id

        # Deleting profile sets TailoringRun.profile_id -> NULL.
        session.delete(session.get(Profile, profile_id))
        session.commit()
        session.expire_all()
        assert session.get(TailoringRun, run_id).profile_id is None

        # Deleting email sets ContactProposal.email_id -> NULL.
        session.delete(session.get(Email, email_id))
        session.commit()
        session.expire_all()
        assert session.get(ContactProposal, prop_id).email_id is None

        # Deleting application sets ContactProposal.application_id -> NULL.
        session.delete(session.get(Application, app_id))
        session.commit()
        session.expire_all()
        assert session.get(ContactProposal, prop_id).application_id is None

        # Deleting tailoring run cascades to tailoring_artifacts.
        session.delete(session.get(TailoringRun, run_id))
        session.commit()
        session.expire_all()
        assert session.get(TailoringArtifact, art_id) is None

        # Deleting networking contact cascades to contact_activity.
        session.delete(session.get(NetworkingContact, contact_id))
        session.commit()
        session.expire_all()
        assert session.get(ContactActivity, act_id) is None

        # Deleting job cascades to tailoring_runs & tailoring_artifacts.
        run2 = TailoringRun(user_id=user_id, job_id=job_id, kind="cover_letter", status="ready")
        session.add(run2)
        session.flush()
        art2 = TailoringArtifact(
            run_id=run2.id, user_id=user_id, job_id=job_id,
            version=1, kind="cover_letter", sha256="d" * 64,
        )
        session.add(art2)
        session.commit()
        run2_id, art2_id = run2.id, art2.id

        session.delete(session.get(Job, job_id))
        session.commit()
        session.expire_all()
        assert session.get(TailoringRun, run2_id) is None
        assert session.get(TailoringArtifact, art2_id) is None

        # Deleting user cascades to contact_proposals.
        session.delete(session.get(User, user_id))
        session.commit()
        session.expire_all()
        assert session.get(ContactProposal, prop_id) is None
    engine.dispose()

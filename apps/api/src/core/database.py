"""SQLAlchemy engine/session. SQLite local-first, PostgreSQL in cloud.
Foreign keys enforced on SQLite; all timestamps stored UTC."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

# Effective database URL (W4-8): explicit process-environment
# CIOS_DATABASE_URL first — a test or operator override must never
# lose to a stale .env value — then the .env/settings value (Settings
# loads .env; pydantic-settings itself also prefers the process env
# over .env), then the existing default. Behaviour when nothing is
# set is unchanged: sqlite:///./cios.db.
DATABASE_URL = os.environ.get("CIOS_DATABASE_URL") or settings.database_url or "sqlite:///./cios.db"


def restrict_owner_only(path: str | os.PathLike[str]) -> None:
    """Restrict a DB-related file or directory to the current OS user."""
    path = Path(path)
    if os.name == "posix":
        os.chmod(path, 0o700 if path.is_dir() else 0o600)
        return
    if os.name != "nt":
        raise OSError(f"Owner-only permissions are unsupported on {os.name}")

    identity = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True, text=True, check=True,
    ).stdout
    sid = re.search(r"S-1-[\d-]+", identity)
    if sid is None:
        raise RuntimeError("Could not determine current Windows user SID")
    owner = f"*{sid.group()}"
    subprocess.run(["icacls", str(path), "/reset"], capture_output=True, check=True)
    if path.is_dir():
        # A directory grant must be inheritable, or files created in it later
        # get no owner ACE; /T also re-applies it to children that already exist.
        grant = f"{owner}:(OI)(CI)(F)"
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
            capture_output=True, check=True,
        )
        subprocess.run(
            ["icacls", str(path), "/grant:r", grant, "/T"],
            capture_output=True, check=True,
        )
        return
    subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{owner}:(F)"],
        capture_output=True, check=True,
    )


_owner_restricted: set[str] = set()
_sidecar_checks = 0
_SIDECAR_CHECK_LIMIT = 5
_dir_restricted = False


def _is_repo_owned_dir(directory: Path) -> bool:
    """True when *directory* is inside a repository checkout.

    Running ``icacls``/``chmod`` on the checkout — or on ``apps/api``,
    where the default ``sqlite:///./cios.db`` lives — would strip the
    ACLs of tracked source files, so the DB's parent directory is only
    restricted when it is data-owned (outside the repository).
    """
    for candidate in (directory, *directory.parents):
        if (candidate / ".git").is_dir():
            return True
        if (candidate / "alembic.ini").is_file() and (candidate / "src").is_dir():
            return True
    return False


def _restrict_db_file_once() -> None:
    """Restrict the SQLite file and its WAL sidecars to the current user.

    ``-wal``/``-shm`` appear lazily on the first WAL write, so the
    connect listener retries them for at most ``_SIDECAR_CHECK_LIMIT``
    connects; each path is restricted once per process.
    """
    global _sidecar_checks, _dir_restricted
    database_path = make_url(DATABASE_URL).database
    if not database_path or database_path == ":memory:" or database_path.startswith("file:"):
        return
    db_path = Path(database_path).expanduser().resolve()
    targets = [db_path]
    if _sidecar_checks < _SIDECAR_CHECK_LIMIT:
        _sidecar_checks += 1
        targets += [Path(f"{db_path}-wal"), Path(f"{db_path}-shm")]
        if all(target.exists() for target in targets[1:]):
            _sidecar_checks = _SIDECAR_CHECK_LIMIT
    for target in targets:
        key = os.path.normcase(str(target))
        if key in _owner_restricted or not target.exists():
            continue
        restrict_owner_only(target)
        _owner_restricted.add(key)
    if not _dir_restricted and not _is_repo_owned_dir(db_path.parent):
        restrict_owner_only(db_path.parent)
        _dir_restricted = True


connect_args = {"check_same_thread": False, "timeout": 30.0} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, future=True)

if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
        _restrict_db_file_once()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    """Declarative base (SQLAlchemy 2.0 style).

    A real class, not ``declarative_base()``: mypy cannot use the
    factory's return value as a base class (``[valid-type]`` / ``[misc]``
    on every model), and the 2.0 style is behaviour-identical.
    """


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from ..models import models  # noqa: F401  (registers all tables)

    # Alembic is the sole schema authority (docs/data/migrations.md).
    _run_migrations()


def _run_migrations() -> None:
    """Apply Alembic migrations on startup.

    ``create_all`` only creates missing tables — it never adds a column
    to an existing table. Without this, an upgraded app crashes on the
    first query touching a new column (QA round 5 e2e failure:
    ``no such column: emails.dismissed`` on a pre-existing ``.e2e.db``).
    The same would hit any existing local database on upgrade, so the
    migration runs here, not only in test setup. A migration failure is
    raised: a half-migrated database must fail loudly at startup, not
    with a cryptic query error later.
    """
    import logging

    from alembic.config import Config

    from alembic import command

    ini = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))
    cfg = Config(ini)
    # Absolute script_location: alembic resolves a relative one against the
    # process cwd, which is not the API directory when the frozen sidecar runs.
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(ini), "alembic"))
    cfg.set_main_option("sqlalchemy.url", DATABASE_URL)
    try:
        command.upgrade(cfg, "head")
    except Exception:
        logging.getLogger(__name__).exception("Database migration failed")
        raise

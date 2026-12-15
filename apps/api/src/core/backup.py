"""Backups for the local SQLite database (spec §23: backups).

Scope, stated plainly:
- COVERED: the SQLite database file, via SQLite's online backup API
  (safe while the server is running — no file copy of a live DB, which
  can capture a torn page). Backups are written with 0600 permissions
  into ``CIOS_BACKUP_DIR`` (default ``<api-dir>/backups``).
- NOT covered: secrets. API keys / OAuth tokens live in the vault
  (OS keychain or env), never in the DB file, so a backup contains no
  secrets — and a restore does NOT restore secrets. After a restore,
  re-provision secrets through the vault; the app keeps working for
  local data, LLM/Gmail features stay disconnected until then.
- NOT covered: PostgreSQL. In cloud mode (non-sqlite
  ``CIOS_DATABASE_URL``) these functions raise and the backup endpoint
  answers 501 — use the database's own backup tooling there.
- Restore is deliberately NOT a live API endpoint: swapping the DB
  file under a running engine corrupts in-flight state. Restore is a
  stop-server / copy-file / restart procedure (see
  docs/security/data-export-delete-backup.md) implemented here as a
  plain function and verified by tests on throwaway databases.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .database import restrict_owner_only

BACKUP_PREFIX = "cios-backup-"


def default_backup_dir() -> Path:
    configured = os.environ.get("CIOS_BACKUP_DIR")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "backups"


def resolve_db_path(database_url: str) -> Path | None:
    """SQLite file path for a ``sqlite:///...`` URL, else None."""
    if not database_url.startswith("sqlite:///"):
        return None
    raw = database_url[len("sqlite:///"):]
    if raw == ":memory:":
        return None
    return Path(raw).expanduser().resolve()


@dataclass
class BackupInfo:
    filename: str
    size_bytes: int
    sha256: str
    created_at: str
    tables: int

    def as_dict(self) -> dict:
        return {"filename": self.filename, "sizeBytes": self.size_bytes,
                "sha256": self.sha256, "createdAt": self.created_at,
                "tables": self.tables}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_backup(path: Path) -> dict:
    """Open a backup read-only and run ``PRAGMA integrity_check``.
    Returns ``{"ok": bool, "tables": int, "detail": str}``."""
    uri = f"file:{path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            tables = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "tables": 0, "detail": f"unreadable: {exc}"}
    if row and row[0] == "ok":
        return {"ok": True, "tables": int(tables), "detail": "integrity_check ok"}
    return {"ok": False, "tables": int(tables), "detail": f"integrity_check: {row[0] if row else 'no result'}"}


def create_backup(db_path: Path, backup_dir: Path | None = None) -> BackupInfo:
    """Online backup of a SQLite file. Raises FileNotFoundError when the
    DB file does not exist and RuntimeError when verification fails."""
    db_path = Path(db_path)
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")
    directory = Path(backup_dir) if backup_dir else default_backup_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    filename = f"{BACKUP_PREFIX}{stamp}.db"
    target = directory / filename
    tmp = directory / f".{filename}.tmp"
    source = sqlite3.connect(db_path, timeout=5.0)
    try:
        source.execute("PRAGMA busy_timeout=5000")
        dest = sqlite3.connect(tmp, timeout=5.0)
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()
    restrict_owner_only(tmp)
    os.replace(tmp, target)
    check = verify_backup(target)
    if not check["ok"]:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"Backup verification failed: {check['detail']}")
    return BackupInfo(filename=filename, size_bytes=target.stat().st_size,
                      sha256=_sha256(target), created_at=datetime.now(UTC).isoformat(),
                      tables=check["tables"])


def list_backups(backup_dir: Path | None = None) -> list[BackupInfo]:
    """Newest first. Files that fail verification are listed with
    tables=0 and a sha256 of the file as-is — callers must verify
    before restoring."""
    directory = Path(backup_dir) if backup_dir else default_backup_dir()
    if not directory.is_dir():
        return []
    infos: list[BackupInfo] = []
    for path in sorted(directory.glob(f"{BACKUP_PREFIX}*.db"), reverse=True):
        check = verify_backup(path)
        infos.append(BackupInfo(
            filename=path.name, size_bytes=path.stat().st_size, sha256=_sha256(path),
            created_at=datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat(),
            tables=check["tables"] if check["ok"] else 0))
    return infos


def restore_backup(backup_path: Path, db_path: Path) -> dict:
    """Restore a verified backup over a database file. ONLY call this
    with the server stopped (or on a throwaway copy): the live engine
    holds the file open. Returns ``{"restored": True, ...}`` and raises
    on any problem (bad backup, missing file). The previous DB file is
    kept next to the target as ``<name>.pre-restore``."""
    backup_path = Path(backup_path)
    db_path = Path(db_path)
    if not backup_path.is_file():
        raise FileNotFoundError(f"Backup not found: {backup_path}")
    check = verify_backup(backup_path)
    if not check["ok"]:
        raise RuntimeError(f"Refusing to restore a backup that fails verification: {check['detail']}")
    if db_path.is_file():
        preserved = db_path.with_suffix(db_path.suffix + ".pre-restore")
        shutil.copy2(db_path, preserved)
    else:
        preserved = None
    Path(f"{db_path}-wal").unlink(missing_ok=True)
    Path(f"{db_path}-shm").unlink(missing_ok=True)
    shutil.copy2(backup_path, db_path)
    restrict_owner_only(db_path)
    after = verify_backup(db_path)
    if not after["ok"]:
        raise RuntimeError(f"Restored file fails verification: {after['detail']}")
    Path(f"{db_path}-wal").unlink(missing_ok=True)
    Path(f"{db_path}-shm").unlink(missing_ok=True)
    return {"restored": True, "tables": after["tables"],
            "preservedPreviousAs": str(preserved) if preserved else None}

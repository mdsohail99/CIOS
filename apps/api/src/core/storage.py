"""Cloud-portable artifact storage seam (Phase 0.5).

Provides a narrow :class:`ArtifactStorage` Protocol with a local-disk default
(:class:`LocalDiskStorage`, owner-only ACLs, atomic writes, path-traversal
rejection, prefix deletion, and orphan GC) and an S3 swap seam
(:class:`S3ArtifactStorage`) so moving CIOS to cloud object storage requires
zero router or service rewrites.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Protocol, runtime_checkable

from .database import restrict_owner_only

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def get_artifact_dir() -> Path:
    """Resolve the local artifact storage directory (outside any repo checkout).

    Honours ``CIOS_ARTIFACT_DIR`` for isolated tests or custom installs;
    otherwise uses the OS user's local app-data directory.
    """
    override = os.environ.get("CIOS_ARTIFACT_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "CIOS" / "artifacts"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "CIOS" / "artifacts"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return base / "cios" / "artifacts"


def _validate_key(key: str) -> str:
    """Validate and normalise a relative POSIX artifact key."""
    if not isinstance(key, str) or not key or "\x00" in key:
        raise ValueError("Artifact key must be a non-empty string")
    if key.startswith(("/", "\\")) or "\\" in key or ":" in key:
        raise ValueError(f"Unsafe artifact key: {key!r}")
    parts = key.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Unsafe artifact key: {key!r}")
    return "/".join(parts)


def _validate_prefix(prefix: str) -> str:
    """Validate a key prefix (empty string matches all keys)."""
    if not isinstance(prefix, str) or "\x00" in prefix:
        raise ValueError("Artifact prefix must be a string")
    if not prefix:
        return ""
    if prefix.startswith(("/", "\\")) or "\\" in prefix or ":" in prefix:
        raise ValueError(f"Unsafe artifact prefix: {prefix!r}")
    trailing = prefix.endswith("/")
    stripped = prefix.rstrip("/")
    if not stripped:
        raise ValueError(f"Unsafe artifact prefix: {prefix!r}")
    parts = stripped.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Unsafe artifact prefix: {prefix!r}")
    return "/".join(parts) + ("/" if trailing else "")


def _safe_segment(value: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", str(value or "").strip()).strip(".")
    if not cleaned:
        raise ValueError("Artifact key segment cannot be empty")
    return cleaned


def _safe_filename(filename: str) -> str:
    base = Path(filename or "artifact.bin").name
    cleaned = _SAFE_SEGMENT_RE.sub("_", base).strip(".")
    return cleaned or "artifact.bin"


def user_artifact_prefix(user_id: str) -> str:
    return f"users/{_safe_segment(user_id)}/"


def document_artifact_key(user_id: str, doc_kind: str, doc_id: str, filename: str) -> str:
    return (
        f"users/{_safe_segment(user_id)}/documents/"
        f"{_safe_segment(doc_kind)}/{_safe_segment(doc_id)}/{_safe_filename(filename)}"
    )


def browser_upload_key(user_id: str, run_id: str, filename: str) -> str:
    return (
        f"users/{_safe_segment(user_id)}/browser/"
        f"{_safe_segment(run_id)}/{_safe_filename(filename)}"
    )


@runtime_checkable
class ArtifactStorage(Protocol):
    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str: ...
    def get(self, key: str) -> bytes | None: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> bool: ...
    def delete_prefix(self, prefix: str) -> int: ...
    def list_keys(self, prefix: str = "") -> list[str]: ...
    def gc_orphans(self, known_keys: set[str], *, prefix: str = "") -> int: ...
    def local_path(self, key: str) -> Path: ...


class LocalDiskStorage:
    """Owner-ACL-protected local filesystem implementation of :class:`ArtifactStorage`."""

    def __init__(self, root: str | Path | None = None) -> None:
        self._explicit_root = Path(root).expanduser().resolve() if root is not None else None

    @property
    def root(self) -> Path:
        return self._explicit_root if self._explicit_root is not None else get_artifact_dir()

    def local_path(self, key: str) -> Path:
        norm = _validate_key(key)
        base = self.root
        target = (base / norm).resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise ValueError(f"Artifact key escapes storage root: {key!r}") from exc
        return target

    def _ensure_dir_owner_only(self, directory: Path) -> None:
        base = self.root
        to_restrict: list[Path] = []
        current = directory
        while True:
            if not current.exists():
                to_restrict.append(current)
            if current == base or current.parent == current:
                break
            current = current.parent
        directory.mkdir(parents=True, exist_ok=True)
        for created in reversed(to_restrict):
            restrict_owner_only(created)

    def _prune_empty_parents(self, directory: Path) -> None:
        base = self.root
        current = directory
        while current != base and base in current.parents:
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent

    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        _ = content_type  # preserved for cloud object-store adapters
        norm = _validate_key(key)
        target = self.local_path(norm)
        self._ensure_dir_owner_only(target.parent)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            restrict_owner_only(tmp_path)
            os.replace(tmp_path, target)
        except BaseException:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return norm

    def get(self, key: str) -> bytes | None:
        target = self.local_path(key)
        if not target.is_file():
            return None
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        return self.local_path(key).is_file()

    def delete(self, key: str) -> bool:
        target = self.local_path(key)
        if not target.is_file():
            return False
        try:
            target.unlink()
        except FileNotFoundError:
            return False
        self._prune_empty_parents(target.parent)
        return True

    def list_keys(self, prefix: str = "") -> list[str]:
        norm_prefix = _validate_prefix(prefix)
        base = self.root
        if not base.is_dir():
            return []
        keys: list[str] = []
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if path.name.startswith(".") and path.name.endswith(".tmp"):
                continue
            rel = path.relative_to(base).as_posix()
            if not norm_prefix or rel.startswith(norm_prefix):
                keys.append(rel)
        keys.sort()
        return keys

    def delete_prefix(self, prefix: str) -> int:
        deleted = 0
        for key in self.list_keys(prefix):
            if self.delete(key):
                deleted += 1
        return deleted

    def gc_orphans(self, known_keys: set[str], *, prefix: str = "") -> int:
        normalised_known = {_validate_key(k) for k in known_keys}
        deleted = 0
        for key in self.list_keys(prefix):
            if key not in normalised_known and self.delete(key):
                deleted += 1
        return deleted


class S3ArtifactStorage:
    """Cloud-swap seam for S3-compatible object storage (not enabled in local mode)."""

    def __init__(self, bucket: str = "", prefix: str = "") -> None:
        self.bucket = bucket
        self.prefix = prefix

    def _unconfigured(self) -> None:
        raise NotImplementedError("S3ArtifactStorage is not configured in local mode")

    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        self._unconfigured()
        return key

    def get(self, key: str) -> bytes | None:
        self._unconfigured()
        return None

    def exists(self, key: str) -> bool:
        self._unconfigured()
        return False

    def delete(self, key: str) -> bool:
        self._unconfigured()
        return False

    def delete_prefix(self, prefix: str) -> int:
        self._unconfigured()
        return 0

    def list_keys(self, prefix: str = "") -> list[str]:
        self._unconfigured()
        return []

    def gc_orphans(self, known_keys: set[str], *, prefix: str = "") -> int:
        self._unconfigured()
        return 0

    def local_path(self, key: str) -> Path:
        self._unconfigured()
        return Path(key)


_STORAGE: ArtifactStorage | None = None


def get_artifact_storage() -> ArtifactStorage:
    """Process-wide :class:`ArtifactStorage` singleton."""
    global _STORAGE
    if _STORAGE is None:
        backend = os.environ.get("CIOS_ARTIFACT_BACKEND", "local").strip().lower()
        if backend == "s3":
            _STORAGE = S3ArtifactStorage(bucket=os.environ.get("CIOS_ARTIFACT_BUCKET", ""))
        else:
            _STORAGE = LocalDiskStorage()
    return _STORAGE


def reset_artifact_storage() -> None:
    """Test-only reset of the cached storage instance."""
    global _STORAGE
    _STORAGE = None

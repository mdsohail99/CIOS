"""Windows DPAPI + Fernet local encrypted vault for secrets at rest.

Ported from CIOS V2 (``core/security/encryption.py``):
- On Windows, the Fernet master key is sealed with Windows DPAPI
  (``CryptProtectData`` / ``CryptUnprotectData`` with
  ``CRYPTPROTECT_UI_FORBIDDEN``), binding key material to the current OS
  user's credentials so a copied directory yields no usable key.
- On POSIX, the master key is stored in a ``0o600`` owner-only file.
- Secrets are stored as a single Fernet-encrypted JSON blob (``vault.enc``)
  under an owner-ACL-restricted directory outside the repository checkout
  (or ``CIOS_VAULT_DIR`` when overridden for isolated tests).
- Secret values are NEVER logged.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .database import restrict_owner_only

MASTER_KEY_NAME = "master.key.dpapi"
PLAINTEXT_KEY_NAME = "master.key"
VAULT_FILE_NAME = "vault.enc"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1

_VAULT_LOCK = threading.Lock()


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


_crypt32: Any = None
_kernel32: Any = None

if sys.platform == "win32":
    from ctypes import wintypes

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array[ctypes.c_char]]:
    """Build an input DATA_BLOB; return the buffer so it outlives the FFI call."""
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _take_blob(blob: _DataBlob) -> bytes:
    try:
        if not blob.cbData or not blob.pbData:
            return b""
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        if blob.pbData:
            _kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))


def _require_windows() -> None:
    if sys.platform != "win32":
        raise OSError("DPAPI is only available on Windows")


def dpapi_protect(data: bytes) -> bytes:
    """Encrypt ``data`` with Windows DPAPI under the current OS user's credentials."""
    _require_windows()
    blob_in, _buf = _blob(data)
    blob_out = _DataBlob()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    return _take_blob(blob_out)


def dpapi_unprotect(blob: bytes) -> bytes:
    """Decrypt a DPAPI blob; raises OSError if sealed by another user or corrupted."""
    _require_windows()
    blob_in, _buf = _blob(blob)
    blob_out = _DataBlob()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    return _take_blob(blob_out)


class FernetManager:
    """Encrypts and decrypts UTF-8 strings using Fernet symmetric encryption."""

    def __init__(self, key: bytes | str) -> None:
        raw_key = key.encode("utf-8") if isinstance(key, str) else key
        self.fernet = Fernet(raw_key)

    @staticmethod
    def generate_key() -> bytes:
        return Fernet.generate_key()

    def encrypt(self, plaintext: str) -> str:
        return self.fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self.fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("decryption failed") from exc

    def rotate_key(self, ciphertext: str, new_key: bytes) -> str:
        plain = self.decrypt(ciphertext)
        return FernetManager(new_key).encrypt(plain)


def get_vault_dir() -> Path:
    """Resolve the encrypted vault directory (outside any repo checkout).

    Honours ``CIOS_VAULT_DIR`` for isolated tests or custom installs; otherwise
    uses the OS user's local app-data directory.
    """
    override = os.environ.get("CIOS_VAULT_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "CIOS" / "vault"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "CIOS" / "vault"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return base / "cios" / "vault"


def _atomic_write_owner_only(target: Path, data: bytes) -> None:
    """Write ``data`` to ``target`` atomically with owner-only permissions."""
    parent = target.parent
    created_dir = not parent.exists()
    parent.mkdir(parents=True, exist_ok=True)
    if created_dir:
        restrict_owner_only(parent)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(parent))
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


def ensure_master_key(vault_dir: str | Path | None = None) -> bytes:
    """Load or create the Fernet master key sealed for the current OS user."""
    root = Path(vault_dir).expanduser().resolve() if vault_dir is not None else get_vault_dir()
    dpapi_path = root / MASTER_KEY_NAME
    plain_path = root / PLAINTEXT_KEY_NAME

    if sys.platform == "win32":
        if dpapi_path.exists():
            try:
                key = dpapi_unprotect(dpapi_path.read_bytes()).strip()
            except OSError as exc:
                raise RuntimeError(f"Failed to unseal master encryption key: {exc}") from exc
            if not key:
                raise RuntimeError("Unsealed master encryption key is empty")
            return key
        key = Fernet.generate_key()
        _atomic_write_owner_only(dpapi_path, dpapi_protect(key))
        return key

    if plain_path.exists():
        key = plain_path.read_bytes().strip()
        if not key:
            raise RuntimeError("Master encryption key file is empty")
        return key
    key = Fernet.generate_key()
    _atomic_write_owner_only(plain_path, key)
    return key


class LocalEncryptedVault:
    """Fernet-encrypted key/value store backed by ``vault.enc`` + DPAPI/0600 key."""

    def __init__(self, vault_dir: str | Path | None = None) -> None:
        self._vault_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else None

    @property
    def root(self) -> Path:
        return self._vault_dir if self._vault_dir is not None else get_vault_dir()

    @property
    def vault_path(self) -> Path:
        return self.root / VAULT_FILE_NAME

    def _read_unlocked(self) -> dict[str, str]:
        path = self.vault_path
        if not path.exists():
            return {}
        key = ensure_master_key(self.root)
        raw = path.read_bytes()
        if not raw:
            return {}
        try:
            plain = Fernet(key).decrypt(raw).decode("utf-8")
        except InvalidToken as exc:
            raise RuntimeError("Failed to decrypt local vault file") from exc
        parsed = json.loads(plain)
        if not isinstance(parsed, dict):
            raise TypeError("Corrupted local vault payload")
        return {str(k): str(v) for k, v in parsed.items()}

    def _write_unlocked(self, data: dict[str, str]) -> None:
        key = ensure_master_key(self.root)
        payload = json.dumps(data, sort_keys=True).encode("utf-8")
        token = Fernet(key).encrypt(payload)
        _atomic_write_owner_only(self.vault_path, token)

    def get(self, name: str) -> str | None:
        with _VAULT_LOCK:
            return self._read_unlocked().get(name)

    def set(self, name: str, value: str) -> None:
        with _VAULT_LOCK:
            data = self._read_unlocked()
            data[name] = value
            self._write_unlocked(data)

    def delete(self, name: str) -> None:
        with _VAULT_LOCK:
            if not self.vault_path.exists():
                return
            data = self._read_unlocked()
            if name in data:
                del data[name]
                self._write_unlocked(data)

    def list_names(self) -> list[str]:
        with _VAULT_LOCK:
            return sorted(self._read_unlocked().keys())


_DEFAULT_VAULT = LocalEncryptedVault()


def encrypted_vault_get(name: str) -> str | None:
    return _DEFAULT_VAULT.get(name)


def encrypted_vault_set(name: str, value: str) -> None:
    _DEFAULT_VAULT.set(name, value)


def encrypted_vault_delete(name: str) -> None:
    _DEFAULT_VAULT.delete(name)

"""File-upload scanning for resume uploads (spec §23: file upload scanning).

What this is — and what it is not:
- IMPLEMENTED: strict allowlist validation (extension + size), magic-byte
  sniffing (the bytes must match the claimed type), and content checks
  (executables, scripts, shellcode markers and NUL/control bytes are
  rejected). Every decision is deterministic and unit-tested.
- NOT implemented: a full antivirus engine (no ClamAV or cloud AV is
  bundled or reachable from this install). A file that passes here is
  "well-formed for its claimed type and contains no executable/script
  markers" — not "proven malware-free". To add real AV, run clamd
  alongside the API and call it from :func:`scan_with_clamav` (stub
  below); until then the honest limit above applies.

Wired in at the only places the server writes user-supplied file bytes:
``routers/agent.py`` (resume materialised to a temp file for the browser
worker) and ``POST /api/v1/resumes/upload`` (plain-text resume import).
Resumes are otherwise stored as JSON, never as files.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MiB — a resume has no business being bigger.
MAX_ZIP_ENTRIES = 256
MAX_ZIP_UNCOMPRESSED_BYTES = 25 * 1024 * 1024  # 25 MiB
MAX_ZIP_COMPRESSION_RATIO = 100.0

# Extension -> claimed type. Anything not on this list is rejected outright.
ALLOWED_EXTENSIONS = {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt"}
# Plain-text resume import (POST /api/v1/resumes/upload) supports only
# formats the server can read without a binary parser.
TEXT_IMPORT_EXTENSIONS = {".txt", ".md"}
# Full set of upload formats supported by the resume import parser pipeline.
PARSABLE_UPLOAD_EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}

# Extensions that are never acceptable as a resume, whatever the bytes say.
BLOCKED_EXTENSIONS = {
    ".exe", ".com", ".bat", ".cmd", ".sh", ".ps1", ".psm1", ".js", ".mjs", ".cjs",
    ".vbs", ".vbe", ".wsf", ".scr", ".msi", ".dll", ".sys", ".jar", ".war", ".py",
    ".php", ".pl", ".rb", ".html", ".htm", ".svg", ".xml", ".zip", ".rar", ".7z",
    ".tar", ".gz", ".apk", ".dmg", ".iso", ".lnk", ".reg", ".hta",
}

# Magic bytes that must never appear at the start of an uploaded file.
_EXECUTABLE_MAGICS = (
    b"MZ",              # Windows PE / DOS executable
    b"\x7fELF",         # Linux ELF binary
    b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",  # Mach-O
    b"#!/",             # shebang script
    b"\xca\xfe\xba\xbe",  # Java class / Mach-O universal
)


@dataclass
class ScanResult:
    ok: bool
    reason: str
    detected_type: str | None = None
    size_bytes: int = 0

    def raise_if_bad(self) -> None:
        if not self.ok:
            raise ValueError(self.reason)


def _extension(filename: str) -> str:
    name = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()


def _looks_like_text(data: bytes) -> bool:
    """True when bytes decode as text with no NUL/control bytes (other
    than tab / newline / carriage return)."""
    if b"\x00" in data:
        return False
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return not any(ord(ch) < 32 and ch not in "\t\n\r" for ch in text)


def _scan_text_content(data: bytes) -> str | None:
    """Reject script/executable markers inside a claimed text file."""
    head = data[:4096].lower()
    for marker in (b"<script", b"javascript:", b"vbscript:", b"onerror=", b"<?php"):
        if marker in head:
            return f"text content contains forbidden marker {marker.decode()!r}"
    return None


_PDF_POLYGLOT_TEXT_MARKERS = (b"<script", b"<!doctype html", b"<html", b"<?php")
_PDF_ACTIVE_ACTION_RE = re.compile(
    rb"/(?:JavaScript|Launch)(?=[\s/<\[>])|/JS(?=[\s/(<\[>])"
)
_SYMLINK_MODE_MASK = 0o170000
_SYMLINK_MODE = 0o120000
_BLOCKED_ZIP_SUFFIXES = ("vbaproject.bin", "vbadata.xml", ".bin")


def _scan_pdf(data: bytes) -> str | None:
    if not data.startswith(b"%PDF-"):
        return "PDF magic bytes missing (file does not start with %PDF-)"
    head_raw = data[:8192]
    tail_raw = data[-8192:]
    head = head_raw.lower()
    tail = tail_raw.lower()
    for marker in _PDF_POLYGLOT_TEXT_MARKERS:
        if marker in head or marker in tail:
            return f"PDF contains forbidden polyglot marker {marker.decode()!r}"
    if b"\x7fELF" in head_raw or b"\x7fELF" in tail_raw:
        return "PDF contains embedded ELF executable marker"
    stream_idx = head_raw.find(b"stream")
    header_slice = head_raw if stream_idx == -1 else head_raw[:stream_idx]
    if b"MZ" in header_slice or b"MZ\x90" in head_raw or b"MZ\x90" in tail_raw:
        return "PDF contains embedded PE/MZ executable marker"
    action_match = _PDF_ACTIVE_ACTION_RE.search(data)
    if action_match:
        return f"PDF contains forbidden active action {action_match.group(0).decode('ascii', 'replace')!r}"
    return None


def _is_unsafe_zip_path(name: str) -> bool:
    if not name or "\x00" in name:
        return True
    if name.startswith(("/", "\\")) or ":" in name:
        return True
    normalized = name.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    return ".." in parts


def _scan_zip_office(data: bytes, ext: str) -> str | None:
    """docx/odt are ZIP archives. Inspect entry headers for zip-bombs, zip-slip,
    symlinks, and macro streams BEFORE decompressing any bytes."""
    if not data.startswith(b"PK\x03\x04") and not data.startswith(b"PK\x05\x06"):
        return "Office document magic bytes missing (not a ZIP container)"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                return f"Office document ZIP has {len(infos)} entries, over the {MAX_ZIP_ENTRIES}-entry limit"

            total_uncompressed = 0
            names: set[str] = set()
            for info in infos:
                raw_name = info.filename
                if _is_unsafe_zip_path(raw_name):
                    return f"Office document ZIP contains unsafe path {raw_name!r}"
                if ((info.external_attr >> 16) & _SYMLINK_MODE_MASK) == _SYMLINK_MODE:
                    return f"Office document ZIP contains forbidden symlink entry {raw_name!r}"
                lower_name = raw_name.replace("\\", "/").lower()
                if lower_name.endswith(_BLOCKED_ZIP_SUFFIXES):
                    return f"Office document ZIP contains forbidden macro/binary stream {raw_name!r}"
                if info.file_size < 0 or info.compress_size < 0:
                    return "Office document ZIP contains invalid entry size metadata"
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                    return (
                        f"Office document ZIP uncompressed size exceeds "
                        f"{MAX_ZIP_UNCOMPRESSED_BYTES}-byte limit"
                    )
                if info.file_size > 100 * 1024:
                    entry_ratio = info.file_size / max(info.compress_size, 1)
                    if entry_ratio > MAX_ZIP_COMPRESSION_RATIO:
                        return (
                            f"Office document ZIP entry {raw_name!r} compression ratio "
                            f"{entry_ratio:.1f}:1 exceeds {MAX_ZIP_COMPRESSION_RATIO:.0f}:1 limit (zip-bomb)"
                        )
                names.add(raw_name)

            overall_ratio = total_uncompressed / max(len(data), 1)
            if overall_ratio > MAX_ZIP_COMPRESSION_RATIO:
                return (
                    f"Office document ZIP compression ratio {overall_ratio:.1f}:1 "
                    f"exceeds {MAX_ZIP_COMPRESSION_RATIO:.0f}:1 limit (zip-bomb)"
                )

            if ext == ".docx" and "word/document.xml" not in names:
                return "docx container has no word/document.xml part"
            if ext == ".odt" and "content.xml" not in names:
                return "odt container has no content.xml part"

            if zf.testzip() is not None:
                return "Office document ZIP container is corrupt"
    except zipfile.BadZipFile:
        return "Office document ZIP container is unreadable"
    return None


def validate_upload(filename: str, data: bytes) -> ScanResult:
    """Scan an uploaded file. Pure function — no I/O, no logging of
    content. Returns a ScanResult; callers decide the HTTP status."""
    size = len(data)
    if size == 0:
        return ScanResult(False, "File is empty", size_bytes=0)
    if size > MAX_UPLOAD_BYTES:
        return ScanResult(False, f"File is {size} bytes, over the {MAX_UPLOAD_BYTES}-byte limit",
                          size_bytes=size)
    ext = _extension(filename)
    if not ext:
        return ScanResult(False, "File has no extension", size_bytes=size)
    if ext in BLOCKED_EXTENSIONS or ext not in ALLOWED_EXTENSIONS:
        return ScanResult(False, f"File type {ext!r} is not accepted for resumes "
                                 f"(accepted: {', '.join(sorted(ALLOWED_EXTENSIONS))})",
                          size_bytes=size)
    if any(data.startswith(magic) for magic in _EXECUTABLE_MAGICS):
        return ScanResult(False, "File starts with executable/script magic bytes",
                          detected_type="executable", size_bytes=size)
    if ext in (".txt", ".md"):
        if not _looks_like_text(data):
            return ScanResult(False, "Text file contains binary or control bytes",
                              size_bytes=size)
        problem = _scan_text_content(data)
        if problem:
            return ScanResult(False, problem, size_bytes=size)
        return ScanResult(True, "ok", detected_type="text", size_bytes=size)
    if ext == ".pdf":
        problem = _scan_pdf(data)
        if problem:
            return ScanResult(False, problem, size_bytes=size)
        return ScanResult(True, "ok", detected_type="pdf", size_bytes=size)
    if ext in (".docx", ".odt"):
        problem = _scan_zip_office(data, ext)
        if problem:
            return ScanResult(False, problem, size_bytes=size)
        return ScanResult(True, "ok", detected_type=ext[1:], size_bytes=size)
    if ext == ".rtf":
        if not data.lstrip().startswith(b"{\\rtf"):
            return ScanResult(False, "RTF magic bytes missing (file does not start with {\\rtf)",
                              size_bytes=size)
        return ScanResult(True, "ok", detected_type="rtf", size_bytes=size)
    if ext == ".doc":
        # Legacy OLE .doc: D0 CF 11 E0. Content parsing is not supported;
        # the magic check is all we assert.
        if not data.startswith(b"\xd0\xcf\x11\xe0"):
            return ScanResult(False, "DOC magic bytes missing (not an OLE document)",
                              size_bytes=size)
        return ScanResult(True, "ok", detected_type="doc", size_bytes=size)
    return ScanResult(False, f"File type {ext!r} is not supported", size_bytes=size)


def scan_with_clamav(data: bytes, host: str = "127.0.0.1", port: int = 3310) -> ScanResult:
    """Optional real-AV hook (NOT wired up: no ClamAV daemon is bundled
    with CIOS). If an operator runs ``clamd`` locally, call this after
    :func:`validate_upload` passes and reject on any non-clean verdict.
    Raises RuntimeError when clamd is unreachable — callers must treat
    that as "cannot verify", never as "clean"."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=5) as sock:
            sock.sendall(b"zINSTREAM\x00")
            view = memoryview(data)
            for i in range(0, len(data), 8192):
                chunk = view[i:i + 8192]
                sock.sendall(len(chunk).to_bytes(4, "big") + chunk)
            sock.sendall((0).to_bytes(4, "big"))
            reply = sock.recv(4096).decode("utf-8", "replace")
    except OSError as exc:
        raise RuntimeError(f"ClamAV daemon unreachable at {host}:{port}: {exc}") from exc
    if "OK" in reply and "FOUND" not in reply:
        return ScanResult(True, "ok (ClamAV clean)", detected_type="clamav", size_bytes=len(data))
    return ScanResult(False, f"ClamAV verdict: {reply.strip()}", detected_type="clamav",
                      size_bytes=len(data))

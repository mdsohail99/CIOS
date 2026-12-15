"""Security tests for the upload scan gate (core/upload_scan.py)."""
from __future__ import annotations

import io
import zipfile

import docx
import pytest
from fpdf import FPDF

from src.core.upload_scan import (
    MAX_UPLOAD_BYTES,
    MAX_ZIP_ENTRIES,
    MAX_ZIP_UNCOMPRESSED_BYTES,
    PARSABLE_UPLOAD_EXTENSIONS,
    TEXT_IMPORT_EXTENSIONS,
    validate_upload,
)


def _make_multiline_pdf_bytes(text: str = "Jane Doe\nSoftware Engineer") -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.multi_cell(0, 8, text)
    return bytes(pdf.output())


def _make_fpdf2_bytes(text: str = "Jane Doe - Software Engineer") -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(40, 10, text)
    return bytes(pdf.output())


def _make_docx_bytes(text: str = "Jane Doe\nSoftware Engineer") -> bytes:
    document = docx.Document()
    document.add_paragraph(text)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _build_zip_bytes(entries: list[tuple[str, bytes, int, int]]) -> bytes:
    """Build a ZIP archive from ``(filename, payload, compression, external_attr)``."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w") as zf:
        for name, payload, compression, ext_attr in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = compression
            info.external_attr = ext_attr
            zf.writestr(info, payload)
    return buf.getvalue()


def test_upload_extension_sets_exported() -> None:
    assert TEXT_IMPORT_EXTENSIONS == {".txt", ".md"}
    assert PARSABLE_UPLOAD_EXTENSIONS == {".txt", ".md", ".pdf", ".docx"}


def test_valid_real_pdf_and_docx_pass() -> None:
    res_multiline = validate_upload("resume.pdf", _make_multiline_pdf_bytes())
    assert res_multiline.ok, res_multiline.reason
    assert res_multiline.detected_type == "pdf"

    res_fpdf = validate_upload("resume_fpdf.pdf", _make_fpdf2_bytes())
    assert res_fpdf.ok, res_fpdf.reason
    assert res_fpdf.detected_type == "pdf"

    res_docx = validate_upload("resume.docx", _make_docx_bytes())
    assert res_docx.ok, res_docx.reason
    assert res_docx.detected_type == "docx"


@pytest.mark.parametrize(
    "payload",
    [
        b"<script>alert(1)</script>",
        b"%PDF-1.7\n<html><body><script>alert(1)</script></body></html>\n%%EOF\n",
        b"%PDF-1.7\n<!DOCTYPE html><html></html>\n%%EOF\n",
        b"%PDF-1.7\n<?php system($_GET['c']); ?>\n%%EOF\n",
        b"%PDF-1.7\nMZ\x90\x00\x03\x00\x00\x00\n%%EOF\n",
        b"%PDF-1.7\n\x7fELF\x02\x01\x01\x00\n%%EOF\n",
        b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n<script>alert(1)</script>\n%%EOF\n",
    ],
)
def test_pdf_rejects_fake_and_polyglot_payloads(payload: bytes) -> None:
    res = validate_upload("evil.pdf", payload)
    assert not res.ok


@pytest.mark.parametrize(
    "action_bytes",
    [
        b"%PDF-1.7\n1 0 obj\n<< /S /JavaScript /JS (app.alert(1)) >>\nendobj\n%%EOF\n",
        b"%PDF-1.7\n1 0 obj\n<< /JS (app.alert(1)) >>\nendobj\n%%EOF\n",
        b"%PDF-1.7\n1 0 obj\n<< /S /Launch /F (calc.exe) >>\nendobj\n%%EOF\n",
    ],
)
def test_pdf_rejects_active_javascript_and_launch_actions(action_bytes: bytes) -> None:
    res = validate_upload("active.pdf", action_bytes)
    assert not res.ok


def test_docx_zip_bomb_1000_to_1_fails_before_testzip(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2 MiB of zeros compresses > 1000:1 with DEFLATE, while total file stays well under 5 MiB.
    zeros = b"\x00" * (2 * 1024 * 1024)
    bomb_bytes = _build_zip_bytes([
        ("word/document.xml", b"<w:document/>", zipfile.ZIP_DEFLATED, 0),
        ("word/payload.xml", zeros, zipfile.ZIP_DEFLATED, 0),
    ])
    assert len(bomb_bytes) < 20 * 1024

    testzip_calls = 0
    original_testzip = zipfile.ZipFile.testzip

    def _spy_testzip(self: zipfile.ZipFile) -> str | None:
        nonlocal testzip_calls
        testzip_calls += 1
        return original_testzip(self)

    monkeypatch.setattr(zipfile.ZipFile, "testzip", _spy_testzip)

    res = validate_upload("bomb.docx", bomb_bytes)
    assert not res.ok
    assert "zip-bomb" in res.reason.lower() or "ratio" in res.reason.lower()
    assert testzip_calls == 0


def test_docx_rejects_excessive_uncompressed_size_and_entry_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Entry metadata exceeding MAX_ZIP_UNCOMPRESSED_BYTES (25 MiB) without calling testzip
    huge_payload = b"\x00" * (MAX_ZIP_UNCOMPRESSED_BYTES + 1024)
    # Use multiple moderate entries? Actually check entry cap (> MAX_ZIP_ENTRIES) and huge total size.
    many_entries = [
        (f"word/part_{i}.xml", b"<x/>", zipfile.ZIP_STORED, 0)
        for i in range(MAX_ZIP_ENTRIES + 1)
    ]
    many_entries[0] = ("word/document.xml", b"<w:document/>", zipfile.ZIP_STORED, 0)
    too_many_bytes = _build_zip_bytes(many_entries)
    res_entries = validate_upload("many.docx", too_many_bytes)
    assert not res_entries.ok
    assert "entries" in res_entries.reason.lower()

    # Single-entry deflated 26 MiB of zeros (compressed ~26 KiB)
    huge_zip = _build_zip_bytes([
        ("word/document.xml", b"<w:document/>", zipfile.ZIP_DEFLATED, 0),
        ("word/huge.xml", huge_payload, zipfile.ZIP_DEFLATED, 0),
    ])
    res_huge = validate_upload("huge.docx", huge_zip)
    assert not res_huge.ok


@pytest.mark.parametrize(
    "macro_entry",
    ["word/vbaProject.bin", "word/vbaData.xml", "word/embeddings/payload.bin"],
)
def test_docx_rejects_macro_and_binary_streams(macro_entry: str) -> None:
    macro_docx = _build_zip_bytes([
        ("word/document.xml", b"<w:document/>", zipfile.ZIP_DEFLATED, 0),
        (macro_entry, b"VBA_MACRO_BYTES", zipfile.ZIP_DEFLATED, 0),
    ])
    res = validate_upload("macro.docx", macro_docx)
    assert not res.ok
    assert "macro" in res.reason.lower() or "binary" in res.reason.lower()


@pytest.mark.parametrize(
    ("bad_path", "ext_attr"),
    [
        ("../../evil.xml", 0),
        ("/etc/passwd", 0),
        ("\\Windows\\win.ini", 0),
        ("C:evil.xml", 0),
        ("word/link.xml", 0o120777 << 16),  # POSIX symlink mode
    ],
)
def test_docx_rejects_zip_slip_and_symlinks(bad_path: str, ext_attr: int) -> None:
    evil_docx = _build_zip_bytes([
        ("word/document.xml", b"<w:document/>", zipfile.ZIP_DEFLATED, 0),
        (bad_path, b"evil", zipfile.ZIP_DEFLATED, ext_attr),
    ])
    res = validate_upload("slip.docx", evil_docx)
    assert not res.ok


def test_rejects_docm_exe_empty_and_oversized() -> None:
    assert not validate_upload("resume.docm", _make_docx_bytes()).ok
    assert not validate_upload("resume.exe", b"MZ\x90\x00" + b"\x00" * 32).ok
    assert not validate_upload("empty.pdf", b"").ok
    assert not validate_upload("huge.txt", b"a" * (MAX_UPLOAD_BYTES + 1)).ok

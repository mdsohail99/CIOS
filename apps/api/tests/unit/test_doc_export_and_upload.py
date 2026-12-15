"""Tests for Section 2.4 Document Parsing (parser.py) & Exact V2 Export (doc_export.py)."""
from __future__ import annotations

import io
import uuid
from typing import Any

import docx
import pytest
from pdfminer.high_level import extract_pages, extract_text
from pdfminer.layout import LTCurve, LTTextLine
from pypdf import PdfReader

from src.core.profiles import get_or_create_active_profile
from src.core.storage import get_artifact_storage, reset_artifact_storage, user_artifact_prefix
from src.models.models import CoverLetter, Resume
from src.plugins.resume.services.doc_export import (
    COVER_FONTS,
    FONT,
    FONT_PDF_UNICODE,
    MARGIN_LR,
    MARGIN_TB,
    PAGE_H,
    PAGE_W,
    RESUME_FONTS,
    export_document_bytes,
    get_or_create_document_export,
)
from src.plugins.resume.services.parser import parse_resume_bytes


def _sample_resume_content() -> dict[str, Any]:
    return {
        "name": "Zoë Müller",
        "headline": "Senior Backend Engineer — Distributed Systems",
        "email": "zoe.muller@example.com",
        "phone": "+61-400-555-019",
        "location": "Sydney, AU",
        "linkedin": "linkedin.com/in/zoe-muller",
        "summary": "Backend engineer with 6+ years building reliable Python & PostgreSQL services — Zero downtime.",
        "skills": {
            "Languages & Data": ["Python", "SQL", "PostgreSQL"],
            "Platforms": ["FastAPI", "Docker", "Kubernetes"],
        },
        "experience": [
            {
                "role": "Senior Backend Engineer",
                "company": "Harbour Cloud Systems",
                "dates": "2022 - 2026",
                "bullets": [
                    "Scaled ingestion APIs to 12M requests/day at 99.95% uptime — cutting p95 latency by 35%.",
                    "Architected automated schema checks and blue/green rollouts.",
                ],
            }
        ],
        "education": [
            {
                "degree": "BSc Computer Science",
                "institution": "University of Sydney",
                "year": "2019",
            }
        ],
    }


def _sample_cover_content() -> dict[str, Any]:
    return {
        "name": "Zoë Müller",
        "email": "zoe.muller@example.com",
        "phone": "+61-400-555-019",
        "greeting": "Dear Hiring Team,",
        "opening": "I am writing to apply for the Senior Backend Engineer role at Pacific Horizon — bringing 6+ years in Python.",
        "bodyParagraphs": [
            "At Harbour Cloud Systems, I scaled Python and PostgreSQL pipelines to 12M daily events at 99.95% uptime.",
            "Highlights across my recent delivery include • zero-downtime migrations • strict provenance controls.",
        ],
        "closing": "Sincerely,",
    }


def test_constants_match_v2_spec() -> None:
    assert FONT == "Times New Roman"
    assert FONT_PDF_UNICODE == "LiberationSerif"
    assert PAGE_W == 215.9
    assert PAGE_H == 279.4
    assert MARGIN_LR == 11.9
    assert MARGIN_TB == 6.6
    assert RESUME_FONTS["name"]["size"] == 20
    assert RESUME_FONTS["title"]["size"] == 11.5
    assert RESUME_FONTS["job_title"]["size"] == 11
    assert RESUME_FONTS["section"]["size"] == 10.5
    assert RESUME_FONTS["bullet"]["size"] == 10.5
    assert RESUME_FONTS["body"]["size"] == 10.5
    assert RESUME_FONTS["contact"]["size"] == 9.5
    assert RESUME_FONTS["location_date"]["size"] == 9.5
    assert COVER_FONTS["name"]["size"] == 14
    assert COVER_FONTS["contact"]["size"] == 10
    assert COVER_FONTS["body"]["size"] == 11
    assert COVER_FONTS["salutation"]["size"] == 11
    assert COVER_FONTS["closing"]["size"] == 11


def _inspect_pdf_page0(pdf_bytes: bytes) -> tuple[int, float, float, list[str], str, list[tuple[float, float, float, float]], list[tuple[float, float, float, float]]]:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    font_names = [
        str(font.get("/BaseFont") or "")
        for font in (reader.pages[0].get("/Resources", {}).get("/Font") or {}).values()
    ]
    text = extract_text(io.BytesIO(pdf_bytes))
    page0 = next(iter(extract_pages(io.BytesIO(pdf_bytes))))
    h_lines: list[tuple[float, float, float, float]] = []
    bboxes: list[tuple[float, float, float, float]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, LTCurve) and abs(node.y1 - node.y0) < 1.0 and (node.x1 - node.x0) > 400:
            h_lines.append((float(node.x0), float(page0.height - node.y1), float(node.x1), float(page0.height - node.y0)))
        if isinstance(node, LTTextLine):
            bboxes.append((float(node.bbox[0]), float(page0.height - node.bbox[3]), float(node.bbox[2]), float(page0.height - node.bbox[1])))
        elif hasattr(node, "__iter__") and not isinstance(node, str):
            for child in node:
                _walk(child)

    _walk(page0)
    return len(reader.pages), float(page0.width), float(page0.height), font_names, text, h_lines, bboxes


def test_export_resume_pdf_geometry_liberation_serif_and_unicode() -> None:
    content = _sample_resume_content()
    # Include an unmappable color emoji too to verify graceful PDF sanitization without crash
    content["summary"] += " 🚀"
    pdf_bytes = export_document_bytes("resume", content, "pdf")
    assert pdf_bytes.startswith(b"%PDF-")

    page_count, width, height, font_names, text, h_lines, bboxes = _inspect_pdf_page0(pdf_bytes)
    assert page_count >= 1
    assert abs(width - 612.0) <= 1.0
    assert abs(height - 792.0) <= 1.0
    assert any("LiberationSerif" in fname for fname in font_names), font_names

    assert "Zoë Müller" in text
    assert "—" in text
    assert "* " in text
    assert "Harbour Cloud Systems" in text

    # Verify margins: left margin ~33.7pt (0.47in) + FPDF 1mm cell padding (~2.8pt), top ~18.7pt (0.26in)
    assert h_lines
    assert abs(h_lines[0][0] - 33.73) <= 0.5, h_lines[0]
    assert abs(h_lines[0][2] - (612.0 - 33.73)) <= 0.5, h_lines[0]

    assert bboxes
    min_x0 = min(b[0] for b in bboxes)
    min_y0 = min(b[1] for b in bboxes)
    max_x1 = max(b[2] for b in bboxes)
    assert 33.5 <= min_x0 <= 37.5, min_x0
    assert 14.0 <= min_y0 <= 22.0, min_y0
    assert max_x1 <= 612.0 - 32.0, max_x1


def test_export_cover_letter_pdf_geometry_and_unicode() -> None:
    pdf_bytes = export_document_bytes("cover_letter", _sample_cover_content(), "pdf")
    assert pdf_bytes.startswith(b"%PDF-")

    _page_count, width, height, font_names, text, _h_lines, bboxes = _inspect_pdf_page0(pdf_bytes)
    assert abs(width - 612.0) <= 1.0
    assert abs(height - 792.0) <= 1.0
    assert any("LiberationSerif" in fname for fname in font_names), font_names

    assert "Zoë Müller" in text
    assert "—" in text
    assert "•" in text
    assert "Dear Hiring Team," in text
    assert "Sincerely," in text

    assert bboxes
    min_x0 = min(b[0] for b in bboxes)
    min_y0 = min(b[1] for b in bboxes)
    assert 33.5 <= min_x0 <= 37.5, min_x0
    assert abs(min_y0 - 18.71) <= 3.0, min_y0


def test_export_docx_dimensions_margins_times_new_roman_and_font_sizes() -> None:
    resume_bytes = export_document_bytes("resume", _sample_resume_content(), "docx")
    res_doc = docx.Document(io.BytesIO(resume_bytes))
    res_sec = res_doc.sections[0]
    assert abs(res_sec.page_width.inches - 8.5) < 0.02
    assert abs(res_sec.page_height.inches - 11.0) < 0.02
    assert abs(res_sec.left_margin.inches - 0.47) < 0.01
    assert abs(res_sec.right_margin.inches - 0.47) < 0.01
    assert abs(res_sec.top_margin.inches - 0.26) < 0.01
    assert abs(res_sec.bottom_margin.inches - 0.26) < 0.01
    assert res_doc.styles["Normal"].font.name == "Times New Roman"

    res_runs = [run for para in res_doc.paragraphs for run in para.runs if run.text.strip()]
    assert res_runs
    assert all(run.font.name == "Times New Roman" for run in res_runs)
    res_sizes = {round(run.font.size.pt, 1) for run in res_runs if run.font.size is not None}
    assert {20.0, 11.5, 11.0, 10.5}.issubset(res_sizes), res_sizes

    res_text = "\n".join(p.text for p in res_doc.paragraphs)
    assert "Zoë Müller" in res_text
    assert "—" in res_text

    cover_bytes = export_document_bytes("cover_letter", _sample_cover_content(), "docx")
    cov_doc = docx.Document(io.BytesIO(cover_bytes))
    cov_sec = cov_doc.sections[0]
    assert abs(cov_sec.page_width.inches - 8.5) < 0.02
    assert abs(cov_sec.page_height.inches - 11.0) < 0.02
    assert abs(cov_sec.left_margin.inches - 0.47) < 0.01
    assert abs(cov_sec.right_margin.inches - 0.47) < 0.01
    assert abs(cov_sec.top_margin.inches - 0.26) < 0.01
    assert abs(cov_sec.bottom_margin.inches - 0.26) < 0.01
    assert cov_doc.styles["Normal"].font.name == "Times New Roman"

    cov_runs = [run for para in cov_doc.paragraphs for run in para.runs if run.text.strip()]
    assert cov_runs
    assert all(run.font.name == "Times New Roman" for run in cov_runs)
    cov_sizes = {round(run.font.size.pt, 1) for run in cov_runs if run.font.size is not None}
    assert {14.0, 11.0}.issubset(cov_sizes), cov_sizes

    cov_text = "\n".join(p.text for p in cov_doc.paragraphs)
    assert "Zoë Müller" in cov_text
    assert "•" in cov_text


def test_parse_resume_bytes_extracts_pdf_docx_and_text_formats() -> None:
    resume_content = _sample_resume_content()
    pdf_bytes = export_document_bytes("resume", resume_content, "pdf")
    docx_bytes = export_document_bytes("resume", resume_content, "docx")

    parsed_pdf = parse_resume_bytes("Zoe_Muller.pdf", pdf_bytes)
    assert parsed_pdf["source"] == "file-upload"
    assert parsed_pdf["parsed_format"] == "pdf"
    assert parsed_pdf["filename"] == "Zoe_Muller.pdf"
    assert "Zoë Müller" in parsed_pdf["raw_text"]
    assert parsed_pdf["summary"]
    assert any(s.lower() == "python" for s in parsed_pdf["skills"])
    assert parsed_pdf["experience"]
    assert parsed_pdf["education"]

    parsed_docx = parse_resume_bytes("Zoe_Muller.docx", docx_bytes)
    assert parsed_docx["source"] == "file-upload"
    assert parsed_docx["parsed_format"] == "docx"
    assert parsed_docx["name"] == "Zoë Müller"
    assert parsed_docx["headline"]
    assert any(s.lower() == "postgresql" for s in parsed_docx["skills"])
    assert parsed_docx["experience"]
    assert parsed_docx["education"]

    md_text = (
        "# Jane Doe\n"
        "Principal Platform Engineer\n"
        "jane.doe@example.com | +61-400-111-222\n\n"
        "## Summary\nDistributed systems engineer focused on reliability.\n\n"
        "## Skills\nPython, SQL, Kubernetes\n\n"
        "## Experience\nStaff Engineer — Acme Corp (2023 - Present)\n"
        "- Reduced API latency by 40%.\n\n"
        "## Education\nBSc Computer Science — State University (2018)\n"
    ).encode()
    parsed_md = parse_resume_bytes("cv.md", md_text)
    assert parsed_md["name"] == "Jane Doe"
    assert parsed_md["headline"] == "Principal Platform Engineer"
    assert parsed_md["email"] == "jane.doe@example.com"
    assert "Distributed systems engineer" in parsed_md["summary"]
    assert any(s.lower() == "kubernetes" for s in parsed_md["skills"])
    assert parsed_md["experience"][0]["company"] == "Acme Corp"
    assert parsed_md["education"][0]["year"] == "2018"

    with pytest.raises(ValueError):
        parse_resume_bytes("empty.txt", b"")
    with pytest.raises(ValueError):
        parse_resume_bytes("malware.exe", b"MZ\x90\x00")
    with pytest.raises(ValueError):
        parse_resume_bytes("corrupt.pdf", b"%PDF-1.4\ncorrupt-payload")
    with pytest.raises(ValueError):
        parse_resume_bytes("corrupt.docx", b"not-a-zip")


def test_get_or_create_document_export_caches_in_artifact_storage_and_updates_db(
    db: Any, user: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    try:
        profile = get_or_create_active_profile(db, user.id)
        resume = Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=profile.id,
            kind="master",
            version=1,
            approved=True,
            content=_sample_resume_content(),
        )
        cover = CoverLetter(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=profile.id,
            kind="tailored",
            version=1,
            approved=True,
            content=_sample_cover_content(),
        )
        db.add_all([resume, cover])
        db.commit()

        pdf_data, pdf_mime, pdf_name = get_or_create_document_export(
            db, user.id, "resume", resume, "pdf", profile=profile, user=user
        )
        assert pdf_data.startswith(b"%PDF-")
        assert pdf_mime == "application/pdf"
        assert pdf_name.endswith("_Resume.pdf")
        expected_pdf_key = f"{user_artifact_prefix(user.id)}documents/resume/{resume.id}/export.pdf"
        assert resume.pdf_artifact_key == expected_pdf_key
        storage = get_artifact_storage()
        assert storage.exists(expected_pdf_key)
        assert storage.get(expected_pdf_key) == pdf_data

        # Second call returns exact cached bytes without error
        cached_pdf, _, _ = get_or_create_document_export(
            db, user.id, "resume", resume, "pdf", profile=profile, user=user
        )
        assert cached_pdf == pdf_data

        docx_data, docx_mime, docx_name = get_or_create_document_export(
            db, user.id, "cover_letter", cover, "docx", profile=profile, user=user
        )
        assert docx_data.startswith(b"PK")
        assert docx_mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        assert docx_name.endswith("_Cover_Letter.docx")
        expected_docx_key = (
            f"{user_artifact_prefix(user.id)}documents/cover_letter/{cover.id}/export.docx"
        )
        assert cover.docx_artifact_key == expected_docx_key
        assert storage.get(expected_docx_key) == docx_data

        # Missing object in storage is regenerated cleanly
        storage.delete(expected_docx_key)
        regen_data, _, _ = get_or_create_document_export(
            db, user.id, "cover_letter", cover, "docx", profile=profile, user=user
        )
        assert regen_data.startswith(b"PK")
        assert storage.exists(expected_docx_key)
    finally:
        reset_artifact_storage()


def test_ui_resume_fields_roundtrip_into_pdf_export_and_browser_upload_path(
    db, user, tmp_path, monkeypatch
):
    """UI-authored fullName and education[].qualification export cleanly to PDF,
    and _resolve_resume_artifact_path renders the full V2 PDF via doc_export."""
    from types import SimpleNamespace

    from src.plugins.agent.runner import _resolve_resume_artifact_path

    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    try:
        parsed = parse_resume_bytes(
            "cv.txt",
            "Elena Vance\nelena@example.com\n\nEXPERIENCE\nStaff Engineer — Orbit Corp (2021 - 2025)\n* Built systems\n\nEDUCATION\nM.Sc. Computer Science — ETH Zurich (2020)\n".encode(),
        )
        assert parsed["fullName"] == "Elena Vance"
        assert parsed["experience"][0]["start"] == "2021"
        assert parsed["education"][0]["qualification"] == "M.Sc. Computer Science"

        ui_resume = Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            kind="master",
            version=1,
            approved=True,
            content={
                "fullName": "Marcus Sterling",
                "email": "marcus@example.com",
                "summary": "Distributed systems architect.",
                "skills": ["python", "rust"],
                "experience": [{"role": "Principal Engineer", "company": "Apex Labs", "start": "2020", "end": "Present", "bullets": ["Scaled core API"]}],
                "education": [{"qualification": "B.Eng. Software Engineering", "institution": "UNSW", "year": "2018"}],
            },
        )
        db.add(ui_resume)
        db.commit()

        local_pdf = _resolve_resume_artifact_path(
            db, user, SimpleNamespace(run_id="run-b07"), application_id=None
        )
        assert local_pdf is not None
        reader = PdfReader(local_pdf)
        assert len(reader.pages) >= 1
        text = extract_text(str(local_pdf))
        assert "Marcus Sterling" in text
        assert "Principal Engineer" in text
        assert "B.Eng. Software Engineering" in text
    finally:
        reset_artifact_storage()


# --- Phase 8.2: Per-Job Custom Document Upload Override ---------------------


def test_per_job_custom_pdf_and_docx_upload_override_and_cascade_delete(
    client: Any, db: Any, user: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 8.2: uploading a custom PDF resume or DOCX cover letter for a job
    validates magic bytes, persists per-user artifacts in ArtifactStorage, links
    tailored DB rows to job_id, serves the uploaded PDF on export, and cascades
    cleanly on DELETE /api/v1/documents/{id}."""
    from _helpers import HEADERS

    from src.models.models import Job

    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "custom-uploads"))
    reset_artifact_storage()
    try:
        job = Job(
            id=str(uuid.uuid4()),
            source="test",
            external_id=f"ext-{uuid.uuid4()}",
            content_hash=uuid.uuid4().hex,
            title="Senior Backend Engineer",
            company="Harbour Cloud Systems",
            location="Sydney, AU",
            description="Python FastAPI PostgreSQL",
        )
        db.add(job)
        db.commit()

        pdf_bytes = export_document_bytes("resume", _sample_resume_content(), "pdf")
        r_pdf = client.post(
            f"/api/v1/jobs/{job.id}/documents/upload",
            headers=HEADERS,
            files={"file": ("Custom_Resume.pdf", pdf_bytes, "application/pdf")},
            data={"kind": "resume"},
        )
        assert r_pdf.status_code == 201, r_pdf.text
        body = r_pdf.json()
        assert body["kind"] == "resume"
        assert body["jobId"] == job.id
        assert body["filename"] == "Custom_Resume.pdf"
        assert body["artifactKey"].startswith(user_artifact_prefix(str(user.id)))
        assert body["content"]["customUpload"] is True
        assert "Zoë Müller" in body["content"]["raw_text"]

        storage = get_artifact_storage()
        assert storage.exists(body["artifactKey"])
        assert storage.get(body["artifactKey"]) == pdf_bytes

        # Exporting PDF returns the exact uploaded custom PDF bytes
        r_exp = client.get(
            f"/api/v1/documents/{body['id']}/export?format=pdf",
            headers=HEADERS,
        )
        assert r_exp.status_code == 200, r_exp.text
        assert r_exp.content == pdf_bytes

        row = db.query(Resume).filter(Resume.id == body["id"]).first()
        assert row is not None
        assert row.kind == "tailored"
        assert row.job_id == job.id
        assert row.pdf_artifact_key == body["artifactKey"]

        # Deleting document removes DB row AND ArtifactStorage object cleanly
        r_del = client.delete(f"/api/v1/documents/{body['id']}", headers=HEADERS)
        assert r_del.status_code == 204, r_del.text
        db.expire_all()
        assert db.query(Resume).filter(Resume.id == body["id"]).first() is None
        assert not storage.exists(body["artifactKey"])

        # Upload DOCX cover letter override
        docx_bytes = export_document_bytes("cover_letter", _sample_cover_content(), "docx")
        r_cov = client.post(
            f"/api/v1/jobs/{job.id}/documents/upload",
            headers=HEADERS,
            files={
                "file": (
                    "Custom_Cover.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            data={"kind": "cover_letter"},
        )
        assert r_cov.status_code == 201, r_cov.text
        cov_body = r_cov.json()
        assert cov_body["kind"] == "cover_letter"
        assert cov_body["jobId"] == job.id
        assert cov_body["filename"] == "Custom_Cover.docx"
        assert storage.exists(cov_body["artifactKey"])
        cov_row = db.query(CoverLetter).filter(CoverLetter.id == cov_body["id"]).first()
        assert cov_row is not None
        assert cov_row.job_id == job.id
        assert cov_row.docx_artifact_key == cov_body["artifactKey"]

        r_del_cov = client.delete(f"/api/v1/documents/{cov_body['id']}", headers=HEADERS)
        assert r_del_cov.status_code == 204, r_del_cov.text
        db.expire_all()
        assert db.query(CoverLetter).filter(CoverLetter.id == cov_body["id"]).first() is None
        assert not storage.exists(cov_body["artifactKey"])
    finally:
        reset_artifact_storage()


def test_per_job_custom_upload_rejects_missing_job_bad_magic_and_unsupported_ext(
    client: Any, db: Any
) -> None:
    """404 for unknown job_id; 422 for spoofed PDF magic bytes or .txt upload."""
    from _helpers import HEADERS

    from src.models.models import Job

    missing_job_id = str(uuid.uuid4())
    pdf_bytes = export_document_bytes("resume", _sample_resume_content(), "pdf")
    r_404 = client.post(
        f"/api/v1/jobs/{missing_job_id}/documents/upload",
        headers=HEADERS,
        files={"file": ("resume.pdf", pdf_bytes, "application/pdf")},
        data={"kind": "resume"},
    )
    assert r_404.status_code == 404

    job = Job(
        id=str(uuid.uuid4()),
        source="test",
        external_id=f"ext-{uuid.uuid4()}",
        content_hash=uuid.uuid4().hex,
        title="Platform Engineer",
        company="Orbit Labs",
        location="Remote",
        description="Python",
    )
    db.add(job)
    db.commit()

    # Spoofed executable disguised as PDF -> rejected by upload_scan
    r_spoof = client.post(
        f"/api/v1/jobs/{job.id}/documents/upload",
        headers=HEADERS,
        files={"file": ("evil.pdf", b"MZ\x90\x00not-a-pdf", "application/pdf")},
        data={"kind": "resume"},
    )
    assert r_spoof.status_code == 422

    # Plain .txt is accepted alongside .pdf/.docx/.md on custom job document uploads
    r_txt = client.post(
        f"/api/v1/jobs/{job.id}/documents/upload",
        headers=HEADERS,
        files={"file": ("notes.txt", b"Plain text resume notes", "text/plain")},
        data={"kind": "resume"},
    )
    assert r_txt.status_code == 201

    # Unsupported extension (.html) rejected with 422
    r_html = client.post(
        f"/api/v1/jobs/{job.id}/documents/upload",
        headers=HEADERS,
        files={"file": ("notes.html", b"<html><body>Resume</body></html>", "text/html")},
        data={"kind": "resume"},
    )
    assert r_html.status_code == 422


def test_resume_and_custom_job_uploads_read_bounded_size(client, db, user, monkeypatch):
    import importlib
    from types import SimpleNamespace

    from src.core.upload_scan import MAX_UPLOAD_BYTES
    from src.models.models import Job

    resume_router = importlib.import_module("src.plugins.resume.router")

    read_sizes: list[int | None] = []

    class _CountingFile:
        def __init__(self, payload: bytes):
            self._payload = payload

        def read(self, n: int | None = None) -> bytes:
            read_sizes.append(n)
            return self._payload if n is None else self._payload[:n]

    job = Job(
        id=str(uuid.uuid4()),
        source="test",
        external_id=f"ext-{uuid.uuid4()}",
        content_hash=uuid.uuid4().hex,
        title="Bounded Upload Engineer",
        company="Orbit Labs",
        location="Remote",
        description="Python",
    )
    db.add(job)
    db.commit()

    oversized = b"%PDF-1.4\n" + (b"A" * (MAX_UPLOAD_BYTES + 1024))
    fake_upload_1 = SimpleNamespace(filename="big.pdf", file=_CountingFile(oversized))
    with pytest.raises(Exception) as exc1:
        resume_router.upload_resume_file(file=fake_upload_1, db=db, user=user)
    assert getattr(exc1.value, "status_code", None) == 422

    fake_upload_2 = SimpleNamespace(filename="big.pdf", file=_CountingFile(oversized))
    with pytest.raises(Exception) as exc2:
        resume_router.upload_custom_job_document(
            job_id=uuid.UUID(job.id),
            file=fake_upload_2,
            kind="resume",
            db=db,
            user=user,
        )
    assert getattr(exc2.value, "status_code", None) == 422
    assert read_sizes == [MAX_UPLOAD_BYTES + 1, MAX_UPLOAD_BYTES + 1]


def test_cover_content_to_markdown_avoids_double_header() -> None:
    from src.plugins.resume.services.doc_export import _cover_content_to_markdown

    raw_letter = (
        "Jane Doe\n"
        "Sydney | jane@example.com | [LinkedIn](https://linkedin.com/in/jane)\n\n"
        "Dear Hiring Team,\n\n"
        "I built backend APIs in Python.\n\n"
        "Kind regards,\n\nJane Doe"
    )
    md = _cover_content_to_markdown(
        {"text": raw_letter, "name": "Jane Doe", "email": "jane@example.com"},
    )
    assert md.count("Jane Doe") == 2  # header + signature, NOT duplicated header
    assert md.startswith("Jane Doe\nSydney |")
    assert md.count("jane@example.com") == 1


def test_cover_contact_blocks_unsafe_urls_and_supports_multilingual_markers() -> None:
    from docx import Document

    from src.plugins.resume.services.doc_export import (
        _COVER_CLOSING_RE,
        _COVER_SALUTATION_RE,
        COVER_FONTS,
        _add_cover_contact_docx_runs,
        _ResumePDF,
    )

    doc = Document()
    para = doc.add_paragraph()
    _add_cover_contact_docx_runs(
        para,
        "[Bad](javascript:alert(1)) | [Good](https://example.com)",
    )
    rels = [r.target_ref for r in doc.part.rels.values()]
    assert not any("javascript:" in str(ref).lower() for ref in rels)
    assert "https://example.com" in rels

    pdf = _ResumePDF(COVER_FONTS)
    pdf._set_font("contact")
    captured_links: list[Any] = []
    orig_write = pdf.write

    def _spy_write(h: float, txt: str = "", link: Any = None, **kw: Any) -> Any:
        captured_links.append((txt, link))
        return orig_write(h, txt, link=link or "", **kw)

    pdf.write = _spy_write  # type: ignore[method-assign]
    pdf._write_cover_contact_line("[Bad](javascript:alert(1)) | [Good](https://example.com)")
    assert any(txt == "Bad" and not link for txt, link in captured_links)
    assert any(txt == "Good" and link == "https://example.com" for txt, link in captured_links)

    for sal in ("Dear Team,", "Sehr geehrte Damen", "Madame,", "Estimado equipo,", "تحية طيبة"):
        assert _COVER_SALUTATION_RE.match(sal), sal
    for cls in ("Kind regards,", "Mit freundlichen Grüßen", "Cordialement,", "Atentamente", "مع أطيب التحيات"):
        assert _COVER_CLOSING_RE.match(cls), cls


def test_pdf_export_returns_x_page_count_and_rtl_shaping_failure_warns(
    client, db, user, monkeypatch
) -> None:
    from _helpers import HEADERS, make_master_resume

    from src.plugins.resume.services import doc_export

    resume = make_master_resume(db, user, approved=True)
    resp = client.get(f"/api/v1/documents/{resume.id}/export?format=pdf", headers=HEADERS)
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("X-Page-Count") == "1"

    warnings: list[str] = []
    monkeypatch.setattr(doc_export.log, "warning", lambda event, **kw: warnings.append(event))
    pdf = doc_export._ResumePDF(doc_export.RESUME_FONTS)
    monkeypatch.setattr(pdf, "set_text_shaping", lambda _flag: (_ for _ in ()).throw(RuntimeError("no harfbuzz")))
    pdf._ensure_fallbacks_for("مرحبا بالعالم")
    assert "pdf_rtl_text_shaping_failed" in warnings


def test_docx_rtl_bidi_table_row_flip_and_unified_bullet_glyph() -> None:
    import zipfile

    from docx.oxml.ns import qn

    from src.plugins.resume.services import doc_export

    ar_resume_md = (
        "# سارة المنصور\n"
        "**مهندسة برمجيات**\n"
        "sara@example.com\n\n"
        "## الخبرات\n"
        "* تطوير واجهات برمجة التطبيقات\n\n"
        "## المهارات\n"
        "| اللغات | بايثون, SQL |\n"
    )
    docx_bytes = doc_export.export_resume_docx_bytes(ar_resume_md)
    ar_doc = docx.Document(io.BytesIO(docx_bytes))

    # Every paragraph containing Arabic text carries <w:bidi/> and Arabic runs carry <w:rtl/>
    ar_paras = [p for p in ar_doc.paragraphs if doc_export._has_rtl(p.text)]
    assert ar_paras
    for p in ar_paras:
        p_pr = p._p.pPr
        assert p_pr is not None and p_pr.find(qn("w:bidi")) is not None, p.text
        rtl_runs = [
            r for r in p.runs
            if doc_export._has_rtl(r.text) and r._element.rPr is not None and r._element.rPr.find(qn("w:rtl")) is not None
        ]
        assert rtl_runs, p.text

    # RTL table_row flips order: value before category
    skill_para = next(p for p in ar_doc.paragraphs if "اللغات" in p.text and "بايثون" in p.text)
    assert skill_para.text.index("بايثون") < skill_para.text.index("اللغات")

    # Raw XML check for Arabic cover letter too
    ar_cover_docx = doc_export.export_cover_docx_bytes(
        "سارة المنصور\nsara@example.com\n\nتحية طيبة\n\nأعمل مهندسة برمجيات.\n\nمع التحية\nسارة المنصور"
    )
    with zipfile.ZipFile(io.BytesIO(ar_cover_docx)) as zf:
        cov_xml = zf.read("word/document.xml").decode("utf-8")
    assert "w:bidi" in cov_xml
    assert "w:rtl" in cov_xml

    # PDF table_row flips columns for RTL (val left, cat right, right-aligned)
    pdf = doc_export._ResumePDF(doc_export.RESUME_FONTS)
    calls: list[tuple[str, float, str, str]] = []
    orig_cell = pdf.cell
    orig_multi = pdf.multi_cell

    def _spy_cell(w=0, h=0, text="", *args, **kwargs):
        calls.append(("cell", float(pdf.get_x()), text, kwargs.get("align", "")))
        return orig_cell(w, h, text, *args, **kwargs)

    def _spy_multi(w, h=0, text="", *args, **kwargs):
        calls.append(("multi", float(pdf.get_x()), text, kwargs.get("align", "")))
        return orig_multi(w, h, text, *args, **kwargs)

    pdf.cell = _spy_cell  # type: ignore[method-assign]
    pdf.multi_cell = _spy_multi  # type: ignore[method-assign]
    pdf.render("| اللغات | بايثون, SQL |\n* تطوير الأنظمة\n")
    val_call = next(c for c in calls if "بايثون" in c[2])
    cat_call = next(c for c in calls if "اللغات" in c[2])
    assert val_call[1] < cat_call[1]
    assert val_call[3] == "R"
    assert cat_call[3] == "R"

    # Unified bullet glyph: both PDF and DOCX emit "* " for markdown bullets
    en_resume_md = "# Jordan\n\n## EXPERIENCE\n* Built fast APIs\n"
    en_docx = docx.Document(io.BytesIO(doc_export.export_resume_docx_bytes(en_resume_md)))
    assert any(p.text.startswith("* Built fast APIs") for p in en_docx.paragraphs)
    en_pdf_text = extract_text(io.BytesIO(doc_export.export_resume_pdf_bytes(en_resume_md)))
    assert "* Built fast APIs" in en_pdf_text




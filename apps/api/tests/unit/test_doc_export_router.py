"""Integration tests for Section 2.4 router endpoints:
- Profile Q&A / Contact Defaults persistence, inheritance & switching
- /api/v1/resumes/upload (.pdf, .docx, security scan rejections)
- /api/v1/documents/{document_id}/export (PDF/DOCX, headers, cross-user 404)
- DELETE /api/v1/documents/{document_id} (atomic artifact removal on disk)
"""
from __future__ import annotations

import io
import uuid
import zipfile
from pathlib import Path
from typing import Any

import docx
import pytest
from _helpers import HEADERS
from fpdf import FPDF

from src.core.profiles import get_or_create_active_profile
from src.core.storage import get_artifact_storage, reset_artifact_storage
from src.models.models import CoverLetter, Resume, User


def _make_pdf_bytes(
    text: str = (
        "Jordan Taylor\n"
        "Principal Backend Engineer\n"
        "jordan.taylor@example.com | +61-400-222-333\n\n"
        "Summary\n"
        "Built resilient distributed services.\n\n"
        "Skills\n"
        "Python, FastAPI, PostgreSQL\n\n"
        "Experience\n"
        "Staff Engineer - Harbour Systems (2022 - 2026)\n"
        "- Scaled ingestion pipelines to 10M req/day.\n"
    ),
) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    pdf.multi_cell(0, 6, text)
    return bytes(pdf.output())


def _make_docx_bytes(
    text: str = (
        "Samira Patel\n"
        "Senior Platform Engineer\n"
        "samira.patel@example.com\n\n"
        "Summary\n"
        "Cloud reliability and API platform engineering.\n\n"
        "Skills\n"
        "Python, Docker, Kubernetes\n"
    ),
) -> bytes:
    document = docx.Document()
    for line in text.splitlines():
        document.add_paragraph(line)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _build_zip_bytes(entries: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w") as zf:
        for name, payload, compression in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = compression
            zf.writestr(info, payload)
    return buf.getvalue()


def test_profile_qa_contact_defaults_crud_inheritance_and_switching(client: Any, db: Any, user: Any) -> None:
    create_payload = {
        "name": "Backend AU",
        "locations": ["Sydney, AU"],
        "roles": ["Backend Engineer"],
        "workAuthorization": "Australian Citizen",
        "requiresSponsorship": False,
        "noticePeriod": "4 weeks",
        "willingToRelocate": True,
        "eeoDefaults": {"veteran": "Prefer not to say", "disability": "No"},
        "phone": "+61 400 111 222",
        "linkedinUrl": "https://linkedin.com/in/jordan-taylor",
        "portfolioUrl": "https://jordantaylor.dev",
        "activate": True,
    }
    r = client.post("/api/v1/profiles", json=create_payload, headers=HEADERS)
    assert r.status_code == 201, r.text
    p1 = r.json()
    assert p1["workAuthorization"] == "Australian Citizen"
    assert p1["requiresSponsorship"] is False
    assert p1["noticePeriod"] == "4 weeks"
    assert p1["willingToRelocate"] is True
    assert p1["eeoDefaults"] == {"veteran": "Prefer not to say", "disability": "No"}
    assert p1["phone"] == "+61 400 111 222"
    assert p1["linkedinUrl"] == "https://linkedin.com/in/jordan-taylor"
    assert p1["portfolioUrl"] == "https://jordantaylor.dev"

    # Partial PATCH updates only sent fields, keeping all other Q&A/Contact defaults intact.
    r_patch = client.patch(
        f"/api/v1/profiles/{p1['id']}",
        json={"noticePeriod": "2 weeks", "requiresSponsorship": True},
        headers=HEADERS,
    )
    assert r_patch.status_code == 200, r_patch.text
    p1_updated = r_patch.json()
    assert p1_updated["noticePeriod"] == "2 weeks"
    assert p1_updated["requiresSponsorship"] is True
    assert p1_updated["workAuthorization"] == "Australian Citizen"
    assert p1_updated["eeoDefaults"] == {"veteran": "Prefer not to say", "disability": "No"}
    assert p1_updated["phone"] == "+61 400 111 222"

    # copyFromProfileId inherits Q&A/Contact defaults when omitted, and overrides cleanly when supplied.
    r_copy = client.post(
        "/api/v1/profiles",
        json={
            "name": "US Remote Track",
            "copyFromProfileId": p1["id"],
            "workAuthorization": "US H1B Visa Required",
            "activate": False,
        },
        headers=HEADERS,
    )
    assert r_copy.status_code == 201, r_copy.text
    p2 = r_copy.json()
    assert p2["workAuthorization"] == "US H1B Visa Required"
    assert p2["requiresSponsorship"] is True
    assert p2["noticePeriod"] == "2 weeks"
    assert p2["willingToRelocate"] is True
    assert p2["eeoDefaults"] == {"veteran": "Prefer not to say", "disability": "No"}
    assert p2["linkedinUrl"] == "https://linkedin.com/in/jordan-taylor"

    # Independent Q&A update on p2 does not leak to p1 when switching active profiles.
    r_patch_p2 = client.patch(
        f"/api/v1/profiles/{p2['id']}",
        json={"phone": "+1 415 555 0100", "willingToRelocate": False},
        headers=HEADERS,
    )
    assert r_patch_p2.status_code == 200
    r_act = client.post(f"/api/v1/profiles/{p2['id']}/activate", headers=HEADERS)
    assert r_act.status_code == 200
    assert r_act.json()["isActive"] is True
    assert r_act.json()["phone"] == "+1 415 555 0100"
    assert r_act.json()["willingToRelocate"] is False

    r_list = client.get("/api/v1/profiles", headers=HEADERS)
    assert r_list.status_code == 200
    by_id = {row["id"]: row for row in r_list.json()}
    assert by_id[p1["id"]]["isActive"] is False
    assert by_id[p1["id"]]["phone"] == "+61 400 111 222"
    assert by_id[p1["id"]]["willingToRelocate"] is True
    assert by_id[p2["id"]]["isActive"] is True
    assert by_id[p2["id"]]["phone"] == "+1 415 555 0100"


def test_resume_upload_accepts_pdf_and_docx_and_rejects_malicious_payloads(
    client: Any, db: Any, user: Any
) -> None:
    pdf_bytes = _make_pdf_bytes()
    r_pdf = client.post(
        "/api/v1/resumes/upload",
        files={"file": ("jordan_cv.pdf", pdf_bytes, "application/pdf")},
        headers=HEADERS,
    )
    assert r_pdf.status_code == 201, r_pdf.text
    pdf_body = r_pdf.json()
    assert pdf_body["kind"] == "master"
    assert pdf_body["content"]["parsed_format"] == "pdf"
    assert pdf_body["content"]["source"] == "file-upload"
    assert "Jordan Taylor" in pdf_body["content"]["raw_text"]

    docx_bytes = _make_docx_bytes()
    r_docx = client.post(
        "/api/v1/resumes/upload",
        files={
            "file": (
                "samira_cv.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=HEADERS,
    )
    assert r_docx.status_code == 201, r_docx.text
    docx_body = r_docx.json()
    assert docx_body["kind"] == "master"
    assert docx_body["content"]["parsed_format"] == "docx"
    assert "Samira Patel" in docx_body["content"]["raw_text"]

    # Active-script fake PDF rejected at scan gate with 422.
    bad_pdf = b"%PDF-1.7\n<script>alert('xss')</script>\n%%EOF\n"
    r_xss = client.post(
        "/api/v1/resumes/upload",
        files={"file": ("evil.pdf", bad_pdf, "application/pdf")},
        headers=HEADERS,
    )
    assert r_xss.status_code == 422
    assert "rejected" in r_xss.json()["message"].lower()

    # High compression-ratio zip bomb .docx (>= 100:1 / 1000:1) rejected at scan gate with 422.
    bomb_docx = _build_zip_bytes(
        [
            ("[Content_Types].xml", b"<Types/>", zipfile.ZIP_DEFLATED),
            ("word/document.xml", b"A" * 600_000, zipfile.ZIP_DEFLATED),
        ]
    )
    r_bomb = client.post(
        "/api/v1/resumes/upload",
        files={
            "file": (
                "bomb.docx",
                bomb_docx,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=HEADERS,
    )
    assert r_bomb.status_code == 422
    assert "rejected" in r_bomb.json()["message"].lower()

    # VBA macro .docx rejected at scan gate with 422.
    macro_docx = _build_zip_bytes(
        [
            ("[Content_Types].xml", b"<Types/>", zipfile.ZIP_DEFLATED),
            ("word/document.xml", b"<w:document/>", zipfile.ZIP_DEFLATED),
            ("word/vbaProject.bin", b"macro-payload", zipfile.ZIP_DEFLATED),
        ]
    )
    r_macro = client.post(
        "/api/v1/resumes/upload",
        files={
            "file": (
                "macro.docx",
                macro_docx,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=HEADERS,
    )
    assert r_macro.status_code == 422
    assert "rejected" in r_macro.json()["message"].lower()

    # Only the 2 legitimate uploads were stored.
    assert db.query(Resume).filter(Resume.user_id == user.id).count() == 2


def test_document_export_pdf_docx_headers_cross_user_404_and_atomic_delete(
    client: Any,
    db: Any,
    user: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_dir = tmp_path / "artifacts"
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(artifact_dir))
    reset_artifact_storage()
    try:
        profile = get_or_create_active_profile(db, user.id)
        profile.phone = "+61 400 555 999"
        profile.linkedin_url = "https://linkedin.com/in/test-candidate"
        db.add(profile)
        db.commit()

        resume = Resume(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=profile.id,
            kind="master",
            version=1,
            approved=True,
            content={
                "name": "Test Candidate",
                "headline": "Backend Engineer",
                "email": "test.candidate@example.com",
                "summary": "Building reliable backend APIs.",
                "skills": {"Languages": ["Python", "SQL"]},
                "experience": [
                    {
                        "role": "Backend Engineer",
                        "company": "Acme Cloud",
                        "dates": "2023 - 2026",
                        "bullets": ["Reduced p95 latency by 30%."],
                    }
                ],
            },
        )
        cover = CoverLetter(
            id=str(uuid.uuid4()),
            user_id=user.id,
            profile_id=profile.id,
            kind="tailored",
            version=1,
            approved=True,
            content={
                "name": "Test Candidate",
                "company": "Acme Cloud",
                "role": "Staff Backend Engineer",
                "date": "December 2026",
                "paragraphs": [
                    "Dear Hiring Team,",
                    "I am excited to apply for the Staff Backend Engineer role at Acme Cloud.",
                ],
            },
        )
        other_user = User(
            id=str(uuid.uuid4()),
            email="other@example.com",
            name="Other User",
        )
        db.add(other_user)
        db.flush()
        other_resume = Resume(
            id=str(uuid.uuid4()),
            user_id=other_user.id,
            kind="master",
            version=1,
            approved=True,
            content={"name": "Other Person", "summary": "Secret"},
        )
        other_cover = CoverLetter(
            id=str(uuid.uuid4()),
            user_id=other_user.id,
            kind="tailored",
            version=1,
            approved=True,
            content={"name": "Other Person", "paragraphs": ["Private cover letter."]},
        )
        db.add_all([resume, cover, other_resume, other_cover])
        db.commit()

        for doc_id, suffix in ((resume.id, "_Resume"), (cover.id, "_Cover_Letter")):
            r_pdf = client.get(f"/api/v1/documents/{doc_id}/export?format=pdf", headers=HEADERS)
            assert r_pdf.status_code == 200, r_pdf.text
            assert r_pdf.headers["content-type"].startswith("application/pdf")
            assert r_pdf.headers["x-content-type-options"] == "nosniff"
            assert f'{suffix}.pdf"' in r_pdf.headers["content-disposition"]
            assert r_pdf.headers["content-disposition"].startswith("attachment; filename=")
            assert r_pdf.content.startswith(b"%PDF-")

            r_docx = client.get(f"/api/v1/documents/{doc_id}/export?format=docx", headers=HEADERS)
            assert r_docx.status_code == 200, r_docx.text
            assert (
                r_docx.headers["content-type"]
                == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            )
            assert r_docx.headers["x-content-type-options"] == "nosniff"
            assert f'{suffix}.docx"' in r_docx.headers["content-disposition"]
            assert r_docx.content.startswith(b"PK")

        # Invalid format query returns 422.
        r_bad_fmt = client.get(f"/api/v1/documents/{resume.id}/export?format=txt", headers=HEADERS)
        assert r_bad_fmt.status_code == 422

        # Cross-user exports return 404 for both Resume and CoverLetter.
        assert (
            client.get(f"/api/v1/documents/{other_resume.id}/export?format=pdf", headers=HEADERS).status_code
            == 404
        )
        assert (
            client.get(f"/api/v1/documents/{other_cover.id}/export?format=docx", headers=HEADERS).status_code
            == 404
        )

        db.refresh(resume)
        db.refresh(cover)
        storage = get_artifact_storage()
        assert resume.pdf_artifact_key and storage.exists(resume.pdf_artifact_key)
        assert resume.docx_artifact_key and storage.exists(resume.docx_artifact_key)
        assert cover.pdf_artifact_key and storage.exists(cover.pdf_artifact_key)
        assert cover.docx_artifact_key and storage.exists(cover.docx_artifact_key)

        # Delete resume and cover letter: atomic removal leaves zero artifact files on disk.
        assert client.delete(f"/api/v1/documents/{resume.id}", headers=HEADERS).status_code == 204
        assert client.delete(f"/api/v1/documents/{cover.id}", headers=HEADERS).status_code == 204

        remaining_files = [p for p in artifact_dir.rglob("*") if p.is_file()]
        assert remaining_files == []
        assert client.get(f"/api/v1/documents/{resume.id}/export?format=pdf", headers=HEADERS).status_code == 404
        assert client.get(f"/api/v1/documents/{cover.id}/export?format=docx", headers=HEADERS).status_code == 404
    finally:
        reset_artifact_storage()

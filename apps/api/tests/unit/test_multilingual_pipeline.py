"""Section 5.2 Backend Multilingual Pipeline Verification.

Covers:
1. user_prefs locale normalization & currency derivation (en, de, fr, es, ar + regional tags).
2. Settings PATCH/GET locale round-trip and 422 validation on invalid locale tags.
3. German (de) and Arabic (ar) Job creation, language detection, listing & detail endpoints.
4. Matching & Tailoring pipeline on de/ar jobs + /api/v1/documents/{id}/export (PDF & DOCX).
5. Direct doc_export PDF/DOCX rendering across en, de, fr, es, ar with UTF-8 XML preservation.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from _helpers import HEADERS, make_job, make_master_resume
from pdfminer.high_level import extract_text as pdf_extract_text
from pypdf import PdfReader

from src.core.profiles import get_or_create_active_profile
from src.core.storage import reset_artifact_storage
from src.core.user_prefs import (
    LANGUAGE_CURRENCY,
    effective_currency,
    normalize_locale,
)
from src.models.models import CoverLetter, Resume
from src.plugins.resume.services.doc_export import (
    export_cover_docx_bytes,
    export_cover_pdf_bytes,
    export_resume_docx_bytes,
    export_resume_pdf_bytes,
)
from src.services.matching import detect_language


def test_user_prefs_multilingual_locale_and_currency() -> None:
    for tag in ("en", "de", "fr", "es", "ar", "de-DE", "ar-SA", "ar-AE", "fr-FR", "es-ES"):
        assert normalize_locale(tag) == tag

    assert effective_currency(None, "ar-SA") == "SAR"
    assert effective_currency(None, "ar-AE") == "AED"
    assert effective_currency(None, "de") == "EUR"
    assert effective_currency(None, "fr") == "EUR"
    assert effective_currency(None, "es") == "EUR"
    assert effective_currency(None, "de-DE") == "EUR"
    assert effective_currency(None, "fr-FR") == "EUR"
    assert effective_currency(None, "es-ES") == "EUR"
    # Ambiguous countryless "ar" is omitted from LANGUAGE_CURRENCY and falls back to USD cleanly.
    assert "ar" not in LANGUAGE_CURRENCY
    assert effective_currency(None, "ar") == "USD"
    assert effective_currency("SAR", "ar") == "SAR"


def test_settings_locale_roundtrip_and_validation(client: Any, db: Any, user: Any) -> None:
    expected_currencies = {
        "de": "EUR",
        "fr": "EUR",
        "es": "EUR",
        "ar": "USD",
        "en": "USD",
    }
    for loc, expected_ccy in expected_currencies.items():
        r_patch = client.patch("/api/v1/settings", json={"locale": loc}, headers=HEADERS)
        assert r_patch.status_code == 200, r_patch.text
        patched = r_patch.json()
        assert patched["locale"] == loc
        assert patched["currency"] == expected_ccy

        r_get = client.get("/api/v1/settings", headers=HEADERS)
        assert r_get.status_code == 200, r_get.text
        fetched = r_get.json()
        assert fetched["locale"] == loc
        assert fetched["currency"] == expected_ccy

    bad = client.patch("/api/v1/settings", json={"locale": "english_invalid"}, headers=HEADERS)
    assert bad.status_code == 422, bad.text


def test_multilingual_jobs_listing_and_detail_language_metadata(
    client: Any, db: Any, user: Any
) -> None:
    de_desc = (
        "Wir suchen einen erfahrenen Softwareentwickler für verteilte Systeme "
        "mit Python, PostgreSQL und großer Qualitätssicherung in München."
    )
    ar_desc = (
        "نبحث عن مهندسة برمجيات متخصصة في بايثون وقواعد البيانات لبناء خدمات "
        "سحابية موثوقة في الرياض."
    )
    assert detect_language(de_desc) == "de"
    assert detect_language(ar_desc) == "ar"

    job_de = make_job(
        db,
        title="Softwareentwickler Python",
        company="AlpenCloud GmbH",
        location="München, DE",
        salary_currency="EUR",
        description=de_desc,
        language="de",
    )
    job_ar = make_job(
        db,
        title="مهندسة برمجيات بايثون",
        company="شركة السحابة",
        location="الرياض",
        salary_currency="SAR",
        description=ar_desc,
        language="ar",
    )

    r_all = client.get("/api/v1/jobs", headers=HEADERS)
    assert r_all.status_code == 200, r_all.text
    items_by_id = {item["id"]: item for item in r_all.json()["items"]}
    assert items_by_id[job_de.id]["language"] == "de"
    assert items_by_id[job_ar.id]["language"] == "ar"

    r_de_filter = client.get("/api/v1/jobs", params={"language": "de"}, headers=HEADERS)
    assert r_de_filter.status_code == 200, r_de_filter.text
    assert [item["id"] for item in r_de_filter.json()["items"]] == [job_de.id]

    r_ar_filter = client.get("/api/v1/jobs", params={"language": "ar"}, headers=HEADERS)
    assert r_ar_filter.status_code == 200, r_ar_filter.text
    assert [item["id"] for item in r_ar_filter.json()["items"]] == [job_ar.id]

    for job_id, expected_lang in ((job_de.id, "de"), (job_ar.id, "ar")):
        r_detail = client.get(f"/api/v1/jobs/{job_id}", headers=HEADERS)
        assert r_detail.status_code == 200, r_detail.text
        detail = r_detail.json()
        assert detail["language"] == expected_lang
        assert isinstance(detail["matchScore"], int)
        assert isinstance(detail["matchBreakdown"], dict)


def test_multilingual_tailoring_and_document_export_end_to_end(
    client: Any,
    db: Any,
    user: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    try:
        profile = get_or_create_active_profile(db, user.id)
        master = make_master_resume(db, user, approved=True)
        master.profile_id = profile.id
        master.content = {
            "name": "سارة المنصور",
            "headline": "Backend Software Engineer",
            "email": "sara.mansour@example.com",
            "skills": ["python", "react", "sql", "postgresql"],
            "experience": [
                {
                    "role": "Senior Software Engineer",
                    "company": "Acme Cloud",
                    "dates": "2022 - 2026",
                    "bullets": ["Built reliable Python and PostgreSQL APIs."],
                }
            ],
        }
        db.commit()

        job_de = make_job(
            db,
            title="Senior Python Entwickler",
            company="BerlinTech GmbH",
            location="Berlin, DE",
            salary_currency="EUR",
            description="Wir suchen einen Python und SQL Entwickler für skalierbare Backend-Systeme.",
            language="de",
        )
        job_ar = make_job(
            db,
            title="مهندسة برمجيات أولى",
            company="تقنية المستقبل",
            location="الرياض",
            salary_currency="SAR",
            description="نبحث عن مطورة Python و SQL لبناء منصات عالية الاعتمادية.",
            language="ar",
        )

        for job, expected_lang in ((job_de, "de"), (job_ar, "ar")):
            r_res = client.post(
                f"/api/v1/jobs/{job.id}/tailor-resume",
                json={"languageMode": "job"},
                headers=HEADERS,
            )
            assert r_res.status_code == 201, r_res.text
            res_body = r_res.json()
            assert res_body["kind"] == "tailored"
            assert res_body["language"] == expected_lang
            assert isinstance(res_body["atsAfter"], int) and res_body["atsAfter"] >= 55
            assert res_body["groundingReport"]["grounded"] is True
            assert db.query(Resume).filter(Resume.id == res_body["id"]).first() is not None

            r_cov = client.post(
                f"/api/v1/jobs/{job.id}/tailor-cover-letter",
                json={"languageMode": "job"},
                headers=HEADERS,
            )
            assert r_cov.status_code == 201, r_cov.text
            cov_body = r_cov.json()
            assert cov_body["kind"] == "tailored"
            assert cov_body["language"] == expected_lang
            assert db.query(CoverLetter).filter(CoverLetter.id == cov_body["id"]).first() is not None

            for doc_id, expected_suffix in (
                (res_body["id"], "_Resume"),
                (cov_body["id"], "_Cover_Letter"),
            ):
                r_pdf = client.get(
                    f"/api/v1/documents/{doc_id}/export?format=pdf", headers=HEADERS
                )
                assert r_pdf.status_code == 200, r_pdf.text
                assert r_pdf.headers["content-type"].startswith("application/pdf")
                assert r_pdf.headers["content-disposition"].startswith("attachment; filename=")
                assert f'{expected_suffix}.pdf"' in r_pdf.headers["content-disposition"]
                assert r_pdf.content.startswith(b"%PDF-")
                assert len(r_pdf.content) > 5 * 1024

                r_docx = client.get(
                    f"/api/v1/documents/{doc_id}/export?format=docx", headers=HEADERS
                )
                assert r_docx.status_code == 200, r_docx.text
                assert (
                    r_docx.headers["content-type"]
                    == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                )
                assert r_docx.headers["content-disposition"].startswith("attachment; filename=")
                assert f'{expected_suffix}.docx"' in r_docx.headers["content-disposition"]
                assert r_docx.content.startswith(b"PK")
                assert len(r_docx.content) > 5 * 1024
                with zipfile.ZipFile(io.BytesIO(r_docx.content)) as zf:
                    doc_xml = zf.read("word/document.xml").decode("utf-8")
                    assert "سارة المنصور" in doc_xml
    finally:
        reset_artifact_storage()


@pytest.mark.parametrize(
    ("lang", "name", "markers"),
    [
        (
            "en",
            "Jordan Taylor",
            ["Distributed systems reliability", "Reduced p95 latency by 35%"],
        ),
        (
            "de",
            "Max Müller",
            ["ä", "ö", "ü", "ß", "Größe und Qualität", "Straße in München"],
        ),
        (
            "fr",
            "Chloé Lefèvre",
            ["é", "è", "ê", "à", "ç", "œ", "œuvre logicielle", "ingénieure expérimentée"],
        ),
        (
            "es",
            "Sofía Núñez",
            ["ñ", "á", "é", "í", "ó", "ú", "¿", "¡", "¿Cómo escalar?", "¡Con arquitectura limpia!"],
        ),
        (
            "ar",
            "سارة المنصور",
            ["سارة المنصور — مهندسة برمجيات", "تطوير واجهات برمجة التطبيقات", "تحسين موثوقية الخدمات"],
        ),
    ],
)
def test_doc_export_multilingual_pdf_and_docx_preservation(
    lang: str, name: str, markers: list[str]
) -> None:
    joined = " | ".join(markers)
    resume_md = (
        f"# {name}\n"
        f"**{markers[0]}**\n"
        f"{lang}@example.com | +1-555-0100\n\n"
        "## SUMMARY\n"
        f"{joined}\n\n"
        "## EXPERIENCE\n"
        f"**Lead Engineer — Global Corp | 2022 - 2026**\n"
        + "\n".join(f"* {m}" for m in markers)
        + "\n"
    )
    cover_md = (
        f"{name}\n"
        f"{lang}@example.com\n\n"
        "Dear Hiring Team,\n\n"
        f"{joined}\n"
        + "\n".join(f"* {m}" for m in markers)
        + f"\n\nSincerely,\n{name}\n"
    )

    resume_pdf = export_resume_pdf_bytes(resume_md)
    cover_pdf = export_cover_pdf_bytes(cover_md)
    for pdf_bytes in (resume_pdf, cover_pdf):
        assert pdf_bytes.startswith(b"%PDF-")
        assert len(pdf_bytes) > 5 * 1024
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) >= 1
        if lang == "ar":
            # Visual RTL layout reverses glyph order in pdfminer; pypdf preserves
            # logical character order per Arabic word token (stripping kerning gaps).
            extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
            assert extracted.strip()
            ar_extracted = "".join(ch for ch in extracted if "\u0600" <= ch <= "\u06ff")
            for phrase in [name, *markers]:
                for word in phrase.split():
                    ar_word = "".join(ch for ch in word if "\u0600" <= ch <= "\u06ff")
                    if len(ar_word) >= 2:
                        assert ar_word in ar_extracted, (word, ar_extracted)
                        if ar_word != ar_word[::-1]:
                            assert ar_word[::-1] not in ar_extracted
        else:
            extracted = pdf_extract_text(io.BytesIO(pdf_bytes))
            assert extracted.strip()
            assert name in extracted
            for marker in markers:
                assert marker in extracted

    resume_docx = export_resume_docx_bytes(resume_md)
    cover_docx = export_cover_docx_bytes(cover_md)
    for docx_bytes in (resume_docx, cover_docx):
        assert docx_bytes.startswith(b"PK")
        assert len(docx_bytes) > 5 * 1024
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            xml_text = zf.read("word/document.xml").decode("utf-8")
            assert name in xml_text
            for marker in markers:
                assert marker in xml_text

"""Resume document parser (.txt, .md, .pdf, .docx) -> normalized V3 Resume.content.

Re-exports the core-owned parser from ``src.services.resume_parser`` so both
``plugins/resume`` and ``routers/profiles`` share one implementation without
cross-layer imports.
"""
from __future__ import annotations

from ....core.resume_parser import (
    _BULLET_PREFIX_RE,
    _EMAIL_RE,
    _PHONE_RE,
    _SECTION_ALIASES,
    _YEAR_RE,
    SUPPORTED_UPLOAD_FORMATS,
    _detect_extension,
    _extract_docx,
    _extract_pdf,
    _extract_txt,
    _normalize_text,
    _parse_certifications,
    _parse_education,
    _parse_experience,
    _parse_header,
    _parse_languages,
    _parse_projects,
    _parse_skills,
    _split_sections,
    _strip_md_decor,
    parse_resume_bytes,
)

__all__ = [
    "SUPPORTED_UPLOAD_FORMATS",
    "_BULLET_PREFIX_RE",
    "_EMAIL_RE",
    "_PHONE_RE",
    "_SECTION_ALIASES",
    "_YEAR_RE",
    "_detect_extension",
    "_extract_docx",
    "_extract_pdf",
    "_extract_txt",
    "_normalize_text",
    "_parse_certifications",
    "_parse_education",
    "_parse_experience",
    "_parse_header",
    "_parse_languages",
    "_parse_projects",
    "_parse_skills",
    "_split_sections",
    "_strip_md_decor",
    "parse_resume_bytes",
]

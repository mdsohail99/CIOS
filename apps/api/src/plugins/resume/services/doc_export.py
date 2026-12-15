"""Document export & artifact caching (V2 typography & layout parity).

Resume: Times New Roman (DOCX) / LiberationSerif TTF (PDF), varied element sizes
        (20pt name, 11.5pt title, 11pt job_title, 10.5pt section/bullet/body, 9.5pt contact/date).
Cover letter: Times New Roman / LiberationSerif (14pt name, 10pt contact, 11pt body/salutation/closing).
Both: US Letter (215.9mm x 279.4mm / 8.5in x 11in), 11.9mm (0.47in) L/R, 6.6mm (0.26in) T/B.
"""
from __future__ import annotations

import io
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from fpdf import FPDF
from sqlalchemy.orm import Session

from ....core.observability import get_logger
from ....core.storage import get_artifact_storage, user_artifact_prefix
from ....models.models import CoverLetter, Profile, Resume, User
from .document_quality import SIGNOFF_PHRASES

log = get_logger(__name__)

# ── Shared V2 constants (exact parity with C:\Dev\CIOS\core\doc_export.py) ────

FONT = "Times New Roman"
FONT_PDF = "Times"
FONT_PDF_UNICODE = "LiberationSerif"
_FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
_FONT_REGULAR = _FONT_DIR / "LiberationSerif-Regular.ttf"
_FONT_BOLD = _FONT_DIR / "LiberationSerif-Bold.ttf"

PAGE_W = 215.9  # 8.5in in mm (612pt)
PAGE_H = 279.4  # 11in in mm (792pt)
MARGIN_LR = 11.9  # 0.47in in mm (~33.7pt)
MARGIN_TB = 6.6  # 0.26in in mm (~18.7pt)
CONTENT_W = PAGE_W - 2 * MARGIN_LR  # 192.1mm

RESUME_FONTS: dict[str, dict[str, Any]] = {
    "name": {"size": 20, "bold": True},
    "title": {"size": 11.5, "bold": True},
    "contact": {"size": 9.5, "bold": False},
    "section": {"size": 10.5, "bold": True},
    "job_title": {"size": 11, "bold": True},
    "location_date": {"size": 9.5, "bold": False},
    "bullet": {"size": 10.5, "bold": False},
    "edu_degree": {"size": 10.5, "bold": True},
    "edu_detail": {"size": 10.5, "bold": False},
    "skill_cat": {"size": 10.5, "bold": True},
    "skill_val": {"size": 10.5, "bold": False},
    "body": {"size": 10.5, "bold": False},
}

COVER_FONTS: dict[str, dict[str, Any]] = {
    "name": {"size": 14, "bold": True},
    "contact": {"size": 10, "bold": False},
    "salutation": {"size": 11, "bold": False},
    "body": {"size": 11, "bold": False},
    "closing": {"size": 11, "bold": False},
    "sign_name": {"size": 11, "bold": True},
}

_MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

_CLOSING_ALT = "|".join(
    re.escape(p)
    for p in (
        *SIGNOFF_PHRASES,
        "yours faithfully",
        "respectfully yours",
        "best wishes",
        "with thanks",
        "best",
        "thank you",
    )
)
_COVER_CLOSING_RE = re.compile(
    rf"^(?:{_CLOSING_ALT})[,!.]?\s*$",
    re.IGNORECASE,
)
_COVER_SALUTATION_RE = re.compile(
    r"^(?:dear|hello|hi|to whom it may concern|sehr geehrte|madame|monsieur|estimad[oa]|تحية طيبة)\b",
    re.IGNORECASE,
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_BARE_URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s|]+|(?:linkedin\.com|github\.com)/[^\s|]+",
    re.IGNORECASE,
)

_FALLBACK_FONT_CANDIDATES = (
    ("WinArial", Path(r"C:\Windows\Fonts\arial.ttf")),
    ("WinCJK", Path(r"C:\Windows\Fonts\msgothic.ttc")),
    ("LinuxSans", Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")),
    ("LinuxCJK", Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")),
)
_BUNDLED_FALLBACK_FONTS: tuple[tuple[str, Path, Path], ...] = (
    (
        "NotoSansArabic",
        _FONT_DIR / "NotoSansArabic-Regular.ttf",
        _FONT_DIR / "NotoSansArabic-Bold.ttf",
    ),
)
_RTL_CHAR_RE = re.compile(r"[\u0590-\u08FF]")


def _has_rtl(text: str) -> bool:
    return bool(_RTL_CHAR_RE.search(text or ""))


# ── Font & Unicode helpers ────────────────────────────────────────────────────


def _xml_safe_text(text: str) -> str:
    """Strip XML-illegal ASCII control chars while preserving Unicode and newlines/tabs."""
    return "".join(ch for ch in unicodedata.normalize("NFC", text) if ord(ch) >= 32 or ch in "\n\r\t")


@lru_cache(maxsize=1)
def _font_codepoints() -> frozenset[int] | None:
    """Intersection of LiberationSerif Regular & Bold cmaps (None when fonts unavailable)."""
    if not (_FONT_REGULAR.is_file() and _FONT_BOLD.is_file()):
        return None
    try:
        from fontTools.ttLib import TTFont

        with TTFont(str(_FONT_REGULAR)) as regular, TTFont(str(_FONT_BOLD)) as bold:
            reg_cmap = regular.getBestCmap() or {}
            bold_cmap = bold.getBestCmap() or {}
            return frozenset(reg_cmap) & frozenset(bold_cmap)
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        log.warning("bundled_font_cmap_unreadable", error=str(exc))
        return None


@lru_cache(maxsize=1)
def _available_fallback_fonts() -> tuple[tuple[str, Path, Path, frozenset[int]], ...]:
    found: list[tuple[str, Path, Path, frozenset[int]]] = []
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return ()
    for family, reg_path, bold_path in _BUNDLED_FALLBACK_FONTS:
        if not reg_path.is_file():
            continue
        effective_bold = bold_path if bold_path.is_file() else reg_path
        try:
            with TTFont(str(reg_path)) as ttf:
                cmap = ttf.getBestCmap()
                if cmap:
                    found.append((family, reg_path, effective_bold, frozenset(cmap)))
        except (OSError, ValueError, RuntimeError) as exc:
            log.debug("bundled_fallback_font_skipped", family=family, error=str(exc))
    for family, path in _FALLBACK_FONT_CANDIDATES:
        if not path.is_file():
            continue
        try:
            if path.suffix.lower() == ".ttc":
                ttf = TTFont(str(path), fontNumber=0)
            else:
                ttf = TTFont(str(path))
            with ttf:
                cmap = ttf.getBestCmap()
                if cmap:
                    found.append((family, path, path, frozenset(cmap)))
        except (OSError, ValueError, RuntimeError) as exc:
            log.debug("fallback_font_skipped", family=family, error=str(exc))
    return tuple(found)


@lru_cache(maxsize=1)
def _fallback_codepoints() -> frozenset[int]:
    union: set[int] = set()
    for _, _, _, cmap in _available_fallback_fonts():
        union |= cmap
    return frozenset(union)


def _sanitize_for_pdf(text: str) -> str:
    """Normalize Unicode & drop only glyphs unsupported across registered PDF fonts."""
    normalized = unicodedata.normalize("NFC", text)
    normalized = (
        normalized.replace("\x00", "")
        .replace("\u00a0", " ")
        .replace("\u202f", " ")
        .replace("\u2009", " ")
        .replace("\u200b", "")
    )
    normalized = "".join(ch for ch in normalized if ord(ch) >= 32 or ch in "\n\r\t")
    primary = _font_codepoints()
    if primary is None:
        normalized = normalized.replace("\u2014", "--").replace("\u2013", "-")
        normalized = normalized.replace("\u2018", "'").replace("\u2019", "'")
        normalized = normalized.replace("\u201c", '"').replace("\u201d", '"')
        normalized = normalized.replace("\u2026", "...").replace("\u2011", "-")
        normalized = normalized.replace("\u2022", "*")
        return normalized.encode("latin-1", "replace").decode("latin-1")
    allowed = primary | _fallback_codepoints()
    kept = [ch for ch in normalized if ord(ch) in allowed or ch in "\n\r\t"]
    dropped = len(normalized) - len(kept)
    if dropped > 0:
        log.warning("pdf_export_dropped_unsupported_codepoints", count=dropped)
    return "".join(kept)


# ── Markdown parsing & rich inline segments ───────────────────────────────────


def _inline_bold(text: str) -> list[tuple[str, bool]]:
    parts: list[tuple[str, bool]] = []
    for idx, seg in enumerate(text.split("**")):
        if not seg:
            continue
        parts.append((seg, idx % 2 == 1))
    return parts


def _url_target(url: str) -> str:
    if url.lower().startswith(("http://", "https://")):
        return url
    return "https://" + url


def _is_safe_export_url(url: str) -> bool:
    """Allow only http(s) and mailto hyperlinks in exported DOCX/PDF files."""
    low = (url or "").strip().lower()
    if any(ord(ch) < 32 for ch in low):
        return False
    return low.startswith(("http://", "https://", "mailto:"))


def _rich_segments(text: str) -> list[tuple[str, bool, str | None]]:
    tokens: list[tuple[int, int, str, str]] = []
    for m in _MD_LINK_RE.finditer(text):
        tokens.append((m.start(), m.end(), m.group(1), m.group(2)))
    for m in _BARE_URL_RE.finditer(text):
        if any(s <= m.start() < e for s, e, _, _ in tokens):
            continue
        tokens.append((m.start(), m.end(), m.group(0), _url_target(m.group(0))))
    tokens.sort(key=lambda t: t[0])

    segments: list[tuple[str, bool, str | None]] = []
    pos = 0
    for start, end, label, url in tokens:
        if start > pos:
            segments.extend((part, bold, None) for part, bold in _inline_bold(text[pos:start]))
        safe_target = url if _is_safe_export_url(url) else None
        segments.append((label, False, safe_target))
        pos = end
    if pos < len(text):
        segments.extend((part, bold, None) for part, bold in _inline_bold(text[pos:]))
    return segments


def _strip_md_links(text: str) -> str:
    return _MD_LINK_RE.sub(r"\1", text)


def _parse_md_lines(md_text: str) -> list[dict[str, Any]]:
    cleaned = _sanitize_for_pdf(md_text)
    blocks: list[dict[str, Any]] = []
    for line in cleaned.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped == "---":
            blocks.append({"type": "hr"})
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            if re.match(r"^\|[\s\-|]+\|$", stripped):
                continue
            cells = [c.strip() for c in stripped.split("|")[1:-1]]
            if len(cells) >= 2:
                blocks.append(
                    {"type": "table_row", "cat": cells[0].replace("**", "").strip(), "val": cells[1]}
                )
            continue
        if stripped.startswith("# ") and not stripped.startswith("## "):
            blocks.append({"type": "h1", "text": stripped[2:].strip()})
            continue
        if stripped.startswith("## "):
            blocks.append({"type": "h2", "text": stripped[3:].strip().upper()})
            continue
        if stripped.startswith(("* ", "- ", "• ")):
            blocks.append({"type": "bullet", "text": stripped[2:].strip()})
            continue
        if stripped.startswith("**") and "**" in stripped[2:]:
            blocks.append({"type": "bold_line", "text": stripped})
            continue
        blocks.append({"type": "body", "text": stripped})
    return blocks


def _parse_cover_blocks(md_text: str) -> list[dict[str, Any]]:
    cleaned = _sanitize_for_pdf(md_text)
    paragraphs = [p for p in re.split(r"\n\s*\n", cleaned) if p.strip()]
    blocks: list[dict[str, Any]] = []
    after_closing = False

    for idx, para in enumerate(paragraphs):
        lines = [line.strip() for line in para.splitlines() if line.strip()]
        if not lines:
            continue
        if idx == 0 and not _COVER_SALUTATION_RE.match(lines[0]):
            blocks.append({"type": "name", "text": lines[0].lstrip("#").strip()})
            for line in lines[1:]:
                blocks.append({"type": "contact", "text": line})
            continue
        if len(lines) == 1 and _COVER_SALUTATION_RE.match(lines[0]):
            blocks.append({"type": "salutation", "text": lines[0]})
            continue
        if len(lines) == 1 and _COVER_CLOSING_RE.match(lines[0]):
            blocks.append({"type": "closing", "text": lines[0]})
            after_closing = True
            continue
        if after_closing and len(lines) == 1:
            blocks.append({"type": "signature", "text": lines[0]})
            after_closing = False
            continue
        for line in lines:
            blocks.append({"type": "body", "text": line})
    return blocks


# ── V3 Structured JSON -> V2 Markdown Converters ──────────────────────────────


def _resolve_contact_info(
    content: dict[str, Any],
    *,
    profile: Any | None = None,
    user: Any | None = None,
) -> tuple[str, list[str]]:
    name = str(
        content.get("name")
        or content.get("fullName")
        or (getattr(user, "name", None) if user else None)
        or (getattr(profile, "name", None) if profile else None)
        or "Candidate"
    ).strip()
    if not name or name.lower() == "default":
        name = str(getattr(user, "name", None) or "Candidate").strip()

    email = str(content.get("email") or (getattr(user, "email", None) if user else "") or "").strip()
    phone = str(content.get("phone") or (getattr(profile, "phone", None) if profile else "") or "").strip()
    raw_loc = content.get("location")
    if isinstance(raw_loc, list):
        location = ", ".join(str(x).strip() for x in raw_loc if str(x).strip())
    elif isinstance(raw_loc, str):
        location = raw_loc.strip()
    else:
        prof_locs = getattr(profile, "location", None) if profile else None
        location = ", ".join(str(x).strip() for x in (prof_locs or []) if str(x).strip())

    linkedin = str(
        content.get("linkedin")
        or content.get("linkedin_url")
        or (getattr(profile, "linkedin_url", None) if profile else "")
        or ""
    ).strip()
    portfolio = str(
        content.get("portfolio")
        or content.get("portfolio_url")
        or content.get("github")
        or (getattr(profile, "portfolio_url", None) if profile else "")
        or ""
    ).strip()

    contact_parts = [part for part in (email, phone, location, linkedin, portfolio) if part]
    return name, contact_parts


def _resume_content_to_markdown(
    content: dict[str, Any] | str,
    *,
    profile: Any | None = None,
    user: Any | None = None,
) -> str:
    if isinstance(content, str):
        return content
    md_override = content.get("markdown")
    if isinstance(md_override, str) and md_override.strip():
        return md_override

    name, contact_parts = _resolve_contact_info(content, profile=profile, user=user)
    lines: list[str] = [f"# {name}"]

    headline = str(content.get("headline") or content.get("title") or "").strip()
    if headline:
        lines.append(f"**{headline}**")
    if contact_parts:
        lines.append(" | ".join(contact_parts))

    summary = str(content.get("summary") or "").strip()
    experience = content.get("experience") or []
    projects = content.get("projects") or []
    skills = content.get("skills")
    education = content.get("education") or []
    certifications = content.get("certifications") or []

    has_structured = bool(summary or experience or projects or skills or education or certifications)
    if not has_structured and isinstance(content.get("raw_text"), str) and content["raw_text"].strip():
        lines.append("## RESUME")
        for raw_line in content["raw_text"].splitlines():
            clean = raw_line.strip()
            if clean:
                lines.append(clean)
        return "\n".join(lines)

    if summary:
        lines.extend(["", "## SUMMARY", summary])

    if isinstance(experience, list) and experience:
        lines.extend(["", "## EXPERIENCE"])
        for item in experience:
            if isinstance(item, str):
                if item.strip():
                    lines.append(f"* {item.strip()}")
                continue
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or item.get("title") or "").strip()
            company = str(item.get("company") or "").strip()
            dates = str(item.get("dates") or "").strip()
            if not dates:
                start = str(item.get("start") or "").strip()
                end = str(item.get("end") or "").strip()
                if start and end:
                    dates = f"{start} - {end}"
                elif start:
                    dates = f"{start} - Present"
            location = str(item.get("location") or "").strip()

            header_bits = [bit for bit in (role, company) if bit]
            header = " — ".join(header_bits) if header_bits else "Experience"
            lines.append(f"**{header}**")
            meta_bits = [bit for bit in (location, dates) if bit]
            if meta_bits:
                lines.append(" | ".join(meta_bits))

            bullets = item.get("bullets") or item.get("highlights") or []
            if isinstance(bullets, list) and bullets:
                for bullet in bullets:
                    b = str(bullet).strip()
                    if b:
                        lines.append(f"* {b}")
            else:
                detail = str(item.get("detail") or item.get("description") or "").strip()
                if detail:
                    for part in detail.splitlines():
                        clean_part = part.strip().lstrip("*•- ").strip()
                        if clean_part:
                            lines.append(f"* {clean_part}")

    if isinstance(projects, list) and projects:
        lines.extend(["", "## PROJECTS"])
        for proj in projects:
            if isinstance(proj, str) and proj.strip():
                lines.append(f"* {proj.strip()}")
            elif isinstance(proj, dict):
                pname = str(proj.get("name") or proj.get("title") or "Project").strip()
                lines.append(f"**{pname}**")
                bullets = proj.get("bullets") or []
                if isinstance(bullets, list) and bullets:
                    for bullet in bullets:
                        if str(bullet).strip():
                            lines.append(f"* {str(bullet).strip()}")
                else:
                    detail = str(proj.get("detail") or proj.get("description") or proj.get("summary") or "").strip()
                    if detail:
                        lines.append(f"* {detail}")

    if skills:
        lines.extend(["", "## TECHNICAL SKILLS"])
        if isinstance(skills, dict):
            for cat, vals in skills.items():
                if isinstance(vals, list):
                    joined = ", ".join(str(v).strip() for v in vals if str(v).strip())
                else:
                    joined = str(vals).strip()
                if cat and joined:
                    lines.append(f"| {str(cat).strip()} | {joined} |")
        elif isinstance(skills, list):
            skill_items = [str(s).strip() for s in skills if str(s).strip()]
            if skill_items:
                lines.append(f"| Core Skills | {', '.join(skill_items)} |")

    if isinstance(education, list) and education:
        lines.extend(["", "## EDUCATION"])
        for edu in education:
            if isinstance(edu, str) and edu.strip():
                lines.append(f"**{edu.strip()}**")
                continue
            if not isinstance(edu, dict):
                continue
            degree = str(edu.get("degree") or edu.get("qualification") or "").strip()
            inst = str(edu.get("institution") or edu.get("school") or "").strip()
            year = str(edu.get("year") or edu.get("dates") or "").strip()
            parts: list[str] = []
            if degree:
                parts.append(f"**{degree}**")
            if inst:
                parts.append(inst)
            line = " — ".join(parts) if parts else "Education"
            if year:
                line = f"{line} ({year})"
            if not degree and not line.startswith("**"):
                line = f"**{line}**"
            lines.append(line)

    if isinstance(certifications, list) and certifications:
        lines.extend(["", "## CERTIFICATIONS"])
        for cert in certifications:
            if isinstance(cert, dict):
                c_name = str(cert.get("name") or cert.get("title") or "").strip()
                c_issuer = str(cert.get("issuer") or "").strip()
                c_year = str(cert.get("year") or "").strip()
                c = " — ".join(p for p in (c_name, c_issuer) if p)
                if c_year:
                    c = f"{c} ({c_year})" if c else c_year
            else:
                c = str(cert).strip()
            if c:
                lines.append(f"* {c}")

    return "\n".join(lines)


def _cover_content_to_markdown(
    content: dict[str, Any] | str,
    *,
    profile: Any | None = None,
    user: Any | None = None,
) -> str:
    if isinstance(content, str):
        return content

    name, contact_parts = _resolve_contact_info(content, profile=profile, user=user)
    greeting = str(content.get("greeting") or "").strip()
    opening = str(content.get("opening") or "").strip()
    body_paras = [str(p).strip() for p in (content.get("bodyParagraphs") or []) if str(p).strip()]
    closing = str(content.get("closing") or "").strip()

    header_lines = [name]
    if contact_parts:
        header_lines.append(" | ".join(contact_parts))
    sections: list[str] = ["\n".join(header_lines)]

    if greeting or opening or body_paras or closing:
        if greeting:
            sections.append(greeting)
        if opening:
            sections.append(opening)
        sections.extend(body_paras)
        if closing:
            closing_lines = [ln.strip() for ln in closing.splitlines() if ln.strip()]
            signoff_idx = next(
                (i for i, ln in enumerate(closing_lines) if _COVER_CLOSING_RE.match(ln)),
                None,
            )
            if signoff_idx is not None:
                pre_lines = closing_lines[:signoff_idx]
                signoff_line = closing_lines[signoff_idx]
                post_lines = closing_lines[signoff_idx + 1 :]
                if pre_lines:
                    sections.append(" ".join(pre_lines))
                sections.append(signoff_line)
                sig = " ".join(post_lines).strip() or name
                sections.append(sig)
            else:
                sections.append(closing)
                if name and not closing_lines[-1].lower().endswith(name.lower()):
                    sections.append(name)
        return "\n\n".join(sections)

    raw_text = str(content.get("text") or "").strip()
    if raw_text:
        first_line = raw_text.splitlines()[0].lstrip("#").strip().lower()
        header_first = header_lines[0].lstrip("#").strip().lower()
        starts_with_header = bool(header_first and first_line == header_first)
        if not starts_with_header and contact_parts and "|" in first_line:
            starts_with_header = any(
                part.strip().lower() in first_line
                for part in contact_parts
                if len(part.strip()) >= 5
            )
        if starts_with_header:
            return raw_text
        return "\n\n".join([sections[0], raw_text])
    return sections[0]


def _safe_filename_stem(name: str) -> str:
    cleaned = str(name or "").replace("\x00", "").strip()
    # HTTP Content-Disposition filename="..." requires latin-1/ASCII; transliterate diacritics
    # and fall back to "Candidate" when the name contains only non-ASCII script (e.g., Arabic).
    cleaned = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", cleaned)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return cleaned or "Candidate"


# ── DOCX Export ───────────────────────────────────────────────────────────────


def _apply_run_font(target: Any, *, size: float, bold: bool | None = None) -> None:
    target.font.name = FONT
    r_pr = target._element.rPr
    if r_pr is not None and r_pr.rFonts is not None:
        r_pr.rFonts.set(qn("w:eastAsia"), FONT)
    target.font.size = Pt(size)
    if bold is not None:
        target.bold = bold


def _set_paragraph_rtl(paragraph: Any) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    if p_pr.find(qn("w:bidi")) is None:
        p_pr.append(OxmlElement("w:bidi"))
    if paragraph.alignment is None:
        paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT


def _apply_run_rtl(run: Any, text: str) -> None:
    if _has_rtl(text):
        r_pr = run._element.get_or_add_rPr()
        if r_pr.find(qn("w:rtl")) is None:
            r_pr.append(OxmlElement("w:rtl"))


def _add_docx_run(paragraph: Any, text: str, spec: dict[str, Any]) -> None:
    safe = _xml_safe_text(text)
    run = paragraph.add_run(safe)
    _apply_run_font(run, size=float(spec["size"]), bold=bool(spec["bold"]))
    _apply_run_rtl(run, safe)


def _add_docx_inline_runs(paragraph: Any, text: str, element: str) -> None:
    spec = RESUME_FONTS[element]
    for part, is_bold in _inline_bold(text):
        safe = _xml_safe_text(part)
        run = paragraph.add_run(safe)
        _apply_run_font(
            run, size=float(spec["size"]), bold=bool(is_bold or spec["bold"])
        )
        _apply_run_rtl(run, safe)


def _add_hyperlink(paragraph: Any, text: str, url: str, size: float, *, bold: bool = False) -> None:
    r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    size_half_points = str(int(size * 2))

    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)

    run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    fonts = OxmlElement("w:rFonts")
    fonts.set(qn("w:ascii"), FONT)
    fonts.set(qn("w:hAnsi"), FONT)
    fonts.set(qn("w:eastAsia"), FONT)
    r_pr.append(fonts)
    if bold:
        r_pr.append(OxmlElement("w:b"))
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "0563C1")
    r_pr.append(color)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    r_pr.append(underline)
    size_el = OxmlElement("w:sz")
    size_el.set(qn("w:val"), size_half_points)
    r_pr.append(size_el)
    safe_text = _xml_safe_text(text)
    if _has_rtl(safe_text):
        r_pr.append(OxmlElement("w:rtl"))
    run.append(r_pr)

    text_element = OxmlElement("w:t")
    text_element.set(qn("xml:space"), "preserve")
    text_element.text = safe_text
    run.append(text_element)

    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def _add_docx_rich_runs(paragraph: Any, text: str, element: str) -> None:
    spec = RESUME_FONTS[element]
    for part, is_bold, url in _rich_segments(text):
        if url:
            _add_hyperlink(paragraph, part, url, float(spec["size"]), bold=bool(is_bold or spec["bold"]))
            continue
        safe = _xml_safe_text(part)
        run = paragraph.add_run(safe)
        _apply_run_font(
            run, size=float(spec["size"]), bold=bool(is_bold or spec["bold"])
        )
        _apply_run_rtl(run, safe)


def _add_bottom_border(paragraph: Any) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "000000")
    borders.append(bottom)
    p_pr.append(borders)


def _configure_docx_page(document: Any, body_size: float) -> None:
    section = document.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(0.26)
    section.bottom_margin = Inches(0.26)
    section.left_margin = Inches(0.47)
    section.right_margin = Inches(0.47)

    normal = document.styles["Normal"]
    normal.font.name = FONT
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    normal.font.size = Pt(body_size)


def export_resume_docx_bytes(md_text: str) -> bytes:
    """Render resume markdown to DOCX bytes with exact V2 fonts and margins."""
    document = Document()
    _configure_docx_page(document, float(RESUME_FONTS["body"]["size"]))

    first_bold_line = True
    contact_written = False
    current_section = ""
    expect_location_date = False

    for block in _parse_md_lines(md_text):
        btype = block["type"]
        if btype == "hr":
            expect_location_date = False
            continue

        paragraph = document.add_paragraph()
        fmt = paragraph.paragraph_format
        if btype == "h1":
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _add_docx_run(paragraph, block["text"], RESUME_FONTS["name"])
            fmt.space_after = Pt(1)
            expect_location_date = False
        elif btype == "h2":
            current_section = block["text"].upper()
            first_bold_line = False
            contact_written = True
            expect_location_date = False
            _add_docx_run(paragraph, block["text"], RESUME_FONTS["section"])
            fmt.space_before = Pt(7.5)
            fmt.space_after = Pt(3.5)
            _add_bottom_border(paragraph)
        elif btype == "bold_line":
            if first_bold_line and not current_section:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                _add_docx_inline_runs(paragraph, block["text"], "title")
                fmt.space_after = Pt(3)
                first_bold_line = False
                expect_location_date = False
            elif "EDUCATION" in current_section:
                _add_docx_inline_runs(paragraph, block["text"], "edu_detail")
                fmt.space_after = Pt(0.2)
                expect_location_date = False
            else:
                _add_docx_inline_runs(paragraph, block["text"], "job_title")
                fmt.space_after = Pt(0.2)
                expect_location_date = "EXPERIENCE" in current_section
        elif btype == "bullet":
            expect_location_date = False
            paragraph.style = document.styles["List Paragraph"]
            fmt.left_indent = Inches(0.18)
            fmt.first_line_indent = Inches(-0.12)
            fmt.space_after = Pt(1)
            _add_docx_rich_runs(paragraph, "* " + block["text"], "bullet")
        elif btype == "table_row":
            expect_location_date = False
            if _has_rtl(block["cat"]) or _has_rtl(block["val"]):
                _add_docx_run(paragraph, block["val"], RESUME_FONTS["skill_val"])
                _add_docx_run(paragraph, "    " + block["cat"], RESUME_FONTS["skill_cat"])
                _set_paragraph_rtl(paragraph)
            else:
                _add_docx_run(paragraph, block["cat"], RESUME_FONTS["skill_cat"])
                _add_docx_run(paragraph, "    " + block["val"], RESUME_FONTS["skill_val"])
            fmt.space_after = Pt(1)
        elif not contact_written and not current_section:
            expect_location_date = False
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _add_docx_rich_runs(paragraph, block["text"], "contact")
            fmt.space_after = Pt(5.5)
            contact_written = True
            first_bold_line = False
        elif expect_location_date:
            expect_location_date = False
            _add_docx_rich_runs(paragraph, block["text"], "location_date")
            fmt.space_after = Pt(1.5)
        else:
            expect_location_date = False
            _add_docx_rich_runs(paragraph, block["text"], "body")
            fmt.space_after = Pt(3)

        if _has_rtl(paragraph.text):
            _set_paragraph_rtl(paragraph)

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def export_cover_docx_bytes(md_text: str) -> bytes:
    """Render cover letter markdown to DOCX bytes with exact V2 fonts and margins."""
    document = Document()
    _configure_docx_page(document, float(COVER_FONTS["body"]["size"]))

    blocks = _parse_cover_blocks(md_text)
    contact_indices = [i for i, b in enumerate(blocks) if b["type"] == "contact"]

    for idx, block in enumerate(blocks):
        paragraph = document.add_paragraph()
        fmt = paragraph.paragraph_format
        fmt.line_spacing = 1.0
        btype = block["type"]

        if btype == "name":
            _add_docx_run(paragraph, block["text"], COVER_FONTS["name"])
            fmt.space_after = Pt(2)
        elif btype == "contact":
            _add_cover_contact_docx_runs(paragraph, block["text"])
            fmt.space_after = Pt(0.5) if contact_indices and idx != contact_indices[-1] else Pt(14)
        elif btype == "salutation":
            _add_docx_run(paragraph, block["text"], COVER_FONTS["salutation"])
            fmt.space_after = Pt(10)
        elif btype == "body":
            for part, is_bold in _inline_bold(_strip_md_links(block["text"])):
                safe = _xml_safe_text(part)
                run = paragraph.add_run(safe)
                _apply_run_font(
                    run, size=float(COVER_FONTS["body"]["size"]), bold=bool(is_bold)
                )
                _apply_run_rtl(run, safe)
            fmt.space_after = Pt(10)
        elif btype == "closing":
            _add_docx_run(paragraph, block["text"], COVER_FONTS["closing"])
            fmt.space_after = Pt(22)
        elif btype == "signature":
            _add_docx_run(paragraph, block["text"], COVER_FONTS["sign_name"])
            fmt.space_after = Pt(0)

        if _has_rtl(paragraph.text):
            _set_paragraph_rtl(paragraph)

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _add_cover_contact_docx_runs(paragraph: Any, text: str) -> None:
    pos = 0
    for match in _MD_LINK_RE.finditer(text):
        if match.start() > pos:
            _add_docx_run(paragraph, text[pos : match.start()], COVER_FONTS["contact"])
        label, url = match.group(1), match.group(2)
        if _is_safe_export_url(url):
            _add_hyperlink(paragraph, label, url, float(COVER_FONTS["contact"]["size"]))
        else:
            _add_docx_run(paragraph, label, COVER_FONTS["contact"])
        pos = match.end()
    if pos < len(text):
        _add_docx_run(paragraph, text[pos:], COVER_FONTS["contact"])


# ── PDF Export (fpdf2 + bundled LiberationSerif Unicode TTF) ──────────────────


class _ResumePDF(FPDF):
    """Custom FPDF renderer matching V2 page geometry and font metrics."""

    def __init__(self, font_specs: dict[str, dict[str, Any]]) -> None:
        super().__init__(format=(PAGE_W, PAGE_H), unit="mm")
        self.font_specs = font_specs
        self._font_family = FONT_PDF
        if _font_codepoints() is not None:
            self.add_font(FONT_PDF_UNICODE, "", str(_FONT_REGULAR))
            self.add_font(FONT_PDF_UNICODE, "B", str(_FONT_BOLD))
            self._font_family = FONT_PDF_UNICODE
        self.set_margins(MARGIN_LR, MARGIN_TB, MARGIN_LR)
        self.set_auto_page_break(auto=False)
        self.add_page()
        self.set_y(MARGIN_TB)

    def _set_font(self, element: str, override_size: float | None = None) -> None:
        spec = self.font_specs.get(element, self.font_specs["body"])
        size = float(override_size if override_size is not None else spec["size"])
        style = "B" if spec["bold"] else ""
        self.set_font(self._font_family, style, size)

    def _add_hr(self) -> None:
        y = self.get_y() + 2
        self.set_draw_color(150, 150, 150)
        self.set_line_width(0.2)
        self.line(MARGIN_LR, y, PAGE_W - MARGIN_LR, y)
        self.set_y(y + 4)

    def _ensure_fallbacks_for(self, md_text: str) -> None:
        primary = _font_codepoints()
        if primary is not None and any(ord(ch) not in primary and ch not in "\n\r\t" for ch in md_text):
            fallback_ids: list[str] = []
            for family, reg_path, bold_path, _ in _available_fallback_fonts():
                try:
                    self.add_font(family, "", str(reg_path))
                    self.add_font(family, "B", str(bold_path))
                    fallback_ids.append(family)
                except (OSError, ValueError, RuntimeError) as exc:
                    log.debug("pdf_fallback_font_add_skipped", family=family, error=str(exc))
            if fallback_ids:
                self.set_fallback_fonts(fallback_ids)
        if _has_rtl(md_text):
            try:
                self.set_text_shaping(True)
            except Exception as exc:  # noqa: BLE001 — degrade gracefully only if shaping unavailable
                log.warning("pdf_rtl_text_shaping_failed", error=str(exc))

    def _rtl_align(self, text: str) -> str:
        return "R" if _has_rtl(text) else "L"

    def _maybe_new_page(self) -> None:
        if self.get_y() > PAGE_H - MARGIN_TB - 8:
            self.add_page()
            self.set_y(MARGIN_TB)

    def render(self, md_text: str) -> None:
        self._ensure_fallbacks_for(md_text)
        blocks = _parse_md_lines(md_text)
        first_bold_line = True
        contact_written = False
        current_section = ""
        expect_location_date = False
        bullet_glyph = "*"

        for block in blocks:
            btype = block["type"]
            self._maybe_new_page()

            if btype == "h1":
                expect_location_date = False
                self._set_font("name")
                self.cell(CONTENT_W, 6, block["text"], align="C")
                self.ln(6.4)
            elif btype == "h2":
                current_section = block["text"].upper()
                first_bold_line = False
                contact_written = True
                expect_location_date = False
                self.set_y(self.get_y() + 2.6)
                self._set_font("section")
                self.cell(CONTENT_W, 4, current_section, align=self._rtl_align(current_section))
                border_y = self.get_y() + 4.5
                self.line(MARGIN_LR, border_y, PAGE_W - MARGIN_LR, border_y)
                self.set_y(border_y + 1.2)
            elif btype == "bold_line":
                if first_bold_line and not current_section:
                    expect_location_date = False
                    self._set_font("title")
                    self.cell(CONTENT_W, 4.2, block["text"].replace("**", ""), align="C")
                    self.ln(4.5)
                    first_bold_line = False
                elif "EDUCATION" in current_section:
                    expect_location_date = False
                    self.set_x(MARGIN_LR)
                    for part, is_bold in _inline_bold(block["text"]):
                        self.set_font(
                            self._font_family,
                            "B" if is_bold else "",
                            float(self.font_specs["edu_detail"]["size"]),
                        )
                        self.write(4.2, part)
                    self.ln(4.2)
                else:
                    clean_title = block["text"].replace("**", "")
                    self._set_font("job_title")
                    self.multi_cell(CONTENT_W, 4.2, clean_title, align=self._rtl_align(clean_title))
                    expect_location_date = "EXPERIENCE" in current_section
            elif btype == "bullet":
                expect_location_date = False
                self._set_font("bullet")
                bullet_body = _strip_md_links(block["text"])
                if _has_rtl(bullet_body):
                    self.set_x(MARGIN_LR)
                    self.multi_cell(CONTENT_W - 4.5, 4.2, f"{bullet_glyph} {bullet_body}", align="R")
                else:
                    self.set_x(MARGIN_LR + 4.5)
                    self.multi_cell(CONTENT_W - 4.5, 4.2, f"{bullet_glyph} {bullet_body}", align="L")
            elif btype == "table_row":
                expect_location_date = False
                cat_w = 45.0
                row_y = self.get_y()
                if _has_rtl(block["cat"]) or _has_rtl(block["val"]):
                    val_w = CONTENT_W - cat_w
                    self._set_font("skill_val")
                    self.set_xy(MARGIN_LR, row_y)
                    self.multi_cell(val_w, 4.2, block["val"], align="R")
                    after_val_y = self.get_y()
                    self._set_font("skill_cat")
                    self.set_xy(MARGIN_LR + val_w, row_y)
                    self.cell(cat_w, 4.2, block["cat"], align="R")
                    self.set_y(max(after_val_y, row_y + 4.2))
                else:
                    self._set_font("skill_cat")
                    self.set_xy(MARGIN_LR, row_y)
                    self.cell(cat_w, 4.2, block["cat"], align="L")
                    self._set_font("skill_val")
                    self.set_xy(MARGIN_LR + cat_w, row_y)
                    self.multi_cell(CONTENT_W - cat_w, 4.2, block["val"], align="L")
            elif btype == "hr":
                expect_location_date = False
                self._add_hr()
            elif btype == "body":
                if not contact_written and not current_section:
                    expect_location_date = False
                    self._write_centered_contact(block["text"])
                    self.ln(5)
                    contact_written = True
                    first_bold_line = False
                elif expect_location_date:
                    expect_location_date = False
                    clean_meta = _strip_md_links(block["text"])
                    self._set_font("location_date")
                    self.set_x(MARGIN_LR)
                    self.multi_cell(CONTENT_W, 3.8, clean_meta, align=self._rtl_align(clean_meta))
                    self.ln(0.4)
                else:
                    expect_location_date = False
                    clean_body = _strip_md_links(block["text"])
                    self._set_font("body")
                    self.set_x(MARGIN_LR)
                    self.multi_cell(CONTENT_W, 4.2, clean_body, align=self._rtl_align(clean_body))
                    self.ln(0.8)

    def _write_centered_contact(self, text: str) -> None:
        self._set_font("contact")
        segments = _rich_segments(text)
        total = sum(self.get_string_width(seg) for seg, _, _ in segments)
        x = MARGIN_LR + max(0.0, (CONTENT_W - total) / 2.0)
        self.set_x(x)
        for seg, _is_bold, url in segments:
            if url:
                self.write(4, seg, link=url)
            else:
                self.write(4, seg)
        self.set_x(MARGIN_LR)

    def render_cover(self, md_text: str) -> None:
        self._ensure_fallbacks_for(md_text)
        blocks = _parse_cover_blocks(md_text)
        contact_indices = [i for i, b in enumerate(blocks) if b["type"] == "contact"]

        for idx, block in enumerate(blocks):
            btype = block["type"]
            self._maybe_new_page()

            if btype == "name":
                self._set_font("name")
                self.cell(CONTENT_W, 5.9, block["text"], align=self._rtl_align(block["text"]))
                self.ln(6.6)
            elif btype == "contact":
                self._set_font("contact")
                self._write_cover_contact_line(block["text"])
                is_last = not contact_indices or idx == contact_indices[-1]
                self.ln(9.1 if is_last else 4.4)
            elif btype == "salutation":
                self._set_font("salutation")
                self.cell(CONTENT_W, 4.6, block["text"], align=self._rtl_align(block["text"]))
                self.ln(8.1)
            elif btype == "body":
                clean_body = _strip_md_links(block["text"])
                self._set_font("body")
                self.multi_cell(CONTENT_W, 4.6, clean_body, align=self._rtl_align(clean_body))
                self.ln(3.5)
            elif btype == "closing":
                self._set_font("closing")
                self.cell(CONTENT_W, 4.6, block["text"], align=self._rtl_align(block["text"]))
                self.ln(12.4)
            elif btype == "signature":
                self._set_font("sign_name")
                self.cell(CONTENT_W, 4.6, block["text"], align=self._rtl_align(block["text"]))
                self.ln(4.6)

    def _write_cover_contact_line(self, text: str) -> None:
        pos = 0
        for match in _MD_LINK_RE.finditer(text):
            if match.start() > pos:
                self.write(4.2, text[pos : match.start()])
            label, url = match.group(1), match.group(2)
            if _is_safe_export_url(url):
                self.write(4.2, label, link=url)
            else:
                self.write(4.2, label)
            pos = match.end()
        if pos < len(text):
            self.write(4.2, text[pos:])
        self.set_x(MARGIN_LR)


def pdf_page_count(data: bytes) -> int:
    """Count pages in generated PDF bytes without requiring an extra PDF parser dependency."""
    return len(re.findall(rb"/Type\s*/Page(?!s)\b", data or b""))


def export_resume_pdf_with_page_count(md_text: str) -> tuple[bytes, int]:
    """Render resume markdown to US Letter PDF bytes and return ``(bytes, page_count)``."""
    pdf = _ResumePDF(RESUME_FONTS)
    pdf.render(md_text)
    return bytes(pdf.output()), int(pdf.page)


def export_cover_pdf_with_page_count(md_text: str) -> tuple[bytes, int]:
    """Render cover letter markdown to US Letter PDF bytes and return ``(bytes, page_count)``."""
    pdf = _ResumePDF(COVER_FONTS)
    pdf.render_cover(md_text)
    return bytes(pdf.output()), int(pdf.page)


def export_resume_pdf_bytes(md_text: str) -> bytes:
    """Render resume markdown to US Letter PDF bytes using LiberationSerif TTF."""
    data, _pages = export_resume_pdf_with_page_count(md_text)
    return data


def export_cover_pdf_bytes(md_text: str) -> bytes:
    """Render cover letter markdown to US Letter PDF bytes using LiberationSerif TTF."""
    data, _pages = export_cover_pdf_with_page_count(md_text)
    return data


# ── Unified Public Export & ArtifactStorage Integration ───────────────────────


def verify_export_parity(source_markdown: str, exported_bytes: bytes, fmt: str) -> bool:
    """Verify exported PDF/DOCX text shares content-word parity with source Markdown."""
    from .document_quality import export_parity_ok
    from .parser import _extract_docx, _extract_pdf

    try:
        extracted = _extract_docx(exported_bytes) if fmt == "docx" else _extract_pdf(exported_bytes)
    except Exception as exc:  # noqa: BLE001 — non-fatal parity verification fallback
        log.warning("export_parity_extract_failed fmt=%s error=%s", fmt, type(exc).__name__)
        return False
    return export_parity_ok(source_markdown, extracted)


def export_document_bytes(
    doc_kind: str,
    content: dict[str, Any] | str,
    fmt: str,
    *,
    profile: Any | None = None,
    user: Any | None = None,
) -> bytes:
    """Render a Resume or CoverLetter payload into formatted PDF or DOCX bytes."""
    kind_norm = (doc_kind or "").strip().lower()
    fmt_norm = (fmt or "").strip().lower()
    if kind_norm not in {"resume", "cover_letter"}:
        raise ValueError(f"Unsupported doc_kind: {doc_kind!r}")
    if fmt_norm not in _MEDIA_TYPES:
        raise ValueError(f"Unsupported export format: {fmt!r}; expected 'pdf' or 'docx'")

    if kind_norm == "resume":
        md = _resume_content_to_markdown(content, profile=profile, user=user)
        data = export_resume_pdf_bytes(md) if fmt_norm == "pdf" else export_resume_docx_bytes(md)
    else:
        md = _cover_content_to_markdown(content, profile=profile, user=user)
        data = export_cover_pdf_bytes(md) if fmt_norm == "pdf" else export_cover_docx_bytes(md)

    if not verify_export_parity(md, data, fmt_norm):
        log.warning("export_parity_mismatch doc_kind=%s fmt=%s", kind_norm, fmt_norm)
    return data


def get_or_create_document_export(
    db: Session,
    user_id: str,
    doc_kind: str,
    doc_row: Resume | CoverLetter,
    fmt: str,
    *,
    profile: Profile | None = None,
    user: User | None = None,
) -> tuple[bytes, str, str]:
    """Return cached export bytes or generate, store in ArtifactStorage, and persist artifact key."""
    kind_norm = (doc_kind or "").strip().lower()
    fmt_norm = (fmt or "").strip().lower()
    if kind_norm not in {"resume", "cover_letter"}:
        raise ValueError(f"Unsupported doc_kind: {doc_kind!r}")
    if fmt_norm not in _MEDIA_TYPES:
        raise ValueError(f"Unsupported export format: {fmt!r}; expected 'pdf' or 'docx'")

    content = doc_row.content if isinstance(doc_row.content, dict) else {}
    name, _ = _resolve_contact_info(content, profile=profile, user=user)
    stem = _safe_filename_stem(name)
    suffix = "Resume" if kind_norm == "resume" else "Cover_Letter"
    safe_filename = f"{stem}_{suffix}.{fmt_norm}"
    media_type = _MEDIA_TYPES[fmt_norm]

    expected_key = f"{user_artifact_prefix(str(user_id))}documents/{kind_norm}/{doc_row.id}/export.{fmt_norm}"
    key_attr = "pdf_artifact_key" if fmt_norm == "pdf" else "docx_artifact_key"

    storage = get_artifact_storage()
    if getattr(doc_row, key_attr, None) == expected_key:
        cached = storage.get(expected_key)
        if cached is not None:
            return cached, media_type, safe_filename

    data = export_document_bytes(kind_norm, content, fmt_norm, profile=profile, user=user)
    storage.put(expected_key, data, content_type=media_type)
    setattr(doc_row, key_attr, expected_key)
    db.add(doc_row)
    db.commit()
    db.refresh(doc_row)
    return data, media_type, safe_filename

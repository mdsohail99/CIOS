"""Resume document parser (.txt, .md, .pdf, .docx) -> normalized Resume.content & Profile preview.

Core-owned service shared by ``plugins/resume`` (master/custom uploads) and
``routers/profiles`` (``POST /api/v1/profiles/extract-resume``) without violating
sealed-plugin layering.
"""
from __future__ import annotations

import io
import json
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..services.matching import extract_skills_from_text
from .llm import LlmRouterError, PrivacyLockError, complete, resolve_task_route
from .observability import get_logger

log = get_logger(__name__)

SUPPORTED_UPLOAD_FORMATS = frozenset({".txt", ".md", ".pdf", ".docx"})

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{6,}\d)")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[*\-•▪‣◦]|(?:\d+\.))\s+")
_LINKEDIN_RE = re.compile(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9_%\-]+/?", re.IGNORECASE)
_GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)?/?", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s|,)>\]]+", re.IGNORECASE)
_YEARS_EXP_RE = re.compile(r"\b(\d{1,2})\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:experience|exp)\b", re.IGNORECASE)

_SECTION_ALIASES: dict[str, str] = {
    "summary": "summary",
    "professional summary": "summary",
    "executive summary": "summary",
    "profile": "summary",
    "about": "summary",
    "about me": "summary",
    "objective": "summary",
    "career objective": "summary",
    "career summary": "summary",
    "skills": "skills",
    "technical skills": "skills",
    "core skills": "skills",
    "key skills": "skills",
    "competencies": "skills",
    "core competencies": "skills",
    "technologies": "skills",
    "tech stack": "skills",
    "skills & tools": "skills",
    "tools & technologies": "skills",
    "experience": "experience",
    "work experience": "experience",
    "professional experience": "experience",
    "employment": "experience",
    "employment history": "experience",
    "career history": "experience",
    "work history": "experience",
    "education": "education",
    "academic background": "education",
    "education & credentials": "education",
    "qualifications": "education",
    "projects": "projects",
    "personal project": "projects",
    "personal projects": "projects",
    "key projects": "projects",
    "selected projects": "projects",
    "certifications": "certifications",
    "certificates": "certifications",
    "licenses & certifications": "certifications",
    "languages": "languages",
    "spoken languages": "languages",
}


def _normalize_text(raw: str) -> str:
    text = unicodedata.normalize("NFC", raw)
    text = text.replace("\x00", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = (
        text.replace("\u00a0", " ")
        .replace("\u202f", " ")
        .replace("\u2009", " ")
        .replace("\u200b", "")
    )
    cleaned_chars = [ch for ch in text if ord(ch) >= 32 or ch in "\n\t"]
    cleaned = "".join(cleaned_chars)
    lines = [line.rstrip() for line in cleaned.split("\n")]
    out: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1 and out:
                out.append("")
        else:
            blank_run = 0
            out.append(line)
    return "\n".join(out).strip()


def _detect_extension(filename: str) -> str:
    name = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    ext = Path(name).suffix.lower()
    if ext not in SUPPORTED_UPLOAD_FORMATS:
        raise ValueError(
            f"Unsupported resume format {ext or '(none)'!r}; expected one of "
            f"{', '.join(sorted(SUPPORTED_UPLOAD_FORMATS))}"
        )
    return ext


def _extract_txt(data: bytes) -> str:
    if b"\x00" in data:
        raise ValueError("Text resume contains binary NUL bytes")
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("Could not decode text resume as UTF-8")


def _extract_pdf(data: bytes) -> str:
    from pdfminer.high_level import extract_text
    from pdfminer.layout import LAParams
    from pypdf import PdfReader

    try:
        raw = extract_text(io.BytesIO(data), laparams=LAParams())
    except Exception as exc:
        raise ValueError(f"Could not parse PDF resume: {exc}") from exc
    if raw and raw.strip():
        return raw.strip()
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:
        raise ValueError(f"Could not parse PDF resume: {exc}") from exc
    return "\n\n".join(part.strip() for part in pages if part and part.strip())


def _extract_docx(data: bytes) -> str:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ValueError(f"Could not parse DOCX resume: {exc}") from exc

    chunks: list[str] = []
    seen_lines: set[str] = set()
    for para in document.paragraphs:
        txt = para.text.strip()
        if txt:
            chunks.append(txt)
            seen_lines.add(txt)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if not cells:
                continue
            row_txt = " | ".join(dict.fromkeys(cells))
            if row_txt not in seen_lines:
                chunks.append(row_txt)
                seen_lines.add(row_txt)
    return "\n".join(chunks)


def _strip_md_decor(line: str) -> str:
    clean = line.strip()
    clean = re.sub(r"^#{1,6}\s*", "", clean)
    clean = clean.replace("**", "").replace("__", "").strip()
    return clean


def _match_section_heading(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or len(stripped) > 65:
        return None
    if _BULLET_PREFIX_RE.match(stripped):
        return None
    candidate = _strip_md_decor(stripped).rstrip(":-—– ").strip().lower()
    if candidate in _SECTION_ALIASES:
        return _SECTION_ALIASES[candidate]
    return None


def _split_sections(lines: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    header_lines: list[str] = []
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for raw in lines:
        line = raw.strip()
        if not line or re.match(r"^[-_=]{3,}$", line):
            continue
        heading = _match_section_heading(line)
        if heading is not None:
            current = heading
            sections.setdefault(current, [])
            continue
        if current is None:
            header_lines.append(line)
        else:
            sections.setdefault(current, []).append(line)
    return header_lines, sections


def _normalize_url(raw: str) -> str:
    cleaned = raw.strip().rstrip(".,;)")
    if not cleaned:
        return ""
    if cleaned.lower().startswith(("http://", "https://")):
        return cleaned
    return f"https://{cleaned}"


def _extract_location_from_header(header_lines: list[str], name: str, headline: str) -> str:
    """Pull a city/state/country fragment from pipe/bullet-delimited header contact lines."""
    for line in header_lines:
        clean = _strip_md_decor(line)
        if not clean or clean in (name, headline):
            continue
        if "|" in clean or "•" in clean or "·" in clean:
            parts = [p.strip() for p in re.split(r"[|•·]", clean) if p.strip()]
        else:
            parts = [clean]
        for part in parts:
            low = part.lower()
            if (
                _EMAIL_RE.search(part)
                or _PHONE_RE.search(part)
                or "linkedin.com" in low
                or "github.com" in low
                or "http://" in low
                or "https://" in low
                or "www." in low
            ):
                continue
            cand = re.sub(r"^(?:location|based in|address)\s*:\s*", "", part, flags=re.IGNORECASE).strip()
            if not cand or cand.lower() in (name.lower(), headline.lower()):
                continue
            if ("," in cand or re.search(r"\b(?:remote|hybrid|australia|usa|uk|canada|germany|singapore|india|uae|dubai|sydney|melbourne|perth|london|berlin|toronto|nyc|san francisco)\b", low)) and len(cand) <= 80:
                return cand
    return ""


def _parse_header(header_lines: list[str], full_text: str) -> dict[str, str]:
    header_blob = "\n".join(header_lines)
    email_m = _EMAIL_RE.search(full_text)
    phone_m = _PHONE_RE.search(full_text)
    linkedin_m = _LINKEDIN_RE.search(header_blob) or _LINKEDIN_RE.search(full_text)
    github_m = _GITHUB_RE.search(header_blob) or _GITHUB_RE.search(full_text)

    linkedin = _normalize_url(linkedin_m.group(0)) if linkedin_m else ""
    github = _normalize_url(github_m.group(0)) if github_m else ""

    portfolio = ""
    for m in _URL_RE.finditer(header_blob or full_text[:1200]):
        url = _normalize_url(m.group(0))
        low = url.lower()
        if "linkedin.com" in low or "github.com" in low or "mailto:" in low:
            continue
        portfolio = url
        break
    if not portfolio and github:
        portfolio = github

    name = ""
    headline = ""
    for line in header_lines:
        clean = _strip_md_decor(line)
        if not clean:
            continue
        has_contact = bool(
            _EMAIL_RE.search(clean)
            or _PHONE_RE.search(clean)
            or "http://" in clean.lower()
            or "https://" in clean.lower()
            or "linkedin.com" in clean.lower()
            or "github.com" in clean.lower()
            or "|" in clean
        )
        if not name and not has_contact and len(clean) <= 80 and len(clean.split()) <= 6:
            name = clean
            continue
        if name and not headline and not has_contact and len(clean) <= 110 and len(clean.split()) <= 12:
            headline = clean
            break

    location = _extract_location_from_header(header_lines, name, headline)
    return {
        "name": name,
        "headline": headline,
        "email": email_m.group(0) if email_m else "",
        "phone": phone_m.group(0).strip() if phone_m else "",
        "location": location,
        "linkedin": linkedin,
        "github": github,
        "portfolio": portfolio,
    }


def _parse_skills(skill_lines: list[str], full_text: str) -> list[str]:
    candidates: list[str] = []
    for raw in skill_lines:
        line = _strip_md_decor(raw)
        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|") if c.strip()]
            if len(cells) >= 2:
                line = ", ".join(cells[1:])
        elif ":" in line and line.index(":") < 32:
            line = line.split(":", 1)[1]
        elif "    " in line:
            parts = [p.strip() for p in re.split(r"\s{3,}", line) if p.strip()]
            if len(parts) >= 2:
                line = ", ".join(parts[1:])
        line = _BULLET_PREFIX_RE.sub("", line)
        for token in re.split(r"[,;|•·]+", line):
            tok = token.strip().strip(".")
            if 1 <= len(tok) <= 45 and not _YEAR_RE.fullmatch(tok):
                candidates.append(tok)

    candidates.extend(extract_skills_from_text(full_text))

    dedup: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            dedup.append(item)
    return dedup


def _split_role_company_dates(line: str) -> dict[str, Any]:
    clean = _strip_md_decor(line)
    dates = ""
    date_m = re.search(
        r"((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)?\.?\s*(?:19|20)\d{2}\s*"
        r"[-–—to]+\s*(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)?\.?\s*(?:19|20)\d{2}|present|current))",
        clean,
        re.IGNORECASE,
    )
    if date_m:
        dates = date_m.group(1).strip()
        clean = (clean[: date_m.start()] + " " + clean[date_m.end() :]).strip()
    clean = re.sub(r"\(\s*\)|\[\s*\]", " ", clean)
    clean = clean.strip(" |,;—–-").strip()

    role = clean
    company = ""
    location = ""
    for sep in (" — ", " – ", " | ", " at ", " @ ", ", "):
        if sep in clean:
            left, right = clean.split(sep, 1)
            left = left.strip(" |,;—–-")
            right = right.strip(" |,;—–-")
            if left and right:
                role = left
                company = right
                break
    else:
        if " - " in clean:
            left, right = clean.split(" - ", 1)
            left = left.strip(" |,;—–-")
            right = right.strip(" |,;—–-")
            if left and right:
                role = left
                company = right

    # "Northstar Labs (Remote)" -> company "Northstar Labs", location "Remote"
    loc_m = re.fullmatch(r"(.+?)\s*\(([^()]{2,40})\)", company)
    if loc_m:
        company = loc_m.group(1).strip()
        location = loc_m.group(2).strip()

    entry: dict[str, Any] = {"role": role, "company": company, "bullets": []}
    if location:
        entry["location"] = location
    if dates:
        entry["dates"] = dates
    return entry


def _is_date_or_location_only(line: str) -> bool:
    clean = _strip_md_decor(line)
    if len(clean) > 70:
        return False
    return bool(_YEAR_RE.search(clean) and len(clean.split()) <= 8)


def _looks_like_role_header(line: str) -> bool:
    stripped = line.strip()
    if _BULLET_PREFIX_RE.match(stripped):
        return False
    if stripped.startswith("**") and "**" in stripped[2:]:
        return True
    clean = _strip_md_decor(stripped)
    if len(clean) > 110:
        return False
    if any(sep in clean for sep in (" | ", " — ", " – ", " at ")):
        return True
    return bool(_YEAR_RE.search(clean) and len(clean.split()) <= 14)


def _parse_experience(exp_lines: list[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw in exp_lines:
        is_bullet = bool(_BULLET_PREFIX_RE.match(raw))
        clean = _strip_md_decor(_BULLET_PREFIX_RE.sub("", raw)) if is_bullet else raw.strip()
        if not clean:
            continue

        if is_bullet:
            if current is None:
                current = {"role": "", "company": "", "bullets": []}
                entries.append(current)
            current["bullets"].append(clean)
            continue

        if current is not None and not current["bullets"] and _is_date_or_location_only(raw) and not current.get("dates"):
            meta_clean = _strip_md_decor(raw)
            if "|" in meta_clean:
                left, right = [p.strip() for p in meta_clean.split("|", 1)]
                if _YEAR_RE.search(right) and not _YEAR_RE.search(left):
                    current["location"] = left
                    current["dates"] = right
                else:
                    current["dates"] = meta_clean
            else:
                current["dates"] = meta_clean
            continue

        if _looks_like_role_header(raw) or current is None:
            current = _split_role_company_dates(raw)
            entries.append(current)
        else:
            current["bullets"].append(_strip_md_decor(raw))

    for entry in entries:
        bullets = [b for b in entry.get("bullets") or [] if b]
        entry["bullets"] = bullets
        if bullets:
            entry["detail"] = " ".join(bullets)
        dates_str = str(entry.get("dates") or "").strip()
        if dates_str and not entry.get("start"):
            parts = re.split(r"\s*(?:–|—|-|\bto\b)\s*", dates_str, maxsplit=1, flags=re.IGNORECASE)
            entry["start"] = parts[0].strip()
            if len(parts) > 1 and parts[1].strip():
                entry["end"] = parts[1].strip()
    return entries


def _parse_education(edu_lines: list[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for raw in edu_lines:
        clean = _strip_md_decor(_BULLET_PREFIX_RE.sub("", raw))
        if not clean:
            continue
        year_m = _YEAR_RE.search(clean)
        year = year_m.group(0) if year_m else ""
        wo_year = clean
        if year_m:
            wo_year = (clean[: year_m.start()] + clean[year_m.end() :]).strip(" ()|,-—–")
        degree = wo_year
        institution = ""
        for sep in (" — ", " – ", " | ", " - ", ", "):
            if sep in wo_year:
                left, right = wo_year.split(sep, 1)
                if left.strip() and right.strip():
                    degree = left.strip()
                    institution = right.strip(" ()|,-—–")
                    break
        item: dict[str, Any] = {"degree": degree, "qualification": degree, "institution": institution}
        if year:
            item["year"] = year
        entries.append(item)
    return entries


def _parse_projects(proj_lines: list[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw in proj_lines:
        is_bullet = bool(_BULLET_PREFIX_RE.match(raw))
        clean = _strip_md_decor(_BULLET_PREFIX_RE.sub("", raw)) if is_bullet else _strip_md_decor(raw)
        if not clean:
            continue
        if is_bullet:
            if current is None:
                current = {"name": clean[:80], "detail": clean, "bullets": [clean]}
                entries.append(current)
            else:
                current["bullets"].append(clean)
                current["detail"] = " ".join(current["bullets"])
        elif raw.strip().startswith("**") or "|" in clean or " — " in clean or " – " in clean or current is None:
            name_part = re.split(r"\s*(?:\||—|–)\s*", clean, maxsplit=1)[0].strip()
            current = {"name": name_part or clean, "detail": clean, "bullets": []}
            entries.append(current)
        else:
            current["bullets"].append(clean)
            current["detail"] = " ".join(current["bullets"])
    return entries


def _parse_certifications(cert_lines: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in cert_lines:
        clean = _strip_md_decor(_BULLET_PREFIX_RE.sub("", raw))
        if not clean:
            continue
        year = ""
        year_m = re.search(
            r"\s*(?:\(|\||,|—|–|-)?\s*((?:19|20)\d{2})\s*\)?\s*$", clean
        )
        if year_m:
            year = year_m.group(1)
            clean = clean[: year_m.start()].strip(" |,;—–-")
        issuer = ""
        name = clean
        for sep in (" — ", " – ", " | ", " - "):
            if sep in clean:
                left, right = clean.split(sep, 1)
                left = left.strip(" ,;—–-")
                right = right.strip(" ,;—–-")
                if left and right:
                    name, issuer = left, right
                    break
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        entry: dict[str, Any] = {"name": name}
        if issuer:
            entry["issuer"] = issuer
        if year:
            entry["year"] = year
        out.append(entry)
    return out


def _parse_languages(lang_lines: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in lang_lines:
        clean = _strip_md_decor(_BULLET_PREFIX_RE.sub("", raw))
        for tok in re.split(r"[,;|•·]+", clean):
            item = tok.strip()
            if 2 <= len(item) <= 45 and item.lower() not in seen:
                seen.add(item.lower())
                out.append(item)
    return out


def _estimate_experience_years(experience: list[dict[str, Any]], full_text: str) -> int | None:
    now_year = datetime.now(UTC).year
    explicit = [int(m) for m in _YEARS_EXP_RE.findall(full_text or "") if m.isdigit()]
    valid_explicit = [y for y in explicit if 0 <= y <= 45]

    years_seen: list[int] = []
    has_present = False
    for item in experience:
        if not isinstance(item, dict):
            continue
        blob = " ".join(
            str(item.get(k) or "") for k in ("dates", "start", "end")
        )
        if re.search(r"\b(?:present|current|now)\b", blob, re.IGNORECASE):
            has_present = True
        for y_str in _YEAR_RE.findall(blob):
            y = int(y_str)
            if 1970 <= y <= now_year + 1:
                years_seen.append(y)

    if years_seen:
        earliest = min(years_seen)
        latest = now_year if has_present else max(years_seen)
        span = max(0, min(45, latest - earliest))
        if span > 0:
            return span
    if valid_explicit:
        return max(valid_explicit)
    return None


def _infer_seniority(headline: str, experience: list[dict[str, Any]], exp_years: int | None) -> str | None:
    titles = " ".join(
        [headline]
        + [str(e.get("role") or "") for e in experience[:2] if isinstance(e, dict)]
    ).lower()
    if any(k in titles for k in ("principal", "distinguished", "fellow")):
        return "Principal"
    if any(k in titles for k in ("lead", "staff", "architect", "manager", "director", "head")):
        return "Lead"
    if any(k in titles for k in ("senior", "sr.", "sr ")):
        return "Senior"
    if any(k in titles for k in ("junior", "jr.", "intern", "graduate", "entry")):
        return "Entry"
    if exp_years is not None:
        if exp_years >= 10:
            return "Lead"
        if exp_years >= 5:
            return "Senior"
        if exp_years >= 2:
            return "Mid"
        return "Entry"
    return None


def parse_resume_bytes(filename: str, data: bytes) -> dict[str, Any]:
    """Parse uploaded resume bytes (.txt, .md, .pdf, .docx) into V3 Resume.content."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("Resume upload is empty")
    raw_bytes = bytes(data)
    ext = _detect_extension(filename)

    if ext in {".txt", ".md"}:
        extracted = _extract_txt(raw_bytes)
    elif ext == ".pdf":
        extracted = _extract_pdf(raw_bytes)
    elif ext == ".docx":
        extracted = _extract_docx(raw_bytes)
    else:  # pragma: no cover - guarded by _detect_extension
        raise ValueError(f"Unsupported resume format: {ext}")

    normalized = _normalize_text(extracted)
    if not normalized:
        raise ValueError(f"Uploaded {ext} file contained no readable text")

    lines = normalized.split("\n")
    header_lines, sections = _split_sections(lines)
    header = _parse_header(header_lines, normalized)

    summary_lines = [_strip_md_decor(ln) for ln in sections.get("summary", []) if _strip_md_decor(ln)]
    summary = " ".join(summary_lines).strip()
    skills = _parse_skills(sections.get("skills", []), normalized)
    experience = _parse_experience(sections.get("experience", []))
    education = _parse_education(sections.get("education", []))
    projects = _parse_projects(sections.get("projects", []))
    certifications = _parse_certifications(sections.get("certifications", []))
    languages = _parse_languages(sections.get("languages", []))
    exp_years = _estimate_experience_years(experience, normalized)

    content: dict[str, Any] = {
        "name": header["name"],
        "fullName": header["name"],
        "headline": header["headline"],
        "email": header["email"],
        "phone": header["phone"],
        "location": header["location"],
        "linkedin": header["linkedin"],
        "github": header["github"],
        "portfolio": header["portfolio"],
        "summary": summary,
        "skills": skills,
        "experience": experience,
        "education": education,
        "projects": projects,
        "certifications": certifications,
        "languages": languages,
        "experience_years": exp_years,
        "raw_text": normalized,
        "source": "file-upload",
        "filename": Path(filename or f"resume{ext}").name,
        "parsed_format": ext.lstrip("."),
    }
    return content


def _roles_from_parsed(parsed: dict[str, Any]) -> list[str]:
    roles: list[str] = []
    seen: set[str] = set()
    headline = str(parsed.get("headline") or "").strip()
    if headline:
        for seg in re.split(r"\s*(?:\||—|–|/)\s*", headline):
            cand = seg.strip()
            if 2 <= len(cand) <= 60 and cand.lower() not in seen:
                seen.add(cand.lower())
                roles.append(cand)
                if len(roles) >= 3:
                    return roles
    for exp in parsed.get("experience") or []:
        if isinstance(exp, dict):
            role = str(exp.get("role") or "").strip()
            if 2 <= len(role) <= 60 and role.lower() not in seen:
                seen.add(role.lower())
                roles.append(role)
                if len(roles) >= 3:
                    return roles
    return roles


_ALLOWED_REMOTE_PREFS = frozenset({"remote", "hybrid", "onsite", "any"})
_ALLOWED_JOB_TYPES = ("full-time", "part-time", "contract", "casual", "internship")

_WORK_AUTH_PATTERNS: tuple[tuple[re.Pattern[str], str, bool | None], ...] = (
    (re.compile(r"\b(?:work\s+authorization|visa\s+status|right\s+to\s+work|citizenship)\s*[:\-]\s*([^\n|;.]{2,80})", re.IGNORECASE), "", None),
    (re.compile(r"\b(australian\s+citizen|us\s+citizen|u\.s\.\s+citizen|uk\s+citizen|british\s+citizen|canadian\s+citizen|eu\s+citizen)\b", re.IGNORECASE), "", False),
    (re.compile(r"\b(permanent\s+resident|green\s+card\s+holder|full\s+working\s+rights|unrestricted\s+work(?:ing)?\s+rights)\b", re.IGNORECASE), "", False),
)
_NO_SPONSORSHIP_RE = re.compile(
    r"\b(?:no\s+(?:visa\s+)?sponsorship\s+(?:required|needed)|do\s+not\s+require\s+(?:visa\s+)?sponsorship|"
    r"sponsorship\s+not\s+required|authorized\s+to\s+work\s+without\s+sponsorship)\b",
    re.IGNORECASE,
)
_NEEDS_SPONSORSHIP_RE = re.compile(
    r"\b(?:require[sd]?\s+(?:visa\s+)?sponsorship|need[s]?\s+(?:visa\s+)?sponsorship|seeking\s+(?:visa\s+)?sponsorship)\b",
    re.IGNORECASE,
)
_NOTICE_RE = re.compile(
    r"(?:\bnotice\s+period\s*[:\-]\s*([^\n|;.]{2,40})|\b(available\s+immediately|\d+\s*(?:weeks?|months?|days?)\s+notice)\b)",
    re.IGNORECASE,
)
_RELOCATE_NO_RE = re.compile(
    r"\b(?:not\s+(?:open|willing)\s+to\s+relocat(?:e|ion)|no\s+relocation|unable\s+to\s+relocate)\b",
    re.IGNORECASE,
)
_RELOCATE_YES_RE = re.compile(
    r"\b(?:open\s+to\s+relocat(?:e|ion)|willing\s+to\s+relocate)\b",
    re.IGNORECASE,
)
_INDUSTRIES_LINE_RE = re.compile(r"\b(?:industries|domains|sectors)\s*[:\-]\s*([^\n.;]{2,140})", re.IGNORECASE)
_REMOTE_ONLY_RE = re.compile(r"\b(?:remote[- ]only|fully\s+remote|100%\s+remote|open\s+to\s+remote)\b", re.IGNORECASE)
_HYBRID_PREF_RE = re.compile(r"\b(?:hybrid\s+(?:work|role|preferred|only)|prefer(?:s|red)?\s+hybrid)\b", re.IGNORECASE)
_ONSITE_PREF_RE = re.compile(r"\b(?:on-?site\s+(?:only|preferred)|prefer(?:s|red)?\s+on-?site)\b", re.IGNORECASE)


def _flatten_content_text(content: dict[str, Any]) -> str:
    raw = str(content.get("raw_text") or "").strip()
    if raw:
        return raw
    parts: list[str] = []
    for key in ("name", "fullName", "headline", "location", "summary", "email", "phone", "linkedin", "github", "portfolio"):
        val = content.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    for exp in content.get("experience") or []:
        if isinstance(exp, dict):
            parts.append(" ".join(str(exp.get(k) or "") for k in ("role", "title", "company", "dates", "detail")))
            for b in exp.get("bullets") or []:
                parts.append(str(b))
    return "\n".join(p for p in parts if p)


def _extract_explicit_preferences(content: dict[str, Any], text: str) -> dict[str, Any]:
    """Extract extended profile preference fields ONLY when explicitly stated — never invent."""
    industries: list[str] = []
    raw_ind = content.get("industries")
    if isinstance(raw_ind, list):
        industries = [str(x).strip() for x in raw_ind if str(x).strip()][:8]
    elif m_ind := _INDUSTRIES_LINE_RE.search(text):
        industries = [
            tok.strip(" .")
            for tok in re.split(r"[,;|/]+", m_ind.group(1))
            if 2 <= len(tok.strip(" .")) <= 40
        ][:8]

    job_types: list[str] = []
    raw_jt = content.get("jobTypes") or content.get("job_types")
    if isinstance(raw_jt, list):
        for item in raw_jt:
            jt = str(item).strip().lower()
            if jt in _ALLOWED_JOB_TYPES and jt not in job_types:
                job_types.append(jt)
    if not job_types and text:
        low_text = text.lower()
        for jt in _ALLOWED_JOB_TYPES:
            if re.search(rf"\b{re.escape(jt)}\b", low_text):
                job_types.append(jt)

    remote_pref: str | None = None
    raw_rp = str(content.get("remotePreference") or content.get("remote_preference") or "").strip().lower()
    if raw_rp in _ALLOWED_REMOTE_PREFS:
        remote_pref = raw_rp
    elif text:
        if _REMOTE_ONLY_RE.search(text):
            remote_pref = "remote"
        elif _HYBRID_PREF_RE.search(text):
            remote_pref = "hybrid"
        elif _ONSITE_PREF_RE.search(text):
            remote_pref = "onsite"

    work_auth: str | None = str(content.get("workAuthorization") or content.get("work_authorization") or "").strip() or None
    req_spons: bool | None = content.get("requiresSponsorship")
    if not isinstance(req_spons, bool):
        req_spons = content.get("requires_sponsorship") if isinstance(content.get("requires_sponsorship"), bool) else None

    if text:
        if not work_auth:
            for pat, _label, implied_spons in _WORK_AUTH_PATTERNS:
                m_wa = pat.search(text)
                if m_wa:
                    work_auth = m_wa.group(1).strip(" .;,|")[:120]
                    if req_spons is None and implied_spons is not None:
                        req_spons = implied_spons
                    break
        if req_spons is None:
            if _NO_SPONSORSHIP_RE.search(text):
                req_spons = False
            elif _NEEDS_SPONSORSHIP_RE.search(text):
                req_spons = True

    notice_period: str | None = str(content.get("noticePeriod") or content.get("notice_period") or "").strip() or None
    if not notice_period and text:
        m_np = _NOTICE_RE.search(text)
        if m_np:
            notice_period = (m_np.group(1) or m_np.group(2) or "").strip(" .;,|")[:80] or None

    willing_reloc: bool | None = content.get("willingToRelocate")
    if not isinstance(willing_reloc, bool):
        willing_reloc = content.get("willing_to_relocate") if isinstance(content.get("willing_to_relocate"), bool) else None
    if willing_reloc is None and text:
        if _RELOCATE_NO_RE.search(text):
            willing_reloc = False
        elif _RELOCATE_YES_RE.search(text):
            willing_reloc = True

    return {
        "industries": industries,
        "jobTypes": job_types,
        "remotePreference": remote_pref,
        "workAuthorization": work_auth,
        "requiresSponsorship": req_spons,
        "noticePeriod": notice_period,
        "willingToRelocate": willing_reloc,
    }


def extract_profile_fields_from_resume_content(content: dict[str, Any]) -> dict[str, Any]:
    """Deterministically extract profile-fillable fields from a stored Master Resume JSON dict."""
    data = content if isinstance(content, dict) else {}
    full_text = _flatten_content_text(data)

    raw_loc = data.get("location")
    if isinstance(raw_loc, list):
        location_list = [str(x).strip() for x in raw_loc if str(x).strip()]
    elif isinstance(raw_loc, str) and raw_loc.strip():
        location_list = [raw_loc.strip()]
    else:
        location_list = []

    raw_skills = data.get("skills")
    skills: list[str] = []
    if isinstance(raw_skills, list):
        skills = [str(s).strip() for s in raw_skills if str(s).strip()]
    elif isinstance(raw_skills, dict):
        for vals in raw_skills.values():
            if isinstance(vals, list):
                skills.extend(str(v).strip() for v in vals if str(v).strip())
    if not skills and full_text:
        skills = extract_skills_from_text(full_text)

    exp_list = [e for e in (data.get("experience") or []) if isinstance(e, dict)]
    raw_yrs = data.get("experience_years") if "experience_years" in data else data.get("experienceYears")
    exp_years = (
        int(raw_yrs)
        if isinstance(raw_yrs, (int, float)) and not isinstance(raw_yrs, bool)
        else _estimate_experience_years(exp_list, full_text)
    )
    roles = _roles_from_parsed(data)
    seniority = _infer_seniority(str(data.get("headline") or ""), exp_list, exp_years)
    prefs = _extract_explicit_preferences(data, full_text)

    linkedin = str(data.get("linkedin") or data.get("linkedin_url") or data.get("linkedinUrl") or "").strip() or None
    portfolio = (
        str(
            data.get("portfolio")
            or data.get("portfolio_url")
            or data.get("portfolioUrl")
            or data.get("github")
            or ""
        ).strip()
        or None
    )

    return {
        "fullName": str(data.get("fullName") or data.get("name") or "").strip() or None,
        "email": str(data.get("email") or "").strip() or None,
        "phone": str(data.get("phone") or "").strip() or None,
        "location": location_list,
        "linkedinUrl": linkedin,
        "portfolioUrl": portfolio,
        "roles": roles,
        "skills": skills,
        "experienceYears": exp_years,
        "seniority": seniority,
        "summary": str(data.get("summary") or "").strip() or None,
        **prefs,
    }


def _missing_core_profile_fields(extracted: dict[str, Any]) -> list[str]:
    core_map: tuple[tuple[str, str], ...] = (
        ("fullName", "fullName"),
        ("phone", "phone"),
        ("location", "locations"),
        ("roles", "roles"),
        ("industries", "industries"),
        ("jobTypes", "jobTypes"),
        ("remotePreference", "remotePreference"),
        ("experienceYears", "experienceYears"),
        ("salaryMin", "salaryMin"),
        ("workAuthorization", "workAuthorization"),
        ("requiresSponsorship", "requiresSponsorship"),
        ("noticePeriod", "noticePeriod"),
        ("willingToRelocate", "willingToRelocate"),
        ("linkedinUrl", "linkedinUrl"),
        ("portfolioUrl", "portfolioUrl"),
    )
    missing: list[str] = []
    for src_key, profile_key in core_map:
        val = extracted.get(src_key)
        present = (
            (isinstance(val, list) and len(val) > 0)
            or (isinstance(val, str) and bool(val.strip()))
            or isinstance(val, bool)
            or (isinstance(val, int) and not isinstance(val, bool))
        )
        if not present:
            missing.append(profile_key)
    return missing


def extract_profile_preview_from_resume(
    db: Session,
    user: Any,
    filename: str,
    data: bytes,
    *,
    use_llm: bool = True,
    litellm_fn: Any = None,
) -> dict[str, Any]:
    """Parse resume bytes and extract structured profile preview (non-destructive; never mutates Profile)."""
    parsed = parse_resume_bytes(filename, data)
    raw_text = str(parsed.get("raw_text") or "")
    extracted = extract_profile_fields_from_resume_content(parsed)
    skills = list(extracted.get("skills") or [])
    mode = "deterministic"

    if use_llm and raw_text.strip():
        try:
            route = resolve_task_route(db, user, task="tailoring")
        except Exception:  # noqa: BLE001 — degrade gracefully to deterministic parser
            route = {"status": "not_configured", "privacy_locked": False}
        if route.get("status") == "ok" and not route.get("privacy_locked"):
            prompt = (
                "Extract structured candidate profile fields from this resume text.\n"
                "Return ONLY valid JSON with these keys (use null or [] when NOT explicitly stated, NEVER invent):\n"
                '{"fullName": str|null, "email": str|null, "phone": str|null, '
                '"location": [str], "linkedinUrl": str|null, "portfolioUrl": str|null, '
                '"roles": [str], "skills": [str], "experienceYears": int|null, '
                '"seniority": "Entry"|"Mid"|"Senior"|"Lead"|"Principal"|null, "summary": str|null, '
                '"industries": [str], "jobTypes": ["full-time"|"part-time"|"contract"|"casual"|"internship"], '
                '"remotePreference": "remote"|"hybrid"|"onsite"|"any"|null, '
                '"workAuthorization": str|null, "requiresSponsorship": bool|null, '
                '"noticePeriod": str|null, "willingToRelocate": bool|null}\n\n'
                "Rules:\n"
                "- roles: up to 3 target job titles implied by the resume.\n"
                "- skills: COMPLETE list of all distinct technical/professional skills present (do NOT truncate).\n"
                "- Only populate workAuthorization, requiresSponsorship, noticePeriod, willingToRelocate, "
                "remotePreference, industries, and jobTypes if EXPLICITLY stated in the resume; otherwise null/[].\n"
                "- Preserve factual fields strictly from the resume text.\n\n"
                f"Resume text:\n{raw_text[:8000]}"
            )
            pii_values = {
                k: str(v)
                for k, v in (
                    ("NAME", parsed.get("fullName")),
                    ("EMAIL", parsed.get("email")),
                    ("PHONE", parsed.get("phone")),
                )
                if v
            }
            try:
                resp = complete(
                    db,
                    user,
                    task="tailoring",
                    prompt=prompt,
                    temperature=0.1,
                    max_tokens=1800,
                    pii_values=pii_values or None,
                    litellm_fn=litellm_fn,
                )
                raw_out = str(resp.get("content") or "").strip()
                m = re.search(r"\{.*\}", raw_out, re.DOTALL)
                if m:
                    llm_data = json.loads(m.group(0))
                    if isinstance(llm_data, dict):
                        mode = "llm"
                        for str_key in (
                            "fullName", "email", "phone", "linkedinUrl", "portfolioUrl",
                            "seniority", "summary", "workAuthorization", "noticePeriod",
                        ):
                            val = llm_data.get(str_key)
                            if isinstance(val, str) and val.strip():
                                extracted[str_key] = val.strip()
                        if isinstance(llm_data.get("location"), list):
                            locs = [str(x).strip() for x in llm_data["location"] if str(x).strip()]
                            if locs:
                                extracted["location"] = locs
                        elif isinstance(llm_data.get("location"), str) and llm_data["location"].strip():
                            extracted["location"] = [llm_data["location"].strip()]
                        if isinstance(llm_data.get("roles"), list):
                            llm_roles = [str(x).strip() for x in llm_data["roles"] if str(x).strip()][:5]
                            if llm_roles:
                                extracted["roles"] = llm_roles
                        if isinstance(llm_data.get("industries"), list):
                            llm_inds = [str(x).strip() for x in llm_data["industries"] if str(x).strip()][:8]
                            if llm_inds:
                                extracted["industries"] = llm_inds
                        if isinstance(llm_data.get("jobTypes"), list):
                            llm_jts = [
                                str(x).strip().lower()
                                for x in llm_data["jobTypes"]
                                if str(x).strip().lower() in _ALLOWED_JOB_TYPES
                            ]
                            if llm_jts:
                                extracted["jobTypes"] = list(dict.fromkeys(llm_jts))
                        raw_rp = str(llm_data.get("remotePreference") or "").strip().lower()
                        if raw_rp in _ALLOWED_REMOTE_PREFS:
                            extracted["remotePreference"] = raw_rp
                        for bool_key in ("requiresSponsorship", "willingToRelocate"):
                            bval = llm_data.get(bool_key)
                            if isinstance(bval, bool):
                                extracted[bool_key] = bval
                        if isinstance(llm_data.get("skills"), list):
                            merged_skills: list[str] = []
                            seen_s: set[str] = set()
                            for s in [*llm_data["skills"], *skills]:
                                cs = str(s).strip()
                                if cs and cs.lower() not in seen_s:
                                    seen_s.add(cs.lower())
                                    merged_skills.append(cs)
                            if merged_skills:
                                extracted["skills"] = merged_skills
                        raw_yrs = llm_data.get("experienceYears")
                        if isinstance(raw_yrs, (int, float)) and not isinstance(raw_yrs, bool):
                            yrs_int = int(raw_yrs)
                            if 0 <= yrs_int <= 50:
                                extracted["experienceYears"] = yrs_int
            except (PrivacyLockError, LlmRouterError, ValueError, TypeError) as exc:
                log.info("profile_resume_extract_llm_fallback error=%s", type(exc).__name__)

    fields_found = [
        key
        for key, val in extracted.items()
        if (isinstance(val, list) and len(val) > 0)
        or (isinstance(val, str) and bool(val.strip()))
        or isinstance(val, bool)
        or (isinstance(val, int) and not isinstance(val, bool))
    ]
    return {
        "extracted": extracted,
        "resumeContent": parsed,
        "mode": mode,
        "fieldsFound": fields_found,
        "missingFields": _missing_core_profile_fields(extracted),
    }

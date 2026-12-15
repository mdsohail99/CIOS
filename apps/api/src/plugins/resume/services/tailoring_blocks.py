"""Master-document block parsing with stable deterministic IDs and Markdown adapters.

Patches the master's own structural blocks rather than regenerating unanchored
free text, so contact details, employers, dates, and metrics stay grounded.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

RESUME = "resume"
COVER = "cover"

# Resume block types
CANDIDATE_HEADING = "candidate_heading"
CONTACT = "contact"
SECTION_HEADING = "section_heading"
SUMMARY = "summary"
EXPERIENCE_ROLE = "experience_role"
BULLET = "bullet"
EDUCATION = "education"
SKILLS_ROW = "skills_row"
SEPARATOR = "separator"
PARAGRAPH = "paragraph"

# Cover block types
HEADER = "header"
SALUTATION = "salutation"
BODY_PARAGRAPH = "body_paragraph"
CLOSING = "closing"
SIGNOFF = "sign_off"

_H1_RE = re.compile(r"^#\s+\S")
_H2_RE = re.compile(r"^##\s+\S")
_BULLET_RE = re.compile(r"^[*\-+]\s+\S")
_TABLE_RE = re.compile(r"^\|.*\|$")
_BOLD_RE = re.compile(r"^\*\*.+\*\*")
_SALUTATION_RE = re.compile(
    r"^(dear\b|to whom it may concern\b|sehr geehrte\b|hallo\b|madame\b|bonjour\b|estimad[oa]\b|hola\b)",
    re.IGNORECASE,
)
_SIGNOFF_PHRASES = (
    "kind regards", "best regards", "warm regards", "sincerely", "yours truly",
    "yours sincerely", "regards", "respectfully", "thank you for your consideration",
    "mit freundlichen grüßen", "mit freundlichen grüssen", "freundliche grüße",
    "cordialement", "bien cordialement", "atentamente", "un saludo",
)


def _is_separator(line: str) -> bool:
    s = line.strip()
    return len(s) >= 3 and set(s) <= {"-"}


def _is_structural_resume(line: str) -> bool:
    s = line.strip()
    return bool(
        _H1_RE.match(s)
        or _H2_RE.match(s)
        or _BULLET_RE.match(s)
        or _TABLE_RE.match(s)
        or _BOLD_RE.match(s)
        or _is_separator(s)
    )


@dataclass(frozen=True)
class Block:
    block_id: str
    document_type: str
    block_type: str
    order: int
    text: str
    source_hash: str
    gap_before: int = 0

    @staticmethod
    def make(document_type: str, block_type: str, order: int, text: str, gap_before: int) -> Block:
        return Block(
            block_id=f"{document_type}.{block_type}.{order}",
            document_type=document_type,
            block_type=block_type,
            order=order,
            text=text,
            source_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            gap_before=gap_before,
        )


def reconstruct_markdown(blocks: list[Block]) -> str:
    """Rebuild Markdown from blocks once, preserving blank-line gaps."""
    out: list[str] = []
    for b in blocks:
        for _ in range(b.gap_before):
            out.append("")
        out.extend(b.text.split("\n"))
    return "\n".join(out)


def _resume_section_type(section: str | None) -> str:
    if section is None:
        return CONTACT
    if any(k in section for k in ("summary", "profile", "objective", "profil", "zusammenfassung")):
        return SUMMARY
    if any(k in section for k in ("education", "ausbildung", "formation")):
        return EDUCATION
    return PARAGRAPH


def parse_resume_blocks(markdown: str) -> list[Block]:
    """Parse a master resume Markdown string into ordered deterministic blocks."""
    lines = (markdown or "").split("\n")
    blocks: list[Block] = []
    gap = 0
    section: str | None = None
    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            gap += 1
            i += 1
            continue

        if _H1_RE.match(stripped) and not _H2_RE.match(stripped):
            btype, consume = CANDIDATE_HEADING, 1
        elif _H2_RE.match(stripped):
            btype, consume = SECTION_HEADING, 1
            section = stripped.lstrip("#").strip().lower()
        elif _is_separator(stripped):
            btype, consume = SEPARATOR, 1
        elif _BULLET_RE.match(stripped):
            btype, consume = BULLET, 1
        elif _TABLE_RE.match(stripped):
            btype, consume = SKILLS_ROW, 1
        elif _BOLD_RE.match(stripped):
            btype, consume = EXPERIENCE_ROLE, 1
        else:
            j = i
            while j < len(lines) and lines[j].strip() and not _is_structural_resume(lines[j]):
                j += 1
            consume = max(1, j - i)
            btype = _resume_section_type(section)

        text = "\n".join(lines[i:i + consume])
        blocks.append(Block.make(RESUME, btype, len(blocks), text, gap))
        gap = 0
        i += consume
    return blocks


def _is_signoff(line: str) -> bool:
    low = line.strip().rstrip(",").lower()
    return any(low == p or low.startswith(p) for p in _SIGNOFF_PHRASES)


def _reindex(blocks: list[Block]) -> list[Block]:
    return [Block.make(b.document_type, b.block_type, order, b.text, b.gap_before) for order, b in enumerate(blocks)]


def parse_cover_blocks(markdown: str) -> list[Block]:
    """Parse a cover letter into header/salutation/body/closing/sign-off."""
    lines = (markdown or "").split("\n")
    runs: list[tuple[int, list[str]]] = []
    gap = 0
    buf: list[str] = []
    for line in lines:
        if line.strip():
            buf.append(line)
        else:
            if buf:
                runs.append((gap, buf))
                buf = []
                gap = 0
            gap += 1
    if buf:
        runs.append((gap, buf))

    salutation_idx = next((k for k, (_, r) in enumerate(runs) if _SALUTATION_RE.match(r[0].strip())), None)
    signoff_idx = next((k for k, (_, r) in enumerate(runs) if _is_signoff(r[0])), None)

    blocks: list[Block] = []
    body_runs: list[tuple[int, list[str]]] = []
    signoff_runs: list[tuple[int, list[str]]] = []
    for k, (g, r) in enumerate(runs):
        text = "\n".join(r)
        if salutation_idx is not None and k == salutation_idx:
            blocks.append(Block.make(COVER, SALUTATION, len(blocks), text, g))
        elif signoff_idx is not None and k >= signoff_idx:
            signoff_runs.append((g, r))
        elif salutation_idx is not None and k < salutation_idx:
            blocks.append(Block.make(COVER, HEADER, len(blocks), text, g))
        else:
            body_runs.append((g, r))

    for idx, (g, r) in enumerate(body_runs):
        btype = CLOSING if idx == len(body_runs) - 1 and signoff_idx is not None else BODY_PARAGRAPH
        blocks.append(Block.make(COVER, btype, len(blocks), "\n".join(r), g))

    for g, r in signoff_runs:
        blocks.append(Block.make(COVER, SIGNOFF, len(blocks), "\n".join(r), g))

    return _reindex(blocks)


def parse_blocks(document_type: str, markdown: str) -> list[Block]:
    if document_type == RESUME:
        return parse_resume_blocks(markdown)
    if document_type == COVER:
        return parse_cover_blocks(markdown)
    raise ValueError(f"invalid document_type: {document_type}")


def blocks_by_id(blocks: list[Block]) -> dict[str, Block]:
    return {b.block_id: b for b in blocks}


def resume_dict_to_markdown(content: dict[str, Any]) -> str:
    """Render a V3 structured resume dict into canonical Markdown for blocks/gates/judge."""
    data = content or {}
    raw_text = data.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip() and not data.get("experience"):
        return raw_text.strip()

    lines: list[str] = []
    name = str(data.get("name") or data.get("fullName") or "Candidate").strip()
    lines.append(f"# {name}")

    contact_bits = [
        str(data[k]).strip()
        for k in ("email", "phone", "location")
        if isinstance(data.get(k), str) and str(data[k]).strip()
    ]
    if contact_bits:
        lines.append(" | ".join(contact_bits))

    summary = str(data.get("summary") or "").strip()
    if summary:
        lines.extend(["", "---", "## SUMMARY", summary])

    skills = [str(s).strip() for s in (data.get("skills") or []) if str(s).strip()]
    if skills:
        lines.extend(["", "---", "## CORE COMPETENCIES", f"| **Skills** | {', '.join(skills)} |"])

    experience = data.get("experience") or []
    if experience:
        lines.extend(["", "---", "## PROFESSIONAL EXPERIENCE"])
        for item in experience:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or item.get("title") or "").strip()
            company = str(item.get("company") or "").strip()
            start = str(item.get("start") or "").strip()
            end = str(item.get("end") or "").strip()
            raw_dates = str(item.get("dates") or "").strip()
            date_part = (
                f" ({start} - {end})" if (start or end) else (f" ({raw_dates})" if raw_dates else "")
            )
            header = f"**{role} — {company}{date_part}**" if (role or company) else "**Experience**"
            lines.append(header)
            detail = str(item.get("detail") or item.get("description") or "").strip()
            bullets_raw = [str(b).strip() for b in (item.get("bullets") or item.get("highlights") or []) if str(b).strip()]
            if detail and not bullets_raw:
                lines.append(f"* {detail}")
            for b_txt in bullets_raw:
                lines.append(f"* {b_txt}")

    education = data.get("education") or []
    if education:
        lines.extend(["", "---", "## EDUCATION"])
        for edu in education:
            if isinstance(edu, dict):
                deg = str(edu.get("degree") or edu.get("qualification") or "").strip()
                inst = str(edu.get("institution") or "").strip()
                yr = str(edu.get("year") or "").strip()
                parts = [p for p in (deg, inst, yr) if p]
                if parts:
                    lines.append(f"**{' — '.join(parts)}**")
            elif str(edu).strip():
                lines.append(str(edu).strip())

    projects = data.get("projects") or []
    if projects:
        lines.extend(["", "---", "## PROJECTS"])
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
                    detail = str(
                        proj.get("detail") or proj.get("description") or proj.get("summary") or ""
                    ).strip()
                    if detail:
                        lines.append(f"* {detail}")

    certs = data.get("certifications") or []
    if certs:
        lines.extend(["", "---", "## CERTIFICATIONS"])
        for cert in certs:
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


def cover_dict_to_markdown(content: dict[str, Any], *, candidate_name: str = "") -> str:
    """Render a V3 structured cover-letter dict into clean cover Markdown."""
    data = content or {}
    if isinstance(data.get("text"), str) and data["text"].strip():
        return data["text"].strip()
    parts: list[str] = []
    if candidate_name:
        parts.append(candidate_name)
    greeting = str(data.get("greeting") or "Dear Hiring Manager,").strip()
    if greeting:
        parts.append(greeting)
    opening = str(data.get("opening") or "").strip()
    if opening:
        parts.append(opening)
    for para in data.get("bodyParagraphs") or []:
        p = str(para).strip()
        if p:
            parts.append(p)
    closing = str(data.get("closing") or "").strip()
    if closing:
        parts.append(closing)
    return "\n\n".join(parts)


DEFAULT_COVER_PARAGRAPHS = 5


def cover_paragraph_count(text: str) -> int:
    """Count content paragraphs (opening + body + closing) in a cover letter.

    Excludes header/contact blocks before the salutation and the sign-off block.
    V2 parity: tailored cover letters keep this exact paragraph count.
    """
    blocks = parse_cover_blocks(text or "")
    return sum(1 for b in blocks if b.block_type in (BODY_PARAGRAPH, CLOSING))


def cover_paragraph_targets(master_cover_text: str | None) -> tuple[int, int]:
    """Return (total_content_paragraphs, body_paragraphs) matching the master cover.

    Falls back to V2's default shape (opening + 3 body + closing = 5 total) when
    the master cover letter is missing or too short to parse.
    """
    total = cover_paragraph_count(master_cover_text or "")
    if total <= 0:
        total = DEFAULT_COVER_PARAGRAPHS
    total = max(3, total)
    return total, total - 2

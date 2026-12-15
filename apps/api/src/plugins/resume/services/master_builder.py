"""AI Master Resume & Cover Letter Builder / Polisher (Phase 8.3).

Ports V2 master resume and cover letter structuring & anti-fabrication rules
into V3's structured Resume JSON and grounded cover letter text:
- Strict fact grounding: NEVER invents employers, degrees, dates, skills, or metrics.
- Uses core LLM routing (Privacy Lock, cloud PII scrubbing, monthly cost cap).
- Clean deterministic offline parser/formatter fallback when offline or unconfigured.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any

from sqlalchemy.orm import Session

from ....core.llm import LlmRouterError, PrivacyLockError, complete, resolve_task_route
from ....core.observability import get_logger
from ....services.matching import extract_skills_from_text
from .document_quality import (
    ABSOLUTE_CLAIM_WATCHWORDS,
    COVER_MAX_WORDS,
    FORBIDDEN_BUZZWORDS,
    FORBIDDEN_OPENERS,
    cover_word_budget,
)
from .document_tailor import (
    COVER_BASE_TOKENS,
    _adaptive_token_budget,
    _extract_pii_map,
    _record_llm_cost_run,
    _strip_json_fences,
    _user_currency_code,
)
from .fact_provenance import (
    build_ground_corpus,
    find_ungrounded_facts,
    flatten_structured_text,
    sanitize_text_injections,
    strip_ungrounded_sentences,
)
from .parser import (
    _BULLET_PREFIX_RE,
    _YEAR_RE,
    _parse_education,
    _parse_experience,
    _strip_md_decor,
    parse_resume_bytes,
)

log = get_logger(__name__)

_BANNED_FILLER_PHRASES = tuple(FORBIDDEN_BUZZWORDS)
_BANNED_COVER_OPENERS = tuple(FORBIDDEN_OPENERS)

_DEGREE_LINE_RE = re.compile(
    r"\b(?:b\.?sc\.?|m\.?sc\.?|b\.?eng\.?|m\.?eng\.?|b\.?a\.?|m\.?a\.?|b\.?s\.?|m\.?s\.?|"
    r"ph\.?d\.?|mba|bachelor(?:'s)?|master(?:'s)?|doctorate|diploma|university|college|institute)\b",
    re.IGNORECASE,
)

_DATE_RANGE_RE = re.compile(
    r"\b(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\.?\s+)?"
    r"(?:19|20)\d{2}\s*(?:[-–—]|\bto\b)\s*"
    r"(?:(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\.?\s+)?(?:19|20)\d{2}|present|current)\b",
    re.IGNORECASE,
)

_ALLOWED_TONES = frozenset({"professional", "concise", "direct", "warm", "executive"})

RESUME_BULLET_FORMAT = (
    "Each bullet point MUST:\n"
    "- Start with * (asterisk), not - (dash)\n"
    '- Be past-tense action verb (e.g., "Built", "Led", "Designed" — NOT "Build", "Lead")\n'
    '- Be quantified where possible ("Reduced latency by 40%")\n'
    "- Be ≤25 words\n"
    "- Focus on impact, not just responsibilities\n"
    "- Include specific technologies when relevant\n"
    "Maximum 5 bullets per role."
)

MASTER_RESUME_SYSTEM_PROMPT = (
    "You are an expert career resume architect. Build or polish a structured master "
    "resume JSON object using ONLY facts present in the candidate's provided notes and "
    "existing resume content.\n\n"
    "HARD GROUNDING RULES (ZERO EXCEPTIONS):\n"
    "1. NEVER invent employers, job titles, degrees, institutions, dates, metrics, "
    "technologies, certifications, or contact details not present in the source.\n"
    "2. NEVER use filler cliches: "
    + ", ".join(_BANNED_FILLER_PHRASES)
    + ".\n"
    "3. BULLET FORMAT:\n"
    + RESUME_BULLET_FORMAT
    + "\n"
    "4. Return ONLY valid JSON matching this exact schema (no markdown fences, no commentary):\n"
    "{\n"
    '  "name": "string",\n'
    '  "fullName": "string",\n'
    '  "headline": "string",\n'
    '  "email": "string",\n'
    '  "phone": "string",\n'
    '  "location": "string",\n'
    '  "summary": "2-3 sentence factual summary",\n'
    '  "skills": ["skill1", "skill2"],\n'
    '  "experience": [\n'
    '    {"role": "string", "company": "string", "dates": "string", "start": "string", '
    '"end": "string", "bullets": ["bullet1"], "detail": "string"}\n'
    "  ],\n"
    '  "education": [\n'
    '    {"degree": "string", "qualification": "string", "institution": "string", "year": "string"}\n'
    "  ],\n"
    '  "projects": [\n'
    '    {"name": "string", "detail": "string", "bullets": ["bullet1"]}\n'
    "  ],\n"
    '  "certifications": [{"name": "string", "issuer": "string", "year": "string"}]\n'
    "}"
)

HUMAN_COVER_LETTER_TEMPLATE = """\
# COVER LETTER GENERATION — SYSTEM PROMPT

You are an expert cover letter writer. Write ONE tailored cover letter using the job description and candidate information provided below. Use only information given to you — never invent employers, skills, metrics, or achievements.

════════════════════════════════════════
HARD RULES — apply to every letter, no exceptions
════════════════════════════════════════

**Never open with:** "I am applying for...", "I am writing to express my interest...", "I am thrilled/excited/delighted to...", "I am passionate about...", "I believe I would be the perfect fit...", "I am confident my skills make me an ideal candidate...", "I am eager to...", "Please accept this/my application...", "It is with great enthusiasm that...".

**Required opening formula:** [Concrete achievement or experience] + [maps directly to / aligns with / is directly relevant to] + [exact role title] + [company name when known].
Example: "Building a customer-facing analytics dashboard that processed over 10 million daily events and reduced query latency by 40% maps directly to the Senior Data Engineer role at [Company]."
No warm-up phrases, no "I am" statements, no enthusiasm declarations.
Instead, the first sentence must name the exact role and company (when known) and immediately state a concrete reason the candidate is relevant.

**Never use these as filler, anywhere in the letter:** leverage, utilise/utilize, unique blend/perspective/skill set, robust, seamless, dynamic, cutting-edge, transformative, mission-driven, fast-paced environment, proven track record, results-driven, strong alignment, valuable contribution, diverse skill set.

**Never label the candidate instead of showing evidence:** "highly skilled", "an excellent candidate", "a strong fit", "a valuable addition", "highly motivated", "committed to quality", "dedicated to excellence". Replace every one of these with a specific fact — "I automated X, cutting Y by Z" beats "I am highly skilled."

**Never make an unsupported absolute claim** — total/complete/full/perfect/zero/guarantee/always/never/entire/all/every used as an absolute. Use precise, defensible wording instead:
  - Not "total data isolation" -> "enforced tenant isolation with row-level security policies"
  - Not "guarantee zero downtime" -> "designed the deployment to avoid downtime during releases"

**Never invent** employers, job titles, dates, technologies, certifications, metrics, or company facts not present in the inputs. If something isn't in the inputs, leave it out — do not use a placeholder like [Company Name]. Don't describe a project as production, live, customer-facing, or revenue-generating unless the candidate's materials say so.

**Length:** 350–500 words (up to 550 for senior/technical roles). 4–5 total paragraphs (opening, 2–3 evidence paragraphs, closing). No one-sentence paragraphs.

**Output contract:** return ONLY the finished letter. No notes, no analysis, no meta-commentary, no "Here is your cover letter."

════════════════════════════════════════
HOW TO BUILD IT
════════════════════════════════════════

1. **Find what actually matters.** From the job description, pick the 3–5 requirements that matter most — core responsibilities, required skills/experience, seniority, domain. Don't treat every line of the posting as equally important. Let the role type set the focus: a frontend role should foreground frontend work; a DevOps role should foreground infrastructure, deployment, and reliability; an AI automation role should foreground automation, workflows, and LLM experience. Don't reuse the same emphasis for every application.

2. **Find the matching evidence.** From the candidate's background, pick the strongest verified evidence for each of those requirements — real projects, real outcomes, real technologies actually used (not just technologies mentioned in the job ad). Skip anything not relevant to this specific role, even if impressive. This letter should not be reusable for a different job with just the company name swapped.

3. **Show, don't claim.** For each point, state what the candidate built or did and what happened as a result — not how skilled they are.
   Weak: "I have experience with Python."
   Better: "I used Python to automate inventory checks, cutting roughly four hours of manual work a week."

4. **ATS and keywords.** Use the exact job title from the posting when referring to the role. Let genuinely relevant keywords appear naturally in sentences — never as a stuffed list or copied verbatim from the ad.

5. **Structure:**
   - Header: name and contact details actually provided (location, phone, email, LinkedIn, GitHub, portfolio) — omit any that weren't given. Format links as `[text](url)` / `[email](mailto:email)`, fully qualified, never as reference-style links.
   - No date line.
   - Salutation: "Dear Hiring Manager," (or "Dear [Team] Hiring Team," if a team name is known) — no separate "Hiring Manager" or company-name header line above it.
   - Opening (3–5 sentences): exact role + company, and the strongest relevant qualification.
   - Body (2–3 paragraphs, 4–7 sentences each): the strongest matched evidence from step 2, each paragraph with a clear, distinct purpose.
   - Closing (2–4 sentences): reaffirm interest, connect back to the role, mention work rights/location/availability only if provided and relevant.
   - Sign-off: "Kind regards," / "Best regards," / "Sincerely," then the candidate's name.

6. **Tone:** natural sentence variation (short, medium, long), specific and direct, confident but not promotional. Don't force typos or casualness to seem "human" — natural precision, not sloppiness.

════════════════════════════════════════
OUTPUT TEMPLATE — fill this exact shape
════════════════════════════════════════

Candidate Full Name
Location | Phone | [Email](mailto:email@example.com)
[LinkedIn](https://linkedin.com/in/username) | [GitHub](https://github.com/username)

Dear Hiring Manager,

Opening paragraph identifying the exact role and establishing relevance.

Body paragraph 1 focused on the strongest relevant experience.

Body paragraph 2 focused on another relevant project, achievement, or capability.

Optional body paragraph 3 only when genuinely useful.

Closing paragraph expressing interest in the specific opportunity.

Kind regards,

Candidate Full Name

Omit any header line (location / phone / email / links) that wasn't provided in the inputs — do not leave a blank line or a placeholder in its place. Do not add a date line. Do not add "Hiring Manager" or the company name as a standalone line above the salutation.

Before returning the letter, check it against the HARD RULES above one more time — especially the opening line and the filler-word list — then output only the finished letter in the exact shape above.
"""

MASTER_COVER_SYSTEM_PROMPT = HUMAN_COVER_LETTER_TEMPLATE


def validate_master_cover_letter(text: str | None, master_cover: str | None = None) -> list[str]:
    """Validate a master cover letter with the old CIOS rules (word count, openers, filler, absolutes, placeholders)."""
    if not text:
        return ["cover letter is empty"]
    violations: list[str] = []
    lowered = text.lower()

    word_count = len(text.split())
    floor, ceiling = cover_word_budget(master_cover)
    if word_count < floor:
        violations.append(f"too short: {word_count} words (min {floor})")
    if word_count > ceiling:
        if master_cover:
            violations.append(
                f"too long: {word_count} words (must not exceed the master cover "
                f"letter size; max {ceiling})"
            )
        else:
            violations.append(f"too long: {word_count} words (target ~{COVER_MAX_WORDS})")

    for phrase in FORBIDDEN_OPENERS:
        if phrase in lowered[:400]:
            violations.append(f"forbidden opener phrase: '{phrase}'")

    for phrase in FORBIDDEN_BUZZWORDS:
        if re.search(rf"\b{re.escape(phrase)}\b", lowered):
            violations.append(f"forbidden buzzword: '{phrase}'")

    for word in ABSOLUTE_CLAIM_WATCHWORDS:
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            violations.append(f"review for unsupported absolute claim: '{word}'")

    for placeholder in ("[company name]", "[job title]", "[hiring manager]"):
        if placeholder in lowered:
            violations.append(f"contains an unfilled placeholder: '{placeholder}'")

    return violations


validate_cover_letter = validate_master_cover_letter


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _dedup_strings(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        clean = _normalize_whitespace(str(raw))
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _flatten_skills(raw_skills: Any) -> list[str]:
    if isinstance(raw_skills, list):
        return _dedup_strings([str(s) for s in raw_skills if str(s).strip()])
    if isinstance(raw_skills, dict):
        acc: list[str] = []
        for vals in raw_skills.values():
            if isinstance(vals, list):
                acc.extend(str(v) for v in vals if str(v).strip())
            elif isinstance(vals, str) and vals.strip():
                acc.extend(p.strip() for p in vals.split(",") if p.strip())
        return _dedup_strings(acc)
    if isinstance(raw_skills, str) and raw_skills.strip():
        return _dedup_strings([p.strip() for p in re.split(r"[,;|]+", raw_skills) if p.strip()])
    return []


def _extract_freeform_sections(notes: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Heuristically extract experience/education/summary lines from unheaded career notes."""
    exp_lines: list[str] = []
    edu_lines: list[str] = []
    prose_lines: list[str] = []

    for raw in (notes or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        clean = _strip_md_decor(_BULLET_PREFIX_RE.sub("", line))
        if not clean:
            continue
        if _DEGREE_LINE_RE.search(clean) and not _BULLET_PREFIX_RE.match(line):
            edu_lines.append(line)
        elif (
            _DATE_RANGE_RE.search(clean)
            or (
                any(sep in clean for sep in (" — ", " – ", " | ", " at ", " @ "))
                and _YEAR_RE.search(clean)
            )
            or (_BULLET_PREFIX_RE.match(line) and exp_lines)
        ):
            exp_lines.append(line)
        else:
            prose_lines.append(clean)

    experience = _parse_experience(exp_lines) if exp_lines else []
    education = _parse_education(edu_lines) if edu_lines else []
    return experience, education, prose_lines


def _merge_experience(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in (*existing, *incoming):
        if not isinstance(item, dict):
            continue
        role = _normalize_whitespace(str(item.get("role") or item.get("title") or ""))
        company = _normalize_whitespace(str(item.get("company") or ""))
        dates = _normalize_whitespace(str(item.get("dates") or ""))
        start = _normalize_whitespace(str(item.get("start") or ""))
        end = _normalize_whitespace(str(item.get("end") or ""))
        if not dates and (start or end):
            dates = f"{start} - {end}".strip(" -")
        if dates and not start:
            parts = re.split(r"\s*(?:–|—|-|\bto\b)\s*", dates, maxsplit=1, flags=re.IGNORECASE)
            start = parts[0].strip()
            if len(parts) > 1:
                end = parts[1].strip()
        bullets = _dedup_strings([str(b) for b in (item.get("bullets") or []) if str(b).strip()])
        detail = _normalize_whitespace(str(item.get("detail") or "")) or " ".join(bullets)
        if not (role or company or bullets or detail):
            continue
        sig = (role.lower(), company.lower(), dates.lower())
        if sig in seen:
            continue
        seen.add(sig)
        entry: dict[str, Any] = {
            "role": role,
            "company": company,
            "bullets": bullets,
        }
        if dates:
            entry["dates"] = dates
        if start:
            entry["start"] = start
        if end:
            entry["end"] = end
        if detail:
            entry["detail"] = detail
        merged.append(entry)
    return merged


def _merge_education(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in (*existing, *incoming):
        if not isinstance(item, dict):
            continue
        degree = _normalize_whitespace(str(item.get("degree") or item.get("qualification") or ""))
        institution = _normalize_whitespace(str(item.get("institution") or item.get("school") or ""))
        year = _normalize_whitespace(str(item.get("year") or item.get("dates") or ""))
        if not (degree or institution):
            continue
        sig = (degree.lower(), institution.lower(), year.lower())
        if sig in seen:
            continue
        seen.add(sig)
        entry: dict[str, Any] = {
            "degree": degree,
            "qualification": degree,
            "institution": institution,
        }
        if year:
            entry["year"] = year
        merged.append(entry)
    return merged


def _normalize_certifications(raw_certs: Any) -> list[dict[str, str]]:
    """Normalize to [{"name", "issuer"?, "year"?}] — the API/UI contract."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    if not isinstance(raw_certs, list):
        return out
    for item in raw_certs:
        name = issuer = year = ""
        if isinstance(item, dict):
            name = _normalize_whitespace(str(item.get("name") or item.get("title") or ""))
            issuer = _normalize_whitespace(str(item.get("issuer") or item.get("authority") or ""))
            year = _normalize_whitespace(str(item.get("year") or item.get("date") or ""))
        elif isinstance(item, str):
            clean = _normalize_whitespace(item)
            if not clean:
                continue
            year_m = re.search(r"\s*(?:\(|\||,|—|–|-)?\s*((?:19|20)\d{2})\s*\)?\s*$", clean)
            if year_m:
                year = year_m.group(1)
                clean = clean[: year_m.start()].strip(" |,;—–-")
            name = clean
            for sep in (" — ", " – ", " | ", " - "):
                if sep in clean:
                    left, right = clean.split(sep, 1)
                    left = left.strip(" ,;—–-")
                    right = right.strip(" ,;—–-")
                    if left and right:
                        name, issuer = left, right
                        break
        else:
            continue
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        rec: dict[str, str] = {"name": name}
        if issuer:
            rec["issuer"] = issuer
        if year:
            rec["year"] = year
        out.append(rec)
    return out


def _normalize_projects(raw_projects: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_projects, list):
        return out
    for item in raw_projects:
        if isinstance(item, str) and item.strip():
            out.append({"name": item.strip(), "detail": item.strip(), "bullets": []})
        elif isinstance(item, dict):
            name = _normalize_whitespace(str(item.get("name") or item.get("title") or ""))
            bullets = _dedup_strings([str(b) for b in (item.get("bullets") or []) if str(b).strip()])
            detail = _normalize_whitespace(str(item.get("detail") or item.get("description") or item.get("summary") or ""))
            if name or detail or bullets:
                out.append({"name": name, "detail": detail or " ".join(bullets), "bullets": bullets})
    return out


def build_deterministic_master_resume(
    notes: str,
    *,
    target_role: str | None = None,
    existing_content: dict[str, Any] | None = None,
    user: Any | None = None,
    profile: Any | None = None,
) -> dict[str, Any]:
    """Deterministically structure/polish raw notes and existing resume JSON (zero LLM)."""
    existing = copy.deepcopy(existing_content) if isinstance(existing_content, dict) else {}
    raw_notes = (notes or "").strip()
    parsed: dict[str, Any] = {}
    if raw_notes:
        try:
            parsed = parse_resume_bytes("notes.md", raw_notes.encode("utf-8"))
        except ValueError:
            parsed = {}

    free_exp, free_edu, free_prose = _extract_freeform_sections(raw_notes)
    parsed_exp = list(parsed.get("experience") or []) or free_exp
    parsed_edu = list(parsed.get("education") or []) or free_edu

    existing_exp = list(existing.get("experience") or []) if isinstance(existing.get("experience"), list) else []
    existing_edu = list(existing.get("education") or []) if isinstance(existing.get("education"), list) else []

    experience = _merge_experience(existing_exp, parsed_exp)
    education = _merge_education(existing_edu, parsed_edu)

    skills = _dedup_strings(
        _flatten_skills(existing.get("skills"))
        + _flatten_skills(parsed.get("skills"))
        + extract_skills_from_text(raw_notes)
    )

    name = sanitize_text_injections(
        _normalize_whitespace(
            str(
                existing.get("fullName")
                or existing.get("name")
                or parsed.get("name")
                or getattr(user, "name", "")
                or ""
            )
        )
    )[0]
    email = sanitize_text_injections(
        _normalize_whitespace(
            str(existing.get("email") or parsed.get("email") or getattr(user, "email", "") or "")
        )
    )[0]
    phone = sanitize_text_injections(
        _normalize_whitespace(
            str(existing.get("phone") or parsed.get("phone") or getattr(profile, "phone", "") or "")
        )
    )[0]
    location = sanitize_text_injections(_normalize_whitespace(str(existing.get("location") or parsed.get("location") or "")))[0]
    if not location and profile is not None:
        locs = getattr(profile, "location", None) or []
        if isinstance(locs, list) and locs:
            location = sanitize_text_injections(_normalize_whitespace(str(locs[0])))[0]
    linkedin = sanitize_text_injections(
        _normalize_whitespace(str(existing.get("linkedin") or parsed.get("linkedin") or getattr(profile, "linkedin_url", "") or ""))
    )[0]

    headline = sanitize_text_injections(
        _normalize_whitespace(str(existing.get("headline") or parsed.get("headline") or target_role or ""))
    )[0]

    summary = sanitize_text_injections(
        _normalize_whitespace(str(parsed.get("summary") or existing.get("summary") or ""))
    )[0]
    if not summary:
        prose_candidates = [
            ln for ln in free_prose
            if ln.lower() != name.lower()
            and ln.lower() != headline.lower()
            and "@" not in ln
        ]
        if prose_candidates:
            summary = _normalize_whitespace(" ".join(prose_candidates[:3]))[:500]
        elif experience:
            top = experience[0]
            role_part = top.get("role") or (target_role or "Professional")
            comp_part = f" at {top['company']}" if top.get("company") else ""
            skill_part = f" working with {', '.join(skills[:5])}" if skills else ""
            summary = f"{role_part}{comp_part}{skill_part}.".strip()
        elif skills:
            role_label = (target_role or "Specialist").strip()
            summary = f"{role_label} with background in {', '.join(skills[:6])}."

    projects = _normalize_projects(existing.get("projects"))
    certifications = _normalize_certifications(existing.get("certifications"))

    content: dict[str, Any] = {
        "name": name,
        "fullName": name,
        "headline": headline,
        "email": email,
        "phone": phone,
        "location": location,
        "summary": summary,
        "skills": skills,
        "experience": experience,
        "education": education,
        "projects": projects,
        "certifications": certifications,
        "source": "master-builder",
    }
    if linkedin:
        content["linkedin"] = linkedin
    return content


def _source_corpus_text(
    notes: str,
    existing_content: dict[str, Any] | None,
    user: Any | None,
    profile: Any | None,
) -> str:
    parts: list[str] = []
    if notes and notes.strip():
        parts.append(notes.strip())
    if isinstance(existing_content, dict) and existing_content:
        parts.append(flatten_structured_text(existing_content))
    for val in (
        getattr(user, "name", None),
        getattr(user, "email", None),
    ):
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    if profile is not None:
        for val in (
            getattr(profile, "phone", None),
            getattr(profile, "linkedin_url", None),
            getattr(profile, "portfolio_url", None),
            getattr(profile, "work_authorization", None),
            getattr(profile, "notice_period", None),
        ):
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
        for attr in ("location", "roles", "industries"):
            values = getattr(profile, attr, None) or []
            if isinstance(values, list):
                for value in values:
                    if isinstance(value, str) and value.strip():
                        parts.append(value.strip())
        experience_years = getattr(profile, "experience_years", None)
        if experience_years is not None:
            parts.append(str(experience_years))
    return "\n".join(parts)


def _is_substring_grounded(value: str, source_lower: str) -> bool:
    clean = _normalize_whitespace(value).lower()
    if not clean:
        return True
    if clean in source_lower:
        return True
    tokens = [t for t in re.findall(r"[a-z0-9+#.]+", clean) if len(t) >= 2]
    return bool(tokens) and all(tok in source_lower for tok in tokens)


def _ground_llm_resume_json(
    candidate: dict[str, Any],
    baseline: dict[str, Any],
    source_text: str,
    *,
    target_role: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Verify every LLM-generated resume field against the user's raw notes & existing content."""
    corpus = build_ground_corpus(
        master_resume=source_text,
        job_title=target_role or "",
        job_company="",
        profile={},
    )
    source_lower = source_text.lower()
    notes_log: list[str] = []
    result = copy.deepcopy(baseline)

    # Contact fields must come strictly from source/baseline (never invented).
    for field in ("name", "fullName", "email", "phone", "location", "linkedin"):
        cand_val = _normalize_whitespace(str(candidate.get(field) or ""))
        if cand_val and _is_substring_grounded(cand_val, source_lower):
            result[field] = cand_val
    if result.get("name") and not result.get("fullName"):
        result["fullName"] = result["name"]
    elif result.get("fullName") and not result.get("name"):
        result["name"] = result["fullName"]

    # Headline: allow target_role or grounded headline.
    cand_headline = _normalize_whitespace(str(candidate.get("headline") or ""))
    if cand_headline:
        clean_hl, _ = sanitize_text_injections(cand_headline)
        if clean_hl and find_ungrounded_facts(clean_hl, corpus)["total"] == 0:
            result["headline"] = clean_hl

    # Summary: strip ungrounded sentences, fall back to baseline summary.
    cand_summary = _normalize_whitespace(str(candidate.get("summary") or ""))
    if cand_summary:
        clean_sum, stripped_sum = strip_ungrounded_sentences(
            cand_summary,
            corpus,
            fallback=str(baseline.get("summary") or ""),
        )
        result["summary"] = clean_sum
        if stripped_sum:
            notes_log.append(f"Stripped {len(stripped_sum)} ungrounded claim(s) from summary.")

    # Skills: keep only skills present in source_text or baseline skills.
    baseline_skills_low = {s.lower() for s in baseline.get("skills") or []}
    cand_skills = _flatten_skills(candidate.get("skills"))
    if cand_skills:
        verified_skills: list[str] = []
        dropped_skills = 0
        for skill in cand_skills:
            clean_sk, _ = sanitize_text_injections(skill)
            if not clean_sk:
                continue
            low = clean_sk.lower()
            if low in baseline_skills_low or low in source_lower:
                verified_skills.append(clean_sk)
            else:
                dropped_skills += 1
        if dropped_skills:
            notes_log.append(f"Removed {dropped_skills} ungrounded skill(s) not present in notes.")
        if verified_skills:
            result["skills"] = _dedup_strings(verified_skills)

    # Experience: verify company, role, dates, and bullets strictly against source_text/corpus.
    cand_exp = candidate.get("experience")
    if isinstance(cand_exp, list) and cand_exp:
        verified_exp: list[dict[str, Any]] = []
        dropped_exp = 0
        for item in cand_exp:
            if not isinstance(item, dict):
                continue
            role, _ = sanitize_text_injections(_normalize_whitespace(str(item.get("role") or item.get("title") or "")))
            company, _ = sanitize_text_injections(_normalize_whitespace(str(item.get("company") or "")))
            dates, _ = sanitize_text_injections(_normalize_whitespace(str(item.get("dates") or "")))
            start, _ = sanitize_text_injections(_normalize_whitespace(str(item.get("start") or "")))
            end, _ = sanitize_text_injections(_normalize_whitespace(str(item.get("end") or "")))
            if not dates and (start or end):
                dates = f"{start} - {end}".strip(" -")

            # Employer name & dates MUST be grounded in source material.
            if company and not _is_substring_grounded(company, source_lower):
                dropped_exp += 1
                continue
            if dates:
                years = _YEAR_RE.findall(dates)
                if any(y not in source_lower for y in years):
                    dropped_exp += 1
                    continue
            if role and find_ungrounded_facts(role, corpus)["total"] > 0:
                dropped_exp += 1
                continue

            raw_bullets = item.get("bullets") or []
            clean_bullets: list[str] = []
            if isinstance(raw_bullets, list):
                for raw_b in raw_bullets:
                    clean_b, stripped_b = strip_ungrounded_sentences(str(raw_b), corpus, fallback="")
                    if stripped_b:
                        notes_log.append("Removed ungrounded experience bullet claim.")
                    if clean_b:
                        clean_bullets.append(clean_b)
            raw_detail = _normalize_whitespace(str(item.get("detail") or ""))
            clean_detail = ""
            if raw_detail:
                clean_detail, _ = strip_ungrounded_sentences(raw_detail, corpus, fallback="")
            if not clean_detail and clean_bullets:
                clean_detail = " ".join(clean_bullets)

            if role or company or clean_bullets:
                entry: dict[str, Any] = {
                    "role": role,
                    "company": company,
                    "bullets": clean_bullets,
                }
                if dates:
                    entry["dates"] = dates
                if start:
                    entry["start"] = start
                if end:
                    entry["end"] = end
                if clean_detail:
                    entry["detail"] = clean_detail
                verified_exp.append(entry)

        if dropped_exp:
            notes_log.append(f"Removed {dropped_exp} invented or ungrounded experience entry(ies).")
        if verified_exp:
            result["experience"] = verified_exp

    # Education: verify degree, institution, and year strictly against source_text/corpus.
    cand_edu = candidate.get("education")
    if isinstance(cand_edu, list) and cand_edu:
        verified_edu: list[dict[str, Any]] = []
        dropped_edu = 0
        for item in cand_edu:
            if not isinstance(item, dict):
                continue
            degree, _ = sanitize_text_injections(
                _normalize_whitespace(str(item.get("degree") or item.get("qualification") or ""))
            )
            institution, _ = sanitize_text_injections(
                _normalize_whitespace(str(item.get("institution") or item.get("school") or ""))
            )
            year, _ = sanitize_text_injections(_normalize_whitespace(str(item.get("year") or "")))
            if institution and not _is_substring_grounded(institution, source_lower):
                dropped_edu += 1
                continue
            if year and any(y not in source_lower for y in _YEAR_RE.findall(year)):
                dropped_edu += 1
                continue
            if degree and find_ungrounded_facts(degree, corpus)["total"] > 0:
                dropped_edu += 1
                continue
            if degree or institution:
                edu_entry: dict[str, Any] = {
                    "degree": degree,
                    "qualification": degree,
                    "institution": institution,
                }
                if year:
                    edu_entry["year"] = year
                verified_edu.append(edu_entry)
        if dropped_edu:
            notes_log.append(f"Removed {dropped_edu} invented or ungrounded education entry(ies).")
        if verified_edu:
            result["education"] = verified_edu

    # Projects & certifications
    cand_projects = _normalize_projects(candidate.get("projects"))
    if cand_projects:
        verified_proj: list[dict[str, Any]] = []
        for proj in cand_projects:
            p_name, _ = sanitize_text_injections(proj["name"])
            if p_name and not _is_substring_grounded(p_name, source_lower):
                continue
            p_bullets = [
                cb for b in proj["bullets"]
                if (cb := strip_ungrounded_sentences(b, corpus, fallback="")[0])
            ]
            p_detail, _ = strip_ungrounded_sentences(proj["detail"], corpus, fallback="")
            if p_name or p_detail or p_bullets:
                verified_proj.append(
                    {"name": p_name, "detail": p_detail or " ".join(p_bullets), "bullets": p_bullets}
                )
        if verified_proj:
            result["projects"] = verified_proj

    cand_certs = candidate.get("certifications")
    if isinstance(cand_certs, list) and cand_certs:
        verified_certs: list[dict[str, str]] = []
        seen_cert_names: set[str] = set()
        for raw_c in cand_certs:
            parsed_c = _normalize_certifications([raw_c])
            if not parsed_c:
                continue
            rec = parsed_c[0]
            clean_name = sanitize_text_injections(_normalize_whitespace(rec["name"]))[0]
            if not clean_name or not _is_substring_grounded(clean_name, source_lower):
                continue
            key = clean_name.lower()
            if key in seen_cert_names:
                continue
            seen_cert_names.add(key)
            out_rec: dict[str, str] = {"name": clean_name}
            if rec.get("issuer"):
                clean_issuer = sanitize_text_injections(_normalize_whitespace(rec["issuer"]))[0]
                if clean_issuer and _is_substring_grounded(clean_issuer, source_lower):
                    out_rec["issuer"] = clean_issuer
            if rec.get("year"):
                out_rec["year"] = rec["year"]
            verified_certs.append(out_rec)
        if verified_certs:
            result["certifications"] = verified_certs

    result["source"] = "master-builder"
    return result, _dedup_strings(notes_log)


def generate_master_resume(
    db: Session,
    user: Any,
    *,
    notes: str,
    target_role: str | None = None,
    existing_content: dict[str, Any] | None = None,
    profile: Any | None = None,
    litellm_fn: Any = None,
) -> tuple[dict[str, Any], bool, list[str]]:
    """Generate or polish a grounded master resume JSON with deterministic offline fallback.

    Returns ``(content, used_llm, notes_list)``.
    """
    baseline = build_deterministic_master_resume(
        notes,
        target_role=target_role,
        existing_content=existing_content,
        user=user,
        profile=profile,
    )
    source_text = _source_corpus_text(notes, existing_content, user, profile)
    diagnostics: list[str] = []

    try:
        route = resolve_task_route(db, user, task="tailoring")
    except Exception:  # noqa: BLE001 — fall back deterministically if routing check fails
        route = {"status": "not_configured", "privacy_locked": False}

    route_status = str(route.get("status") or "")
    if route.get("privacy_locked"):
        diagnostics.append("Local-only Privacy Lock blocked cloud LLM; used deterministic offline builder.")
        return baseline, False, diagnostics
    if route_status in ("not_configured", "blocked"):
        diagnostics.append("No LLM provider available; used deterministic offline builder.")
        return baseline, False, diagnostics

    pii_values = _extract_pii_map(baseline, user)
    user_prompt_parts = [
        f"Target role: {target_role.strip()}" if target_role and target_role.strip() else "Target role: (not specified)",
        "",
        "Candidate raw notes:",
        notes.strip() or "(none)",
    ]
    if isinstance(existing_content, dict) and existing_content:
        user_prompt_parts.extend(["", "Existing master resume JSON:", json.dumps(existing_content, ensure_ascii=False)])

    try:
        resp = complete(
            db,
            user,
            task="tailoring",
            system_prompt=MASTER_RESUME_SYSTEM_PROMPT,
            prompt="\n".join(user_prompt_parts),
            temperature=0.2,
            max_tokens=2048,
            contains_resume=True,
            pii_values=pii_values,
            litellm_fn=litellm_fn,
        )
        raw_out = _strip_json_fences(str(resp.get("content") or ""))
        parsed_json = json.loads(raw_out)
        if not isinstance(parsed_json, dict):
            raise TypeError("LLM output was not a JSON object")
        _record_llm_cost_run(
            db,
            user,
            kind="master_builder",
            provider=resp.get("provider"),
            model=resp.get("model"),
            cost_usd=float(resp.get("costUsd") or 0.0),
            currency=_user_currency_code(db, user),
        )
        grounded, ground_notes = _ground_llm_resume_json(
            parsed_json,
            baseline,
            source_text,
            target_role=target_role,
        )
        diagnostics.extend(ground_notes)
        return grounded, True, diagnostics
    except PrivacyLockError:
        diagnostics.append("Local-only Privacy Lock blocked cloud LLM; used deterministic offline builder.")
        return baseline, False, diagnostics
    except (LlmRouterError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        log.info("master_resume_builder_fallback", error=type(exc).__name__)
        diagnostics.append("LLM unavailable or returned invalid output; used deterministic offline builder.")
        return baseline, False, diagnostics


def _clean_note_sentences(notes: str) -> list[str]:
    clean, _ = sanitize_text_injections(notes or "")
    lines = [_strip_md_decor(_BULLET_PREFIX_RE.sub("", ln)) for ln in clean.splitlines()]
    sentences: list[str] = []
    for ln in lines:
        norm = _normalize_whitespace(ln)
        if not norm:
            continue
        if norm[-1] not in ".!?":
            norm = f"{norm}."
        sentences.append(norm)
    return sentences


def master_resume_to_cover_notes(content: dict[str, Any] | None) -> str:
    """Flatten stored master-resume facts into grounded notes for cover-letter generation."""
    if not isinstance(content, dict) or not content:
        return ""
    lines: list[str] = []

    def _clean(value: Any) -> str:
        if not isinstance(value, (str, int, float)):
            return ""
        cleaned, _ = sanitize_text_injections(_normalize_whitespace(str(value)))
        return cleaned.strip()

    def _add(value: Any, *, max_chars: int = 450) -> None:
        text = _clean(value)
        if not text:
            return
        if len(text) > max_chars:
            text = text[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:")
        if text and text not in lines:
            lines.append(text)

    for sentence in re.split(r"(?<=[.!?])\s+", _clean(content.get("summary"))):
        _add(sentence, max_chars=400)

    experience = content.get("experience")
    if isinstance(experience, list):
        for item in experience[:3]:
            if not isinstance(item, dict):
                continue
            role = _clean(item.get("role") or item.get("title"))
            company = _clean(item.get("company") or item.get("employer"))
            dates = _clean(item.get("dates"))
            if not dates:
                start = _clean(item.get("start"))
                end = _clean(item.get("end"))
                if start or end:
                    dates = f"{start} - {end}".strip(" -")
            header = " at ".join(part for part in (role, company) if part)
            if dates:
                header = f"{header} ({dates})" if header else dates
            _add(header, max_chars=200)
            bullets_raw = item.get("bullets")
            bullet_lines: list[str] = []
            if isinstance(bullets_raw, list):
                for raw_bullet in bullets_raw[:3]:
                    bullet = _clean(raw_bullet)
                    if bullet:
                        bullet_lines.append(bullet)
            if not bullet_lines:
                detail = _clean(item.get("detail"))
                if detail:
                    bullet_lines = [s for s in re.split(r"(?<=[.!?])\s+", detail)[:2] if s.strip()]
            for bullet in bullet_lines:
                _add(bullet, max_chars=400)

    projects = content.get("projects")
    if isinstance(projects, list):
        for item in projects[:2]:
            if isinstance(item, str):
                _add(item, max_chars=350)
                continue
            if not isinstance(item, dict):
                continue
            name = _clean(item.get("name") or item.get("title"))
            detail = _clean(item.get("detail") or item.get("description"))
            if not detail and isinstance(item.get("bullets"), list):
                for raw_bullet in item["bullets"]:
                    detail = _clean(raw_bullet)
                    if detail:
                        break
            _add(": ".join(part for part in (name, detail) if part), max_chars=350)

    skills = _flatten_skills(content.get("skills"))
    if skills:
        _add(f"Core skills include {', '.join(skills[:12])}.", max_chars=350)

    education = content.get("education")
    if isinstance(education, list):
        for item in education[:2]:
            if not isinstance(item, dict):
                continue
            degree = _clean(item.get("degree") or item.get("qualification") or item.get("field"))
            institution = _clean(item.get("institution") or item.get("school"))
            year = _clean(item.get("year"))
            text = " from ".join(part for part in (degree, institution) if part) or institution
            if year:
                text = f"{text} ({year})" if text else year
            _add(text, max_chars=250)

    certs_raw = content.get("certifications")
    if isinstance(certs_raw, list):
        cert_names: list[str] = []
        for raw_cert in certs_raw[:5]:
            if isinstance(raw_cert, dict):
                cert = _clean(raw_cert.get("name") or raw_cert.get("title"))
            else:
                cert = _clean(raw_cert)
            if cert:
                cert_names.append(cert)
        if cert_names:
            _add(f"Certifications include {', '.join(cert_names)}.", max_chars=400)

    notes = "\n".join(lines)
    if len(notes) > 6000:
        notes = notes[:6000].rsplit("\n", 1)[0].rstrip()
    return notes


def _clean_optional_text(value: Any) -> str:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    cleaned, _ = sanitize_text_injections(_normalize_whitespace(str(value)))
    return cleaned.strip()


def _first_clean_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        for item in value:
            cleaned = _clean_optional_text(item)
            if cleaned:
                return cleaned
        return ""
    return _clean_optional_text(value)


def _clean_contact_email(value: Any) -> str:
    cleaned = _first_clean_text(value)
    if cleaned.lower().startswith("mailto:"):
        cleaned = cleaned[7:].strip()
    if not cleaned or "@" not in cleaned or cleaned.lower().endswith(".invalid"):
        return ""
    return cleaned


def _normalize_http_url(value: Any) -> str:
    url = _clean_optional_text(value)
    if not url:
        return ""
    if not url.lower().startswith(("http://", "https://")):
        url = f"https://{url}"
    return url


def _format_email_link(email: Any) -> str:
    cleaned = _clean_contact_email(email)
    if not cleaned:
        return ""
    return f"[Email](mailto:{cleaned})"


def _collect_master_cover_contact(
    *,
    user: Any | None = None,
    profile: Any | None = None,
    master_content: dict[str, Any] | None = None,
) -> dict[str, str]:
    content = master_content if isinstance(master_content, dict) else {}
    name = (
        _first_clean_text(content.get("fullName"))
        or _first_clean_text(content.get("name"))
        or _first_clean_text(getattr(user, "name", ""))
    )
    email = _clean_contact_email(content.get("email")) or _clean_contact_email(
        getattr(user, "email", "")
    )
    phone = _first_clean_text(content.get("phone"))
    if not phone and profile is not None:
        phone = _first_clean_text(getattr(profile, "phone", ""))
    location = _first_clean_text(content.get("location"))
    if not location and profile is not None:
        location = _first_clean_text(getattr(profile, "location", ""))
    linkedin = _first_clean_text(content.get("linkedin")) or _first_clean_text(content.get("linkedinUrl"))
    if not linkedin and profile is not None:
        linkedin = _first_clean_text(getattr(profile, "linkedin_url", ""))
    github = _first_clean_text(content.get("github"))
    if not github and profile is not None:
        github = _first_clean_text(getattr(profile, "github_url", ""))
    portfolio = _first_clean_text(content.get("portfolio")) or _first_clean_text(content.get("portfolioUrl"))
    if not portfolio and profile is not None:
        portfolio = _first_clean_text(getattr(profile, "portfolio_url", ""))
    contact: dict[str, str] = {}
    for key, val in (
        ("name", name),
        ("email", email),
        ("phone", phone),
        ("location", location),
        ("linkedin", linkedin),
        ("github", github),
        ("portfolio", portfolio),
    ):
        if val:
            contact[key] = val
    return contact


def _format_master_cover_header(contact: dict[str, str]) -> str:
    lines: list[str] = []
    if contact.get("name"):
        lines.append(contact["name"])
    contact_bits = [contact[key] for key in ("location", "phone") if contact.get(key)]
    email_link = _format_email_link(contact.get("email", ""))
    if email_link:
        contact_bits.append(email_link)
    if contact_bits:
        lines.append(" | ".join(contact_bits))
    link_bits: list[str] = []
    for key, label in (("linkedin", "LinkedIn"), ("github", "GitHub"), ("portfolio", "Portfolio")):
        url = _normalize_http_url(contact.get(key, ""))
        if url:
            link_bits.append(f"[{label}]({url})")
    if link_bits:
        lines.append(" | ".join(link_bits))
    return "\n".join(lines)


def _master_cover_profile_data(
    *,
    notes: str,
    master_content: dict[str, Any] | None,
    user: Any | None,
    profile: Any | None,
    target_role: str | None,
) -> dict[str, Any]:
    data: dict[str, Any] = dict(
        _collect_master_cover_contact(user=user, profile=profile, master_content=master_content)
    )
    content = master_content if isinstance(master_content, dict) else {}
    headline = _clean_optional_text(content.get("headline"))
    roles: list[str] = []
    if profile is not None:
        raw_roles = getattr(profile, "roles", None) or []
        if isinstance(raw_roles, list):
            roles = [r for r in (_clean_optional_text(x) for x in raw_roles) if r]
    if not headline and roles:
        headline = roles[0]
    if not headline and target_role and target_role.strip():
        headline = _clean_optional_text(target_role)
    if headline:
        data["headline"] = headline
    skills = _flatten_skills(content.get("skills"))
    if not skills and notes:
        skills = _dedup_strings(extract_skills_from_text(notes))
    if skills:
        data["skills"] = skills[:20]
    if roles:
        data["roles"] = roles
    if target_role and target_role.strip():
        data["targetRole"] = _clean_optional_text(target_role)
    if profile is not None:
        for attr, key in (
            ("experience_years", "experienceYears"),
            ("work_authorization", "workAuthorization"),
            ("notice_period", "noticePeriod"),
            ("requires_sponsorship", "requiresSponsorship"),
            ("willing_to_relocate", "willingToRelocate"),
            ("remote_preference", "remotePreference"),
        ):
            val = getattr(profile, attr, None)
            if val is not None and str(val).strip():
                data[key] = _clean_optional_text(val) if isinstance(val, str) else val
    return data


def _build_master_cover_prompt(
    *,
    notes: str,
    profile_data: dict[str, Any],
    target_role: str | None,
    company: str | None,
    tone: str,
) -> str:
    role_list: list[str] = []
    if target_role and target_role.strip():
        role_list.append(target_role.strip())
    for role in profile_data.get("roles") or []:
        if role and str(role) not in role_list:
            role_list.append(str(role))
    target_roles = ", ".join(role_list)
    lines = [
        "You are an expert career coach. Based on the user profile and master resume below, generate a versatile, professional Master Cover Letter.",
        "",
        "Profile:",
        json.dumps(profile_data, indent=2, ensure_ascii=False),
        "",
        "Resume:",
        (notes or "").strip(),
        "",
        f"Target Role(s): {target_roles}",
    ]
    if company and company.strip():
        lines.append(f"Company: {company.strip()}")
    if target_role and target_role.strip():
        lines.append(f"Job Title: {target_role.strip()}")
    if tone:
        lines.append(f"Tone: {tone}")
    lines.extend(
        [
            "",
            "REQUIREMENTS:",
            "1. Strictly one full page (350-500 words).",
            "2. Modern structure: strong intro, value proposition, clear call-to-action.",
            "3. Highlight core strengths from the resume only.",
            "4. Use markdown formatting. No unfillable placeholders like [Company Name].",
            "5. Concise, authentic, highly readable.",
        ]
    )
    return "\n".join(lines)


def _build_cover_fix_prompt(cover_text: str, violations: list[str]) -> str:
    return (
        "The cover letter below has compliance issues:\n"
        + "\n".join(f"- {v}" for v in violations)
        + "\n\nRewrite fixing ONLY those issues.\n\n"
        f"### Letter to fix:\n{cover_text}\n\n"
        "Output only the fixed letter."
    )


def build_deterministic_master_cover(
    notes: str,
    *,
    target_role: str | None = None,
    company: str | None = None,
    tone: str | None = "professional",
    user: Any | None = None,
    profile: Any | None = None,
    master_content: dict[str, Any] | None = None,
) -> str:
    """Build a crisp, grounded master cover letter without an LLM (old CIOS output shape)."""
    role_clean = _normalize_whitespace(target_role or "")
    company_clean = _normalize_whitespace(company or "")
    tone_norm = (tone or "professional").strip().lower()
    if tone_norm not in _ALLOWED_TONES:
        tone_norm = "professional"

    contact = _collect_master_cover_contact(user=user, profile=profile, master_content=master_content)
    contact_values = {
        val.rstrip(".").lower()
        for key, val in contact.items()
        if key in ("name", "email", "phone", "location") and val
    }
    sentences: list[str] = []
    for sent in _clean_note_sentences(notes):
        low = sent.rstrip(".").lower()
        if "@" in sent or low in contact_values:
            continue
        if (
            re.match(r"^(?:https?://|www\.|linkedin\.com|github\.com)", sent, re.IGNORECASE)
            or re.search(r"\[[^\]]+\]\((?:mailto:|https?://)", sent, re.IGNORECASE)
        ):
            continue
        if re.fullmatch(r"[+\d\s().-]{7,}", sent.rstrip(".")):
            continue
        sentences.append(sent)
    skills = extract_skills_from_text(notes or "")
    name = contact.get("name", "")
    header = _format_master_cover_header(contact)

    salutation = f"Dear {company_clean} Hiring Team," if company_clean else "Dear Hiring Manager,"

    lead_fact = sentences[0].rstrip(".") if sentences else "My hands-on delivery background"
    if role_clean and company_clean:
        opening = f"{lead_fact} aligns directly with the {role_clean} role at {company_clean}."
    elif role_clean:
        opening = f"{lead_fact} aligns directly with the {role_clean} role."
    elif company_clean:
        opening = f"{lead_fact} aligns directly with the work your team is doing at {company_clean}."
    else:
        opening = f"{lead_fact} forms the core of my professional background."

    remaining = sentences[1:]
    body_paragraphs: list[str] = []
    if remaining:
        midpoint = max(1, (len(remaining) + 1) // 2)
        first_chunk = " ".join(remaining[:midpoint])
        second_chunk = " ".join(remaining[midpoint:])
        if first_chunk:
            body_paragraphs.append(first_chunk)
        if second_chunk:
            body_paragraphs.append(second_chunk)
    elif skills:
        body_paragraphs.append(
            f"My practical experience centers on {', '.join(skills[:6])}, focused on reliable delivery and measurable outcomes."
        )

    if tone_norm == "concise":
        closing = (
            f"I would welcome the opportunity to discuss how this background can support {company_clean or 'your team'}."
        )
        signoff = "Best regards,"
    elif tone_norm == "warm":
        closing = (
            f"Thank you for taking the time to review my background. I would be glad to speak further about contributing to {company_clean or 'your team'}."
        )
        signoff = "Warm regards,"
    else:
        closing = (
            f"Thank you for reviewing my background. I welcome the chance to discuss how these results can support {company_clean or 'your team'}."
        )
        signoff = "Kind regards,"

    sections: list[str] = []
    if header:
        sections.append(header)
    sections.append(salutation)
    sections.append(opening)
    sections.extend(body_paragraphs)
    sections.append(closing)
    sections.append(f"{signoff}\n{name}".strip() if name else signoff)
    return "\n\n".join(s for s in sections if s.strip())


_MASTER_COVER_SALUTATION_PREFIXES = (
    "dear ", "hello ", "hi ", "to whom it may concern",
    "sehr geehrte", "madame", "monsieur", "estimado", "estimada", "تحية طيبة",
)
_MASTER_COVER_SIGNOFF_PREFIXES = (
    "kind regards", "best regards", "warm regards", "sincerely", "yours truly",
    "yours sincerely", "regards", "respectfully", "thank you for your consideration",
    "mit freundlichen", "cordialement", "atentamente", "مع أطيب",
)


def _sanitize_cover_block(block: str) -> str:
    """Sanitize injected content while preserving intended line breaks (header/sign-off)."""
    kept_lines: list[str] = []
    for line in (block or "").splitlines():
        cleaned, _ = sanitize_text_injections(line)
        if cleaned.strip():
            kept_lines.append(cleaned.strip())
    return "\n".join(kept_lines)


def _is_master_cover_salutation(block: str) -> bool:
    low = _normalize_whitespace(block).lower()
    return any(low.startswith(prefix) for prefix in _MASTER_COVER_SALUTATION_PREFIXES)


def _is_master_cover_signoff(block: str) -> bool:
    low = _normalize_whitespace(block).lower()
    return any(low.startswith(prefix) for prefix in _MASTER_COVER_SIGNOFF_PREFIXES)


def _ground_master_cover_header(block: str, corpus: str) -> str:
    header_corpus = f"{corpus}\nLocation\nPhone\nEmail\nLinkedIn\nGitHub\nPortfolio"
    kept: list[str] = []
    for line in block.splitlines():
        line_clean = line.strip()
        if not line_clean:
            continue
        if find_ungrounded_facts(line_clean, header_corpus)["total"] == 0:
            kept.append(line_clean)
    return "\n".join(kept)


def _ground_master_cover_signoff(block: str, corpus: str) -> str:
    kept: list[str] = []
    for line in block.splitlines():
        line_clean = line.strip()
        if not line_clean:
            continue
        if _is_master_cover_signoff(line_clean) or find_ungrounded_facts(line_clean, corpus)["total"] == 0:
            kept.append(line_clean)
    return "\n".join(kept)


def _ground_master_cover_trailing_signoff(block: str, corpus: str) -> str:
    """Keep a short grounded candidate-name line that follows the sign-off."""
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if not lines or len(" ".join(lines)) > 120:
        return ""
    if all(find_ungrounded_facts(line, corpus)["total"] == 0 for line in lines):
        return "\n".join(lines)
    return ""


def _ground_llm_cover_letter(
    raw_text: str,
    baseline: str,
    source_text: str,
    *,
    target_role: str | None = None,
    company: str | None = None,
) -> tuple[str, bool]:
    """Strip prompt injections and ungrounded claims while preserving the old cover-letter layout."""
    corpus = build_ground_corpus(
        master_resume=source_text,
        job_title=target_role or "",
        job_company=company or "",
        profile={},
    )
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw_text or "") if p.strip()]
    cleaned_paras: list[str] = []
    for para in paragraphs:
        clean_block = _sanitize_cover_block(para)
        if clean_block:
            cleaned_paras.append(clean_block)

    salutation_idx = next(
        (idx for idx, para in enumerate(cleaned_paras) if _is_master_cover_salutation(para)),
        None,
    )
    signoff_idx = next(
        (
            idx
            for idx in range(len(cleaned_paras) - 1, -1, -1)
            if _is_master_cover_signoff(cleaned_paras[idx])
        ),
        None,
    )

    kept: list[str] = []
    seen_body = False
    for idx, block in enumerate(cleaned_paras):
        if salutation_idx is not None and idx < salutation_idx:
            header = _ground_master_cover_header(block, corpus)
            if header:
                kept.append(header)
            continue
        if salutation_idx is not None and idx == salutation_idx:
            kept.append(block)
            continue
        if signoff_idx is not None and idx == signoff_idx:
            signoff = _ground_master_cover_signoff(block, corpus)
            if signoff:
                kept.append(signoff)
            continue
        if signoff_idx is not None and idx > signoff_idx:
            trailing_signoff = _ground_master_cover_trailing_signoff(block, corpus)
            if trailing_signoff:
                kept.append(trailing_signoff)
            continue
        is_opening = not seen_body
        seen_body = True
        flat_block = re.sub(r"\s+", " ", block).strip()
        grounded_para, _ = strip_ungrounded_sentences(
            flat_block,
            corpus,
            fallback="",
            allow_target_role_in_opening=is_opening,
        )
        if grounded_para:
            kept.append(grounded_para)

    combined = "\n\n".join(kept).strip()
    if len(combined) < 80:
        return baseline, False
    return combined, True


def generate_master_cover_letter(
    db: Session,
    user: Any,
    *,
    notes: str,
    target_role: str | None = None,
    company: str | None = None,
    tone: str | None = "professional",
    profile: Any | None = None,
    master_content: dict[str, Any] | None = None,
    master_cover: str | None = None,
    return_dict: bool = False,
    litellm_fn: Any = None,
) -> tuple[str, bool] | dict[str, Any]:
    """Generate a grounded master cover letter using old CIOS template, rules, and auto-fix loop.

    Returns ``(content_text, used_llm)`` by default for backward compatibility, or a dict
    with ``cover_letter``, ``used_llm``, ``violations``, and ``early_exit_reason`` when
    ``return_dict=True``.
    """
    def _pack(
        text: str,
        used: bool,
        violations: list[str] | None = None,
        early_exit_reason: str | None = None,
    ) -> tuple[str, bool] | dict[str, Any]:
        if return_dict:
            return {
                "cover_letter": text,
                "used_llm": used,
                "violations": violations or None,
                "early_exit_reason": early_exit_reason,
            }
        return text, used

    baseline = build_deterministic_master_cover(
        notes,
        target_role=target_role,
        company=company,
        tone=tone,
        user=user,
        profile=profile,
        master_content=master_content,
    )
    source_text = _source_corpus_text(notes, master_content, user, profile)

    try:
        route = resolve_task_route(db, user, task="tailoring")
    except Exception:  # noqa: BLE001 — fall back deterministically if routing check fails
        route = {"status": "not_configured", "privacy_locked": False}

    route_status = str(route.get("status") or "")
    if route.get("privacy_locked") or route_status in ("not_configured", "blocked"):
        return _pack(baseline, False)

    tone_norm = (tone or "professional").strip().lower()
    if tone_norm not in _ALLOWED_TONES:
        tone_norm = "professional"

    profile_data = _master_cover_profile_data(
        notes=notes,
        master_content=master_content,
        user=user,
        profile=profile,
        target_role=target_role,
    )
    user_prompt = _build_master_cover_prompt(
        notes=notes,
        profile_data=profile_data,
        target_role=target_role,
        company=company,
        tone=tone_norm,
    )
    pii_source = dict(master_content or {})
    if not pii_source.get("name") and pii_source.get("fullName"):
        pii_source["name"] = pii_source["fullName"]
    if not pii_source.get("phone") and profile is not None:
        pii_source["phone"] = getattr(profile, "phone", "") or ""
    pii_values = _extract_pii_map(pii_source, user)
    cover_budget = _adaptive_token_budget(source_text, COVER_BASE_TOKENS)
    currency = _user_currency_code(db, user)

    def _record_cost(call_resp: dict[str, Any]) -> None:
        _record_llm_cost_run(
            db,
            user,
            kind="master_cover_builder",
            provider=call_resp.get("provider"),
            model=call_resp.get("model"),
            cost_usd=float(call_resp.get("costUsd") or 0.0),
            currency=currency,
        )

    try:
        resp = complete(
            db,
            user,
            task="tailoring",
            system_prompt=MASTER_COVER_SYSTEM_PROMPT,
            prompt=user_prompt,
            temperature=0.3,
            max_tokens=cover_budget,
            contains_resume=True,
            pii_values=pii_values,
            litellm_fn=litellm_fn,
        )
        cover_text = str(resp.get("content") or "").strip()
        if not cover_text:
            return _pack(baseline, False)
        _record_cost(resp)

        # Old CIOS validation + auto-fix loop (up to 2 retries after the initial draft).
        violations: list[str] = []
        early_exit_reason: str | None = None
        for attempt in range(3):
            violations = validate_master_cover_letter(cover_text, master_cover=master_cover)
            if not violations:
                break
            if attempt < 2:
                fix_prompt = _build_cover_fix_prompt(cover_text, violations)
                try:
                    fix_resp = complete(
                        db,
                        user,
                        task="tailoring",
                        system_prompt=MASTER_COVER_SYSTEM_PROMPT,
                        prompt=fix_prompt,
                        temperature=0.2,
                        max_tokens=cover_budget,
                        contains_resume=True,
                        pii_values=pii_values,
                        litellm_fn=litellm_fn,
                    )
                except (PrivacyLockError, LlmRouterError) as exc:
                    early_exit_reason = f"{type(exc).__name__}: {exc}"
                    log.warning(
                        "master_cover_fix_loop_early_exit",
                        attempt=attempt + 1,
                        error=type(exc).__name__,
                        reason=str(exc)[:200],
                    )
                    break
                except (RuntimeError, ValueError, KeyError, TypeError, TimeoutError, OSError) as exc:
                    early_exit_reason = f"{type(exc).__name__}: {exc}"
                    log.warning(
                        "master_cover_fix_loop_failed",
                        attempt=attempt + 1,
                        error=type(exc).__name__,
                    )
                    break
                fixed_text = str(fix_resp.get("content") or "").strip()
                if fixed_text:
                    _record_cost(fix_resp)
                    cover_text = fixed_text
                else:
                    break

        grounded_text, used_llm = _ground_llm_cover_letter(
            cover_text,
            baseline,
            source_text,
            target_role=target_role,
            company=company,
        )
        return _pack(grounded_text, used_llm, violations, early_exit_reason)
    except (PrivacyLockError, LlmRouterError, RuntimeError, ValueError, KeyError, TypeError, TimeoutError, OSError) as exc:
        log.info("master_cover_builder_fallback", error=type(exc).__name__)
        return _pack(baseline, False, early_exit_reason=f"{type(exc).__name__}: {exc}")

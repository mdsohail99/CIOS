"""Deterministic document-quality gates and publish rules (V2 parity)."""
from __future__ import annotations

import difflib
import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .fact_provenance import build_ground_corpus, find_ungrounded_facts, summarize

EVIDENCE_SCORE_SCALE = "percent"
MIN_DUP_WORDS = 6
NEAR_DUP_RATIO = 0.90
STRUCTURE_GRACE = 0.05
LENGTH_GRACE = 0.10
RESUME_MIN_WORDS = 400
RESUME_MAX_WORDS = 600
COVER_MIN_WORDS = 350
COVER_MAX_WORDS = 550
_MIN_RESUME_MASTER_WORDS_FOR_BUDGET = 120
_MIN_COVER_MASTER_WORDS_FOR_BUDGET = 80

_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u00ad-"
_SPACES = "\u00a0\u2007\u202f\u2009\u200a\u2002\u2003\t"

SIGNOFF_PHRASES = (
    "kind regards", "best regards", "warm regards", "sincerely",
    "yours truly", "yours sincerely", "regards", "respectfully",
    "thank you for your consideration",
    "mit freundlichen grüßen", "mit freundlichen grüssen", "freundliche grüße",
    "cordialement", "bien cordialement", "atentamente",
    "مع أطيب التحيات", "وتفضلوا بقبول فائق الاحترام",
)

FORBIDDEN_OPENERS = [
    "i am applying for",
    "i am writing to express my interest",
    "i am writing to apply",
    "i am writing to share",
    "i am thrilled to",
    "i am excited to apply",
    "i was delighted to see",
    "i am passionate about",
    "i believe i would be the perfect fit",
    "i believe i am the perfect fit",
    "i am confident that my skills",
    "please accept this application",
    "please accept my application",
    "it is with great enthusiasm",
    "it is with great pleasure",
]

FORBIDDEN_BUZZWORDS = [
    "leverage", "leveraging", "utilise", "utilize", "utilising", "utilizing",
    "unique blend", "unique perspective", "unique skill set",
    "diverse skill set", "robust", "seamless", "dynamic", "cutting-edge",
    "transformative", "mission-driven", "fast-paced environment",
    "proven track record", "results-driven", "strong alignment",
    "valuable contribution", "highly skilled", "excellent candidate",
    "strong fit", "valuable addition", "highly motivated",
    "committed to quality", "dedicated to excellence",
    "i am eager to",
]

RESUME_FORBIDDEN_PHRASES = [
    "leverage", "leveraging", "utilise", "utilize", "utilising", "utilizing",
    "unique blend", "unique perspective", "unique skill set",
    "diverse skill set", "robust", "seamless", "dynamic", "cutting-edge",
    "transformative", "mission-driven", "fast-paced environment",
    "proven track record", "results-driven", "strong alignment",
    "valuable contribution", "highly skilled", "excellent candidate",
    "strong fit", "valuable addition", "highly motivated",
    "committed to quality", "dedicated to excellence",
]

ABSOLUTE_CLAIM_WATCHWORDS = [
    "totally", "completely", "guaranteed", "guarantee",
    "perfectly", "flawless", "flawlessly",
]


def canonicalize_text(text: str) -> str:
    """Lowercase, fold unicode spaces/dashes, and collapse whitespace."""
    if not text:
        return ""
    out = unicodedata.normalize("NFKC", text)
    for ch in _SPACES:
        out = out.replace(ch, " ")
    for ch in _DASHES:
        if ch != "-":
            out = out.replace(ch, "-")
    out = re.sub(r"\s+", " ", out).strip()
    return out.lower()


def _fold_for_match(text: str) -> str:
    if not text:
        return ""
    out = unicodedata.normalize("NFKC", text)
    for ch in _SPACES:
        out = out.replace(ch, " ")
    for ch in _DASHES:
        out = out.replace(ch, " ")
    out = re.sub(r"[^\w\s]", " ", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out.lower()


def normalize_evidence_score(raw: float | None, scale: str | None = None) -> float | None:
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    if scale == "percent":
        result = value
    elif scale == "fraction":
        result = value * 100.0
    else:
        result = value * 100.0 if 0.0 < value < 1.0 else value
    return round(max(0.0, min(100.0, result)), 2)


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


_MD_MARKERS = "#*|>_`~-=\u2014\u2013"


def _content_words(text: str) -> list[str]:
    folded = canonicalize_text(text)
    for ch in _MD_MARKERS:
        folded = folded.replace(ch, " ")
    return [w for w in re.split(r"\s+", folded) if w and any(c.isalnum() for c in w)]


def export_parity_ok(markdown_text: str, exported_text: str, threshold: float = 0.7) -> bool:
    """True when exported DOCX/PDF shares enough content words with the Markdown."""
    if not (exported_text or "").strip():
        return False
    source = _content_words(markdown_text)
    if not source:
        return True
    exported = set(_content_words(exported_text))
    overlap = sum(1 for w in source if w in exported) / len(source)
    return overlap >= threshold


@dataclass
class QualityIssue:
    code: str
    message: str
    severity: str = "hard"
    source_block: str | None = None
    fix_guidance: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "source_block": self.source_block,
            "fix_guidance": self.fix_guidance,
        }


@dataclass
class QualityReport:
    document_type: str
    document_hash: str
    source_hash: str | None = None
    hard_issues: list[QualityIssue] = field(default_factory=list)
    soft_issues: list[QualityIssue] = field(default_factory=list)
    duplicate_groups: list[list[str]] = field(default_factory=list)
    required_context: dict[str, Any] = field(default_factory=dict)
    structure_match: bool = True
    fact_support: dict[str, Any] = field(default_factory=dict)
    banned_term_status: dict[str, Any] = field(default_factory=dict)
    export_parity: bool | None = None
    evidence_coverage_percent: float | None = None
    publishable: bool = False

    def to_manifest(self) -> dict[str, Any]:
        return {
            "document_type": self.document_type,
            "document_hash": self.document_hash,
            "source_hash": self.source_hash,
            "hard_issues": [i.to_dict() for i in self.hard_issues],
            "soft_issues": [i.to_dict() for i in self.soft_issues],
            "duplicate_groups": self.duplicate_groups,
            "required_context": self.required_context,
            "structure_match": self.structure_match,
            "fact_support": self.fact_support,
            "banned_term_status": self.banned_term_status,
            "export_parity": self.export_parity,
            "evidence_coverage_percent": self.evidence_coverage_percent,
            "evidence_score_scale": EVIDENCE_SCORE_SCALE,
            "publishable": self.publishable,
        }


def _blocks(document_type: str, text: str) -> list[str]:
    if not text:
        return []
    if document_type == "cover":
        return [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    return [line.strip() for line in text.splitlines() if line.strip()]


def _is_substantive(canonical_block: str) -> bool:
    return len(canonical_block.split()) >= MIN_DUP_WORDS


def _detect_duplicates(document_type: str, text: str) -> tuple[list[list[str]], list[str]]:
    blocks = _blocks(document_type, text)
    canonical = [(b, canonicalize_text(b)) for b in blocks]
    substantive = [(orig, canon) for (orig, canon) in canonical if _is_substantive(canon)]

    groups: list[list[str]] = []
    seen_exact: dict[str, list[str]] = {}
    for orig, canon in substantive:
        seen_exact.setdefault(canon, []).append(orig)
    for canon, originals in seen_exact.items():
        if len(originals) >= 2:
            groups.append([canon] + originals)

    flagged_near: list[str] = []
    for i in range(len(substantive)):
        for j in range(i + 1, len(substantive)):
            canon_i = substantive[i][1]
            canon_j = substantive[j][1]
            if canon_i == canon_j:
                continue
            ratio = difflib.SequenceMatcher(None, canon_i, canon_j).ratio()
            if ratio >= NEAR_DUP_RATIO:
                flagged_near.append(canon_i)
                groups.append([f"near-duplicate:{round(ratio, 2)}", substantive[i][0], substantive[j][0]])
    offending = [originals[0] for originals in seen_exact.values() if len(originals) >= 2]
    offending += flagged_near
    return groups, offending


def _count_h1(text: str) -> int:
    return sum(1 for line in text.splitlines() if re.match(r"^#\s+\S", line))


def _count_signoffs(text: str) -> int:
    count = 0
    for line in text.splitlines():
        canon = canonicalize_text(line).rstrip(",")
        if canon in SIGNOFF_PHRASES or any(canon.startswith(p) for p in SIGNOFF_PHRASES):
            count += 1
    return count


def _count_salutations(text: str) -> int:
    count = 0
    prefixes = (
        "dear ", "to whom it may concern", "sehr geehrte", "madame", "monsieur",
        "estimado", "estimada", "تحية طيبة",
    )
    for line in text.splitlines():
        canon = canonicalize_text(line).rstrip(",")
        if any(canon.startswith(p) for p in prefixes):
            count += 1
    return count


def _banned_terms(document_type: str, text: str) -> list[str]:
    canon = canonicalize_text(text)
    found: list[str] = []
    terms = RESUME_FORBIDDEN_PHRASES if document_type == "resume" else FORBIDDEN_BUZZWORDS
    for phrase in terms:
        if re.search(rf"\b{re.escape(phrase.lower())}\b", canon):
            found.append(phrase)
    if document_type == "cover":
        head = canon[:400]
        for phrase in FORBIDDEN_OPENERS:
            if phrase.lower() in head:
                found.append(phrase)
    seen: set[str] = set()
    unique: list[str] = []
    for term in found:
        if term not in seen:
            seen.add(term)
            unique.append(term)
    return unique


def resume_word_budget(master_resume: str | None) -> tuple[int, int]:
    """Return the (min, max) word count a tailored resume must stay within (±10% of master)."""
    if master_resume and master_resume.strip():
        m = len(master_resume.split())
        return int(m * (1.0 - LENGTH_GRACE)), int(m * (1.0 + LENGTH_GRACE))
    return (
        int(RESUME_MIN_WORDS * (1.0 - LENGTH_GRACE)),
        int(RESUME_MAX_WORDS * (1.0 + LENGTH_GRACE)),
    )


def cover_word_budget(master_cover: str | None) -> tuple[int, int]:
    """Return the (min, max) word count a tailored cover letter must stay within."""
    if master_cover and master_cover.strip():
        m = len(master_cover.split())
        return int(m * 0.5 * (1.0 - LENGTH_GRACE)), int(m * (1.0 + LENGTH_GRACE))
    return COVER_MIN_WORDS, COVER_MAX_WORDS + 100


def _within_grace(actual: int, expected: int) -> bool:
    tolerance = max(1, math.ceil(expected * STRUCTURE_GRACE))
    return abs(actual - expected) <= tolerance


def _resume_structure(text: str) -> dict[str, Any]:
    lines = text.splitlines()
    return {
        "headings": [line[3:].strip().upper() for line in lines if re.match(r"^##\s+\S", line)],
        "h1": sum(1 for line in lines if re.match(r"^#\s+\S", line)),
        "rules": sum(1 for line in lines if line.strip() == "---"),
        "bold_lines": sum(1 for line in lines if line.strip().startswith("**")),
        "bullets": sum(1 for line in lines if re.match(r"^[*\-]\s+", line.strip())),
        "table_rows": sum(1 for line in lines if line.strip().startswith("|") and line.strip().endswith("|")),
    }


def resume_structure_violations(candidate: str, master: str) -> list[str]:
    actual = _resume_structure(candidate)
    expected = _resume_structure(master)
    actual_headings = list(actual["headings"])
    expected_headings = list(expected["headings"])
    headings_ok = actual_headings == expected_headings
    if (
        not headings_ok
        and "SUMMARY" not in expected_headings
        and actual_headings.count("SUMMARY") == 1
        and [h for h in actual_headings if h != "SUMMARY"] == expected_headings
    ):
        headings_ok = True
    counts_match = all(
        _within_grace(actual[key], expected[key])
        for key in ("rules", "bold_lines", "bullets", "table_rows")
    )
    if headings_ok and actual["h1"] == expected["h1"] and counts_match:
        return []
    return ["resume structure does not match the master resume"]


_SALUTATION_PARA_RE = re.compile(
    r"^(?:dear\b|to whom it may concern\b|sehr geehrte\b|madame\b|monsieur\b|"
    r"estimad[oa]\b|تحية طيبة)",
    re.IGNORECASE,
)


def _merge_ungrounded(parts_prov: list[dict[str, Any]]) -> dict[str, Any]:
    tiers = (
        "technologies",
        "years",
        "numbers",
        "employers",
        "entities",
        "credentials_and_titles",
        "obfuscated",
    )
    merged: dict[str, Any] = {}
    total = 0
    for key in tiers:
        vals = sorted({v for p in parts_prov for v in (p.get(key) or [])})
        merged[key] = vals
        total += len(vals)
    merged["total"] = total
    return merged


def _fact_support(
    document_type: str,
    candidate: str,
    master: str,
    target_company: str | None,
    target_role: str | None,
    target_language: str = "en",
) -> dict[str, Any]:
    if not master:
        return {"checked": False, "total": 0}
    try:
        corpus = build_ground_corpus(
            master_resume=master if document_type == "resume" else "",
            master_cover=master if document_type == "cover" else "",
            job_title=target_role or "",
            job_company=target_company or "",
            profile={},
        )
        if document_type == "cover":
            paras = [p.strip() for p in re.split(r"\n\s*\n", candidate or "") if p.strip()]
            sal_idx = next(
                (i for i, p in enumerate(paras) if _SALUTATION_PARA_RE.match(p)),
                None,
            )
            opening_idx = (
                (sal_idx + 1)
                if (sal_idx is not None and sal_idx + 1 < len(paras))
                else (0 if paras else None)
            )
            checks = [
                find_ungrounded_facts(
                    p,
                    corpus,
                    target_language=target_language,
                    allow_target_role_in_opening=(idx == opening_idx),
                )
                for idx, p in enumerate(paras)
            ]
            prov = _merge_ungrounded(checks)
        else:
            prov = find_ungrounded_facts(candidate, corpus, target_language=target_language)
        return {
            "checked": True,
            "total": prov.get("total", 0),
            "summary": summarize(prov),
            "detail": {
                k: prov.get(k)
                for k in ("technologies", "years", "numbers", "employers", "entities", "credentials_and_titles")
            },
        }
    except Exception:  # noqa: BLE001 — never crash quality gate
        return {"checked": False, "total": 0, "error": "provenance unavailable"}


def assess_document(
    *,
    document_type: str,
    candidate_text: str,
    master_text: str | None = None,
    target_company: str | None = None,
    target_role: str | None = None,
    evidence_score: float | None = None,
    evidence_scale: str | None = None,
    exported_text: str | None = None,
    target_language: str = "en",
) -> QualityReport:
    """Build a deterministic QualityReport for one tailored resume or cover letter."""
    if document_type not in ("resume", "cover"):
        raise ValueError(f"invalid document_type: {document_type}")

    candidate_text = candidate_text or ""
    hard: list[QualityIssue] = []
    soft: list[QualityIssue] = []

    dup_groups, offending = _detect_duplicates(document_type, candidate_text)
    for block in offending:
        hard.append(QualityIssue(
            code="DUPLICATE_BLOCK",
            message="Duplicated content block detected.",
            severity="hard",
            source_block=block[:200],
            fix_guidance="Remove the repeated block so it appears once.",
        ))

    if _count_h1(candidate_text) > 1:
        hard.append(QualityIssue(
            code="DUPLICATE_CANDIDATE_HEADING",
            message="More than one candidate H1 heading.",
            severity="hard",
            fix_guidance="Keep exactly one '# Name' heading.",
        ))

    if document_type == "cover":
        salutations = _count_salutations(candidate_text)
        if salutations > 1:
            hard.append(QualityIssue(
                code="DUPLICATE_SALUTATION",
                message=f"Found {salutations} salutations; expected one.",
                severity="hard",
                fix_guidance="Keep one salutation.",
            ))
        signoffs = _count_signoffs(candidate_text)
        if signoffs > 1:
            hard.append(QualityIssue(
                code="DUPLICATE_SIGNOFF",
                message=f"Found {signoffs} sign-offs; expected one.",
                severity="hard",
                fix_guidance="Keep one closing sign-off.",
            ))

    candidate_fold = _fold_for_match(candidate_text)
    company_present: bool | None = (_fold_for_match(target_company) in candidate_fold) if target_company else None
    role_present: bool | None = (_fold_for_match(target_role) in candidate_fold) if target_role else None

    if document_type == "cover":
        if target_company and company_present is False:
            hard.append(QualityIssue(
                code="MISSING_TARGET_COMPANY",
                message=f"The cover letter does not name '{target_company}'.",
                severity="hard",
                fix_guidance=f"Name '{target_company}' explicitly.",
            ))
        if target_role and role_present is False:
            hard.append(QualityIssue(
                code="MISSING_TARGET_ROLE",
                message=f"The cover letter does not name '{target_role}'.",
                severity="hard",
                fix_guidance=f"Name the role '{target_role}'.",
            ))
        required_context: dict[str, Any] = {
            "company": bool(company_present),
            "role": bool(role_present),
            "enforced": True,
        }
    else:
        required_context = {
            "company": bool(company_present) if company_present is not None else None,
            "role": bool(role_present) if role_present is not None else None,
            "enforced": False,
        }

    terms = _banned_terms(document_type, candidate_text)
    banned_term_status = {"clean": not terms, "terms": terms}
    for term in terms:
        hard.append(QualityIssue(
            code="BANNED_TERM",
            message=f"Forbidden term present: '{term}'.",
            severity="hard",
            source_block=term,
            fix_guidance=f"Rewrite without '{term}'.",
        ))

    canon = canonicalize_text(candidate_text)
    for word in ABSOLUTE_CLAIM_WATCHWORDS:
        if re.search(rf"\b{re.escape(word)}\b", canon):
            soft.append(QualityIssue(
                code="ABSOLUTE_CLAIM",
                message=f"Review for an unsupported absolute claim: '{word}'.",
                severity="soft",
                source_block=word,
                fix_guidance="Soften or substantiate the claim.",
            ))

    placeholders = (
        ("[company name]", "[job title]", "[hiring manager]")
        if document_type == "cover"
        else ("[company name]", "[job title]", "[your name]", "[date]")
    )
    lowered_text = candidate_text.lower()
    for placeholder in placeholders:
        if placeholder in lowered_text:
            hard.append(QualityIssue(
                code="UNFILLED_PLACEHOLDER",
                message=f"Contains an unfilled placeholder: '{placeholder}'.",
                severity="hard",
                source_block=placeholder,
                fix_guidance="Replace or remove the unfilled template placeholder.",
            ))

    if document_type == "resume":
        for line in candidate_text.splitlines():
            stripped = line.strip()
            if "## " in stripped and not stripped.startswith("## "):
                hard.append(QualityIssue(
                    code="MALFORMED_HEADING",
                    message="Malformed heading: every section heading must start on its own line.",
                    severity="hard",
                    source_block=stripped[:200],
                    fix_guidance="Put each '## ' section heading at the start of its own line.",
                ))
                break

    structure_match = True
    if master_text:
        if document_type == "resume":
            problems = resume_structure_violations(candidate_text, master_text)
            structure_match = not problems
            if problems:
                hard.append(QualityIssue(
                    code="STRUCTURE_MISMATCH",
                    message="Resume structure does not match the master resume.",
                    severity="hard",
                    fix_guidance="Keep master headings, bullets, and table rows intact.",
                ))
        else:
            structure_match = _count_salutations(candidate_text) <= 1 and _count_signoffs(candidate_text) <= 1

    # --- word-count budget vs master (realistic-length documents) ----------
    if master_text:
        cand_words = len(candidate_text.split())
        master_words = len(master_text.split())
        if document_type == "resume" and master_words >= _MIN_RESUME_MASTER_WORDS_FOR_BUDGET:
            floor, ceiling = resume_word_budget(master_text)
            if cand_words < floor:
                hard.append(QualityIssue(
                    code="WORD_BUDGET",
                    message=f"Tailored resume too short: {cand_words} words (min {floor} for {master_words}-word master).",
                    severity="hard",
                    fix_guidance=f"Restore grounded detail from master to reach {floor}-{ceiling} words.",
                ))
            elif cand_words > ceiling:
                hard.append(QualityIssue(
                    code="WORD_BUDGET",
                    message=f"Tailored resume too long: {cand_words} words (max {ceiling} for {master_words}-word master).",
                    severity="hard",
                    fix_guidance=f"Tighten verbose wording to stay within {floor}-{ceiling} words.",
                ))
        elif document_type == "cover" and master_words >= _MIN_COVER_MASTER_WORDS_FOR_BUDGET:
            floor, ceiling = cover_word_budget(master_text)
            if cand_words < floor:
                hard.append(QualityIssue(
                    code="WORD_BUDGET",
                    message=f"Cover letter too short: {cand_words} words (min {floor}).",
                    severity="hard",
                    fix_guidance=f"Expand grounded evidence paragraphs to reach {floor}-{ceiling} words.",
                ))
            elif cand_words > ceiling:
                hard.append(QualityIssue(
                    code="WORD_BUDGET",
                    message=f"Cover letter too long: {cand_words} words (max {ceiling}).",
                    severity="hard",
                    fix_guidance=f"Trim redundant sentences to stay under {ceiling} words.",
                ))

    fact_support = _fact_support(
        document_type,
        candidate_text,
        master_text or "",
        target_company,
        target_role,
        target_language=target_language,
    )
    if fact_support.get("checked") and fact_support.get("total", 0) > 0:
        hard.append(QualityIssue(
            code="UNSUPPORTED_FACT",
            message=f"Unsupported hard facts not grounded in master: {fact_support.get('summary')}.",
            severity="hard",
            fix_guidance="Remove or replace ungrounded employers, dates, metrics, or technologies.",
        ))

    export_parity: bool | None = None
    if exported_text is not None:
        export_parity = export_parity_ok(candidate_text, exported_text)
        if not export_parity:
            hard.append(QualityIssue(
                code="EXPORT_PARITY_MISMATCH",
                message="Exported document diverges from source Markdown.",
                severity="hard",
                fix_guidance="Re-export from the verified source.",
            ))

    return QualityReport(
        document_type=document_type,
        document_hash=_sha256_text(candidate_text),
        source_hash=_sha256_text(master_text) if master_text else None,
        hard_issues=hard,
        soft_issues=soft,
        duplicate_groups=dup_groups,
        required_context=required_context,
        structure_match=structure_match,
        fact_support=fact_support,
        banned_term_status=banned_term_status,
        export_parity=export_parity,
        evidence_coverage_percent=normalize_evidence_score(evidence_score, evidence_scale),
        publishable=len(hard) == 0,
    )


def remediation_text(report: QualityReport) -> str:
    if report.publishable:
        return ""
    return "\n".join(
        f"- [{i.code}] {i.message}" + (f" (fix: {i.fix_guidance})" if i.fix_guidance else "")
        for i in report.hard_issues
    )

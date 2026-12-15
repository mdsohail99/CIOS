"""SQLAlchemy-backed Q&A Memory service (replaces V2 SQLite/ChromaDB QARagMemory).

Stores recurring application question answers strictly inside ``qa_memories``,
scoped by ``(user_id, profile_id)``, using ``rapidfuzz`` matching + V2 antonym
and sensitive-topic guards + hard safety refusal before any DB write.
"""
from __future__ import annotations

import hashlib
import re
import uuid

from rapidfuzz import fuzz
from sqlalchemy import case
from sqlalchemy.orm import Session

from ....core.redaction import redact_text
from ....models.models import QaMemory

_ALLOWED_SOURCES = frozenset({"user", "chat", "takeover", "profile"})

# ── Hard Safety Refusal Patterns ─────────────────────────────────────────────

_SECRET_REFUSAL_RE = re.compile(
    r"(?:"
    r"\b(?:password|passphrase|secret[\s_-]*key)\b"
    r"|\b(?:api|access|auth|refresh)[\s_-]*(?:key|token|secret)\b"
    r"|bearer\s+[A-Za-z0-9._~+/=-]{4,}"
    r"|set-cookie\s*:"
    r"|sk-or-[A-Za-z0-9._-]{4,}"
    r"|sk-ant-[A-Za-z0-9._-]{4,}"
    r"|sk-[A-Za-z0-9._-]{4,}"
    r"|AIza[A-Za-z0-9_-]{8,}"
    r"|gh[pousr]_[A-Za-z0-9_]{8,}"
    r"|xox[baprs]-[A-Za-z0-9-]{6,}"
    r")",
    re.IGNORECASE,
)
_OTP_REFUSAL_RE = re.compile(
    r"\b(?:otp|one[- ]?time(?:\s+(?:passcode|password|code))?|verification\s+code|"
    r"auth(?:entication)?\s+code|security\s+code|security\s+pin|pin\s+code|pin\s*[:=]|"
    r"2fa|mfa|totp)\b",
    re.IGNORECASE,
)
_SSN_TAX_REFUSAL_RE = re.compile(
    r"(?:\b\d{3}-\d{2}-\d{4}\b|\b(?:ssn|social\s+security(?:\s+number)?|tfn|tax\s+file\s+number)\b)",
    re.IGNORECASE,
)
_DOB_REFUSAL_RE = re.compile(
    r"\b(?:dob|date\s+of\s+birth|birth\s*date|birthday)\b",
    re.IGNORECASE,
)
_CAPTCHA_BYPASS_REFUSAL_RE = re.compile(
    r"(?:\b(?:click|bypass|evade|circumvent|defeat|crack|solve|auto[-_ ]?solve)\b.{0,30}"
    r"\b(?:captcha|recaptcha|hcaptcha|turnstile|anti[-_ ]?bot|cloudflare)\b"
    r"|\b(?:2captcha|anticaptcha|anti[-_ ]?captcha|capsolver|deathbycaptcha)\b)",
    re.IGNORECASE,
)
_FINANCIAL_REFUSAL_RE = re.compile(
    r"(?:"
    r"\b(?:bank\s+account(?:\s+number)?|account\s+number|routing\s+number|aba\s+number|"
    r"iban|bsb(?:\s+number|\s+code)?|sort\s+code|"
    r"(?:credit|debit)\s+card(?:\s+number)?|card\s+number|cvv|cvc)\b"
    r"|\b(?:\d{4}[-\s]){3}\d{4}\b"
    r")",
    re.IGNORECASE,
)

# ── Antonym & Sensitive-Topic Guards (ported from V2 qa_rag.py) ──────────────

_ANTONYM_GROUPS = (
    (
        {"desired", "expected", "target", "expectations", "expectation", "seeking"},
        {"current", "present", "previous", "last", "prior"},
    ),
    (
        {"authorized", "legally", "eligible", "able", "willing", "available"},
        {"unauthorized", "illegally", "ineligible", "unable", "unwilling", "unavailable"},
    ),
    (
        {"authorized", "legally", "eligible"},
        {"sponsorship", "sponsor", "require"},
    ),
    (
        {"hour", "hourly", "hr"},
        {"year", "yearly", "annual", "annually", "yr"},
    ),
    (
        {"hour", "hourly", "hr"},
        {"month", "monthly", "mo"},
    ),
    (
        {"month", "monthly", "mo"},
        {"year", "yearly", "annual", "annually", "yr"},
    ),
)
_NEGATION_TOKENS = frozenset({"no", "not", "never", "without", "non", "dont", "cannot", "cant"})
_SUB_ANNUAL_PERIOD_GROUPS = (
    frozenset({"hour", "hourly", "hr"}),
    frozenset({"month", "monthly", "mo"}),
    frozenset({"week", "weekly", "wk"}),
    frozenset({"day", "daily"}),
)
_SENSITIVE_CATEGORIES = frozenset({"salary", "visa", "disability", "veteran", "diversity"})
_SENSITIVE_TOPIC_TOKENS = frozenset(
    {
        "salary",
        "compensation",
        "pay",
        "rate",
        "wage",
        "visa",
        "sponsorship",
        "sponsor",
        "authorized",
        "authorization",
        "citizen",
        "citizenship",
        "disability",
        "disabled",
        "veteran",
        "military",
        "gender",
        "race",
        "ethnicity",
        "hispanic",
        "clearance",
        "felony",
        "conviction",
    }
)
_BASIC_STOPWORDS = frozenset(
    {"what", "is", "are", "your", "do", "you", "have", "a", "an", "the", "in", "for", "to"}
)


def normalize_text(text: str) -> str:
    lowered = (text or "").lower().strip()
    lowered = re.sub(r"[^\w\s]", "", lowered)
    lowered = re.sub(r"\s+", " ", lowered)
    return lowered.strip()


def compute_question_hash(question_text: str) -> str:
    return hashlib.sha256(normalize_text(question_text).encode("utf-8")).hexdigest()[:32]


def is_sensitive_field_label(text: str) -> bool:
    """True when a screening field label/key asks for secrets, OTPs, tax/ID numbers, DOB, or bank/card details."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return bool(
        redact_text(cleaned) != cleaned
        or _SECRET_REFUSAL_RE.search(cleaned)
        or _OTP_REFUSAL_RE.search(cleaned)
        or _SSN_TAX_REFUSAL_RE.search(cleaned)
        or _DOB_REFUSAL_RE.search(cleaned)
        or _FINANCIAL_REFUSAL_RE.search(cleaned)
    )


def _assert_safe_qa_content(question: str, answer: str) -> None:
    """Reject passwords, API keys, OTP/2FA, SSN/TFN, DOB, financial/bank details, or CAPTCHA-bypass instructions before DB write."""
    q_clean = (question or "").strip()
    a_clean = (answer or "").strip()
    if not q_clean or not a_clean:
        raise ValueError("Both question and answer must be non-empty")
    combined = f"{q_clean}\n{a_clean}"
    if redact_text(combined) != combined or _SECRET_REFUSAL_RE.search(combined):
        raise ValueError("Refused to store password, API key, or authentication token in Q&A memory")
    if _OTP_REFUSAL_RE.search(combined):
        raise ValueError("Refused to store one-time verification code, OTP, PIN, or MFA secret in Q&A memory")
    if _SSN_TAX_REFUSAL_RE.search(combined):
        raise ValueError("Refused to store SSN or tax identifier in Q&A memory")
    if _DOB_REFUSAL_RE.search(combined):
        raise ValueError("Refused to store date of birth in Q&A memory")
    if _FINANCIAL_REFUSAL_RE.search(combined):
        raise ValueError("Refused to store bank account or payment card details in Q&A memory")
    if _CAPTCHA_BYPASS_REFUSAL_RE.search(combined):
        raise ValueError("Refused to store CAPTCHA or anti-bot bypass instructions in Q&A memory")


def _antonym_conflict(norm_a: str, norm_b: str) -> bool:
    tokens_a, tokens_b = set(norm_a.split()), set(norm_b.split())
    if bool(tokens_a & _NEGATION_TOKENS) != bool(tokens_b & _NEGATION_TOKENS):
        return True
    for sub_group in _SUB_ANNUAL_PERIOD_GROUPS:
        if bool(tokens_a & sub_group) != bool(tokens_b & sub_group):
            return True
    for group_a, group_b in _ANTONYM_GROUPS:
        if (tokens_a & group_a and tokens_b & group_b) or (
            tokens_a & group_b and tokens_b & group_a
        ):
            return True
    return False


def _canon_meaningful(tokens: set[str]) -> set[str]:
    out: set[str] = set()
    for tok in tokens:
        if tok in _BASIC_STOPWORDS:
            continue
        if tok == "expectations":
            tok = "expectation"
        out.add(tok)
    return out


def _similarity(stored_q: str, query_q: str) -> float:
    if stored_q == query_q:
        return 1.0
    ratio = fuzz.ratio(stored_q, query_q) / 100.0
    partial = fuzz.token_set_ratio(stored_q, query_q) / 100.0
    tokens_a, tokens_b = set(stored_q.split()), set(query_q.split())
    jaccard = (len(tokens_a & tokens_b) / len(tokens_a | tokens_b)) if (tokens_a and tokens_b) else 0.0
    score = max(ratio, jaccard)
    meaningful_a = _canon_meaningful(tokens_a)
    meaningful_b = _canon_meaningful(tokens_b)
    if (
        meaningful_a
        and meaningful_b
        and len(meaningful_a & meaningful_b) >= 2
        and (meaningful_a <= meaningful_b or meaningful_b <= meaningful_a)
    ) or (
        tokens_a
        and tokens_b
        and len(tokens_a & tokens_b) >= 2
        and (tokens_a <= tokens_b or tokens_b <= tokens_a)
    ):
        score = max(score, min(1.0, max(ratio + 0.15, partial * 0.95)))
    return score


def _acceptable_match(row: QaMemory, stored_q: str, query_q: str) -> bool:
    if _antonym_conflict(stored_q, query_q):
        return False
    tokens_all = set(stored_q.split()) | set(query_q.split())
    is_sensitive = (
        (row.field_category or "").strip().lower() in _SENSITIVE_CATEGORIES
        or bool(tokens_all & _SENSITIVE_TOPIC_TOKENS)
    )
    if not is_sensitive:
        return True
    meaningful_stored = _canon_meaningful(set(stored_q.split()))
    meaningful_query = _canon_meaningful(set(query_q.split()))
    return bool(meaningful_stored) and meaningful_stored == meaningful_query


def list_memories(
    db: Session,
    user_id: str,
    *,
    profile_id: str | None = None,
    category: str | None = None,
) -> list[QaMemory]:
    """List Q&A memories strictly scoped to ``user_id`` (and ``profile_id`` + global when given)."""
    query = db.query(QaMemory).filter(QaMemory.user_id == str(user_id))
    if profile_id is not None:
        query = query.filter(
            (QaMemory.profile_id == str(profile_id)) | (QaMemory.profile_id.is_(None))
        )
        query = query.order_by(
            case((QaMemory.profile_id == str(profile_id), 0), else_=1),
            QaMemory.updated_at.desc(),
        )
    else:
        query = query.order_by(QaMemory.updated_at.desc())
    if category is not None and category.strip():
        query = query.filter(QaMemory.field_category == category.strip())
    return list(query.all())


def save_memory(
    db: Session,
    user_id: str,
    question: str,
    answer: str,
    *,
    profile_id: str | None = None,
    category: str = "general",
    source: str = "user",
    confidence: float = 1.0,
) -> QaMemory:
    """Validate and upsert a Q&A memory scoped by ``(user_id, profile_id, question_hash)``."""
    _assert_safe_qa_content(question, answer)
    src = (source or "user").strip().lower()
    if src not in _ALLOWED_SOURCES:
        raise ValueError(f"Unsupported qa_memory source: {source!r}")
    conf = max(0.0, min(1.0, float(confidence)))

    q_clean = question.strip()
    a_clean = answer.strip()
    cat_clean = (category or "general").strip()[:64] or "general"
    pid = str(profile_id) if profile_id else None
    qhash = compute_question_hash(q_clean)

    q = db.query(QaMemory).filter(
        QaMemory.user_id == str(user_id),
        QaMemory.question_hash == qhash,
    )
    if pid is None:
        q = q.filter(QaMemory.profile_id.is_(None))
    else:
        q = q.filter(QaMemory.profile_id == pid)
    existing = q.first()

    if existing is not None:
        existing.question_text = q_clean
        existing.answer_text = a_clean
        existing.field_category = cat_clean
        existing.source = src
        existing.confidence = conf
        db.commit()
        db.refresh(existing)
        return existing

    row = QaMemory(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        profile_id=pid,
        question_hash=qhash,
        question_text=q_clean,
        answer_text=a_clean,
        field_category=cat_clean,
        source=src,
        confidence=conf,
        use_count=0,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_memory(
    db: Session,
    user_id: str,
    memory_id: str,
    *,
    answer: str | None = None,
    category: str | None = None,
    question: str | None = None,
) -> QaMemory | None:
    """Update an existing Q&A memory owned by ``user_id`` after running hard safety validation."""
    row = (
        db.query(QaMemory)
        .filter(QaMemory.id == str(memory_id), QaMemory.user_id == str(user_id))
        .first()
    )
    if row is None:
        return None
    next_q = question.strip() if question is not None else row.question_text
    next_a = answer.strip() if answer is not None else row.answer_text
    _assert_safe_qa_content(next_q, next_a)

    if question is not None:
        row.question_text = next_q
        row.question_hash = compute_question_hash(next_q)
    if answer is not None:
        row.answer_text = next_a
    if category is not None and category.strip():
        row.field_category = category.strip()[:64]
    db.commit()
    db.refresh(row)
    return row


def delete_memory(db: Session, user_id: str, memory_id: str) -> bool:
    """Delete a Q&A memory owned by ``user_id``. Returns False when absent or unowned."""
    row = (
        db.query(QaMemory)
        .filter(QaMemory.id == str(memory_id), QaMemory.user_id == str(user_id))
        .first()
    )
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def lookup_memory(
    db: Session,
    user_id: str,
    question: str,
    *,
    profile_id: str | None = None,
    min_score: float = 0.72,
    bump_use: bool = False,
) -> tuple[QaMemory, float] | None:
    """Find best matching Q&A memory for ``(user_id, profile_id)`` via rapidfuzz + antonym guards."""
    query_norm = normalize_text(question)
    if not query_norm:
        return None

    pid = str(profile_id) if profile_id else None
    all_rows = list_memories(db, user_id, profile_id=pid)
    if not all_rows:
        return None

    def _pick(rows: list[QaMemory]) -> tuple[QaMemory, float] | None:
        best_row: QaMemory | None = None
        best_score = 0.0
        for row in rows:
            if not (row.answer_text or "").strip():
                continue
            stored_norm = normalize_text(row.question_text)
            if not stored_norm:
                continue
            score = _similarity(stored_norm, query_norm)
            if not _acceptable_match(row, stored_norm, query_norm):
                continue
            if score >= min_score and score > best_score:
                best_score = score
                best_row = row
        if best_row is None:
            return None
        return best_row, round(best_score, 4)

    hit: tuple[QaMemory, float] | None = None
    if pid is not None:
        prof_rows = [r for r in all_rows if r.profile_id == pid]
        glob_rows = [r for r in all_rows if r.profile_id is None]
        hit = _pick(prof_rows) or _pick(glob_rows)
    else:
        glob_rows = [r for r in all_rows if r.profile_id is None]
        hit = _pick(glob_rows)

    if hit is not None and bump_use:
        row, _score = hit
        row.use_count = int(row.use_count or 0) + 1
        db.commit()
        db.refresh(row)
    return hit

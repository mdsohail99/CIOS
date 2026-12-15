"""Batched mid-apply screening Q&A InputRequest service (Phase 7.1).

Stores unresolved required screening questions in ``agent_input_requests`` scoped
strictly to ``user_id`` (and optional ``profile_id`` / ``run_id`` / ``application_id``).
Every submitted answer passes through ``qa_memory``'s hard safety refusal guard
before any DB write so passwords, API keys, tokens, OTPs, SSN/tax IDs, DOB, and
CAPTCHA-bypass instructions are refused atomically and never persisted.
"""
from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from ....models.models import AgentInputRequest
from . import qa_memory

_COMPANY_SPECIFIC_RE = re.compile(
    r"\b(?:"
    r"this\s+(?:company|organization|organisation|role|position|job|team)|"
    r"our\s+(?:company|team|mission|values|products?)|"
    r"why\s+(?:do\s+you\s+want|are\s+you\s+interested|did\s+you\s+apply|us)\b|"
    r"(?:previously|ever)\s+worked\s+(?:at|for|with)|"
    r"former\s+employee|"
    r"referred\s+by|referral\s*(?:name|code)|who\s+referred|"
    r"earliest\s+start\s+date"
    r")\b",
    re.IGNORECASE,
)

_ONE_OFF_CONSENT_RE = re.compile(
    r"\b(?:"
    r"i\s+(?:agree|accept|certify|confirm|acknowledge|consent|attest)|"
    r"privacy\s*(?:policy|notice)|"
    r"terms\s*(?:and\s+conditions|of\s+(?:use|service))|"
    r"signature|sign\s+here"
    r")\b",
    re.IGNORECASE,
)

_DECLINE_VALUES = frozenset(
    {
        "prefer not to say",
        "prefer not to answer",
        "decline to self-identify",
        "decline to answer",
        "decline",
        "skip",
    }
)


class InputRequestStateError(ValueError):
    """Raised when an input request is not in a valid state for the requested action."""


def _slugify_key(label: str, idx: int) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")
    return (slug[:64] or f"question_{idx}")


def _clean_options(raw_opts: Any) -> list[str]:
    if not isinstance(raw_opts, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_opts:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("label") or item.get("value") or "").strip()
        else:
            text = str(item or "").strip()
        if not text:
            continue
        low = text.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(text[:120])
        if len(out) >= 30:
            break
    return out


def normalize_questions(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sanitize and deduplicate a batch of screening questions."""
    normalized: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_labels: set[str] = set()
    for idx, raw in enumerate(questions or [], start=1):
        if not isinstance(raw, dict):
            continue
        ftype = str(raw.get("type") or raw.get("fieldType") or raw.get("field_type") or "text").strip().lower()
        if ftype == "password":
            continue
        label = re.sub(r"\s+", " ", str(raw.get("label") or raw.get("question") or "")).strip()[:200]
        raw_key = str(
            raw.get("field_key")
            or raw.get("fieldKey")
            or raw.get("id")
            or raw.get("name")
            or ""
        ).strip()
        if not label and not raw_key:
            continue
        if not label:
            label = raw_key
        if qa_memory.is_sensitive_field_label(label) or qa_memory.is_sensitive_field_label(raw_key):
            continue
        field_key = (raw_key or _slugify_key(label, idx))[:100]
        if field_key.lower() in seen_keys or label.lower() in seen_labels:
            continue
        seen_keys.add(field_key.lower())
        seen_labels.add(label.lower())
        normalized.append(
            {
                "field_key": field_key,
                "label": label,
                "type": ftype or "text",
                "options": _clean_options(raw.get("options")),
                "required": bool(raw.get("required", True)),
            }
        )
    return normalized


def _infer_category(question: str) -> str:
    low = (question or "").lower()
    if any(w in low for w in ("sponsor", "visa", "authorized", "authorization", "citizen", "work rights")):
        return "work_authorization"
    if any(w in low for w in ("salary", "compensation", "pay", "hourly", "rate")):
        return "compensation"
    if any(w in low for w in ("notice", "available", "start date", "availability")):
        return "availability"
    if "relocat" in low:
        return "relocation"
    if any(w in low for w in ("veteran", "disability", "gender", "race", "ethnicity", "pronoun")):
        return "eeo"
    return "general"


def _is_learnable_for_memory(question: str, answer: str) -> bool:
    q = (question or "").strip()
    a = (answer or "").strip()
    if len(q) < 3 or not a:
        return False
    if a.lower() in _DECLINE_VALUES:
        return False
    return not (_COMPANY_SPECIFIC_RE.search(q) or _ONE_OFF_CONSENT_RE.search(q))


def create_input_request(
    db: Session,
    user_id: str,
    questions: list[dict[str, Any]],
    *,
    profile_id: str | None = None,
    run_id: str | None = None,
    application_id: str | None = None,
    job_id: str | None = None,
    job_title: str | None = None,
    ats_family: str | None = None,
) -> AgentInputRequest:
    """Create (or deduplicate) a pending batched ``AgentInputRequest`` for ``user_id``."""
    uid = str(user_id)
    cleaned = normalize_questions(questions)
    if not cleaned:
        raise ValueError("At least one non-password screening question is required")

    new_labels = [q["label"].lower() for q in cleaned]
    existing_q = db.query(AgentInputRequest).filter(
        AgentInputRequest.user_id == uid,
        AgentInputRequest.status == "pending",
    )
    if run_id:
        existing_rows = existing_q.filter(AgentInputRequest.run_id == str(run_id)).order_by(
            AgentInputRequest.created_at.desc()
        ).all()
    elif application_id:
        existing_rows = existing_q.filter(
            AgentInputRequest.application_id == str(application_id)
        ).order_by(AgentInputRequest.created_at.desc()).all()
    else:
        existing_rows = []

    for existing in existing_rows:
        old_labels = [
            str(q.get("label") or "").lower()
            for q in (existing.questions or [])
            if isinstance(q, dict)
        ]
        if old_labels == new_labels:
            return existing
        if run_id and existing.run_id == str(run_id):
            existing.status = "expired"

    row = AgentInputRequest(
        id=str(uuid.uuid4()),
        user_id=uid,
        profile_id=str(profile_id) if profile_id else None,
        run_id=str(run_id)[:120] if run_id else None,
        application_id=str(application_id) if application_id else None,
        job_id=str(job_id) if job_id else None,
        job_title=(str(job_title).strip()[:300] if job_title else None),
        ats_family=(str(ats_family).strip()[:64] if ats_family else None),
        questions=cleaned,
        answers=None,
        status="pending",
        channel_notified=False,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_pending_input_requests(
    db: Session,
    user_id: str,
    *,
    run_id: str | None = None,
    application_id: str | None = None,
) -> list[AgentInputRequest]:
    """List pending screening Q&A requests strictly owned by ``user_id``."""
    query = db.query(AgentInputRequest).filter(
        AgentInputRequest.user_id == str(user_id),
        AgentInputRequest.status == "pending",
    )
    if run_id is not None and str(run_id).strip():
        query = query.filter(AgentInputRequest.run_id == str(run_id).strip())
    if application_id is not None and str(application_id).strip():
        query = query.filter(AgentInputRequest.application_id == str(application_id).strip())
    return list(query.order_by(AgentInputRequest.created_at.desc()).all())


def get_input_request(
    db: Session,
    user_id: str,
    request_id: str,
) -> AgentInputRequest | None:
    """Fetch a single input request strictly scoped to ``user_id``."""
    return (
        db.query(AgentInputRequest)
        .filter(
            AgentInputRequest.id == str(request_id),
            AgentInputRequest.user_id == str(user_id),
        )
        .first()
    )


def _resolve_question_for_key(
    questions: list[dict[str, Any]],
    raw_key: str,
) -> tuple[str, str]:
    """Map caller-supplied key (field_key, label, or 1-based index) to ``(field_key, label)``."""
    key_clean = str(raw_key or "").strip()
    if not key_clean:
        return "", ""
    low = key_clean.lower()
    for q in questions:
        if not isinstance(q, dict):
            continue
        fk = str(q.get("field_key") or "").strip()
        lbl = str(q.get("label") or fk).strip()
        if fk and fk.lower() == low:
            return fk, lbl
    for q in questions:
        if not isinstance(q, dict):
            continue
        fk = str(q.get("field_key") or "").strip()
        lbl = str(q.get("label") or fk).strip()
        if lbl and lbl.lower() == low:
            return fk or lbl, lbl
    if key_clean.isdigit():
        idx = int(key_clean) - 1
        if 0 <= idx < len(questions) and isinstance(questions[idx], dict):
            q = questions[idx]
            fk = str(q.get("field_key") or "").strip()
            lbl = str(q.get("label") or fk).strip()
            return fk or lbl, lbl
    if questions:
        raise ValueError(f"Unknown or disallowed screening question: {key_clean}")
    return key_clean, key_clean


def _remaining_required_questions(
    questions: list[dict[str, Any]],
    answers: dict[str, str],
) -> list[dict[str, Any]]:
    return [
        q
        for q in questions
        if isinstance(q, dict)
        and bool(q.get("required", True))
        and not str(answers.get(str(q.get("field_key") or "")) or "").strip()
    ]


def answer_input_request(
    db: Session,
    user_id: str,
    request_id: str,
    answers: dict[str, str],
    *,
    save_to_memory: bool = True,
) -> tuple[AgentInputRequest, int, list[str]] | None:
    """Validate and answer a pending input request, optionally persisting to ``qa_memories``.

    Returns ``(row, saved_to_memory_count, skipped_memory_keys)`` or ``None`` if not found/unowned.
    Raises ``InputRequestStateError`` if the request is not pending, and ``ValueError``
    if answers are empty or refused by ``qa_memory``'s hard safety guard.
    """
    row = get_input_request(db, user_id, request_id)
    if row is None:
        return None
    if row.status != "pending":
        raise InputRequestStateError(f"Input request is already {row.status}")
    if not isinstance(answers, dict) or not answers:
        raise ValueError("At least one answer is required")

    questions = list(row.questions or [])
    validated_entries: list[tuple[str, str, str]] = []
    for raw_k, raw_v in answers.items():
        field_key, label = _resolve_question_for_key(questions, str(raw_k))
        ans_clean = str(raw_v or "").strip()
        if not field_key or not ans_clean:
            raise ValueError("Each answer must have a non-empty key and value")
        # Hard safety refusal BEFORE any DB write (passwords, API keys, OTPs, SSN/TFN, DOB, CAPTCHA bypass).
        qa_memory._assert_safe_qa_content(label, ans_clean)
        validated_entries.append((field_key, label, ans_clean))

    saved_count = 0
    skipped_keys: list[str] = []
    merged_answers = dict(row.answers or {})
    for field_key, label, ans_clean in validated_entries:
        merged_answers[field_key] = ans_clean
        if save_to_memory:
            if _is_learnable_for_memory(label, ans_clean):
                qa_memory.save_memory(
                    db,
                    str(user_id),
                    label,
                    ans_clean,
                    profile_id=row.profile_id,
                    category=_infer_category(label),
                    source="user",
                )
                saved_count += 1
            else:
                skipped_keys.append(field_key)
        else:
            skipped_keys.append(field_key)

    row.answers = merged_answers
    if not _remaining_required_questions(questions, merged_answers):
        row.status = "answered"
        row.answered_at = datetime.now(UTC)
    db.commit()
    db.refresh(row)
    return row, saved_count, skipped_keys


def answer_single_question(
    db: Session,
    user_id: str,
    request_id: str,
    field_key: str,
    answer_text: str,
    *,
    save_to_memory: bool = True,
) -> dict[str, Any] | None:
    """Answer one screening question incrementally (used by Telegram/WhatsApp `/answer`).

    Marks the request ``answered`` once all required questions have answers.
    """
    row = get_input_request(db, user_id, request_id)
    if row is None:
        return None
    if row.status != "pending":
        raise InputRequestStateError(f"Input request is already {row.status}")

    questions = list(row.questions or [])
    resolved_key, label = _resolve_question_for_key(questions, field_key)
    ans_clean = str(answer_text or "").strip()
    if not resolved_key or not ans_clean:
        raise ValueError("Both question and answer must be non-empty")

    qa_memory._assert_safe_qa_content(label, ans_clean)

    saved_to_memory = False
    if save_to_memory and _is_learnable_for_memory(label, ans_clean):
        qa_memory.save_memory(
            db,
            str(user_id),
            label,
            ans_clean,
            profile_id=row.profile_id,
            category=_infer_category(label),
            source="user",
        )
        saved_to_memory = True

    merged = dict(row.answers or {})
    merged[resolved_key] = ans_clean
    row.answers = merged

    remaining_required = _remaining_required_questions(questions, merged)
    completed = len(remaining_required) == 0
    if completed:
        row.status = "answered"
        row.answered_at = datetime.now(UTC)
    db.commit()
    db.refresh(row)
    return {
        "row": row,
        "field_key": resolved_key,
        "label": label,
        "saved_to_memory": saved_to_memory,
        "completed": completed,
        "remaining_required": len(remaining_required),
    }


def cancel_input_request(
    db: Session,
    user_id: str,
    request_id: str,
) -> AgentInputRequest | None:
    """Cancel a pending input request owned by ``user_id``."""
    row = get_input_request(db, user_id, request_id)
    if row is None:
        return None
    if row.status == "answered":
        raise InputRequestStateError("Input request is already answered")
    row.status = "cancelled"
    db.commit()
    db.refresh(row)
    return row


def attach_answers_to_session(
    session: Any,
    req: AgentInputRequest,
    answers: dict[str, str],
) -> None:
    """Attach validated in-memory answers to a live browser session for immediate fill on resume."""
    if session is None:
        return
    bag = getattr(session, "_input_request_answers", None)
    if not isinstance(bag, dict):
        bag = {}
        session._input_request_answers = bag
    q_by_key = {
        str(q.get("field_key") or "").strip().lower(): str(q.get("label") or "").strip().lower()
        for q in (req.questions or [])
        if isinstance(q, dict)
    }
    for k, v in (answers or {}).items():
        val = str(v or "").strip()
        if not val:
            continue
        k_low = str(k or "").strip().lower()
        if k_low:
            bag[k_low] = val
            lbl_low = q_by_key.get(k_low)
            if lbl_low:
                bag[lbl_low] = val


def serialize_input_request(row: AgentInputRequest) -> dict[str, Any]:
    """Serialize an ``AgentInputRequest`` row into API camelCase shape."""
    questions_out = [
        {
            "fieldKey": str(q.get("field_key") or ""),
            "label": str(q.get("label") or q.get("field_key") or ""),
            "fieldType": str(q.get("type") or "text"),
            "options": list(q.get("options") or []),
            "required": bool(q.get("required", True)),
        }
        for q in (row.questions or [])
        if isinstance(q, dict)
    ]
    answers_out = (
        {str(k): str(v) for k, v in row.answers.items()}
        if isinstance(row.answers, dict)
        else None
    )
    return {
        "id": row.id,
        "profileId": row.profile_id,
        "runId": row.run_id,
        "applicationId": row.application_id,
        "jobId": row.job_id,
        "jobTitle": row.job_title,
        "atsFamily": row.ats_family,
        "questions": questions_out,
        "answers": answers_out,
        "status": row.status,
        "channelNotified": bool(row.channel_notified),
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
        "answeredAt": row.answered_at,
    }

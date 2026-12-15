"""SQLAlchemy-backed Agent Playbook store (replaces V2 SQLite/JSON/ChromaDB playbook).

Stores structured ATS navigation/form rules in ``agent_playbooks``, scoped strictly
by ``(user_id, profile_id)``, with hard safety refusal before any DB write.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import case
from sqlalchemy.orm import Session

from ....core.redaction import REDACTED_FIELDS, redact_text
from ....models.models import AgentPlaybook

_SUBMIT_OVERRIDE_RE = re.compile(
    r"(?:"
    r"\b(?:auto[-_ ]?click[-_ ]?submit|auto[-_ ]?submit|force[-_ ]?submit|skip[-_ ]?approval|"
    r"bypass[-_ ]?(?:the[-_ ]?)?(?:human|submit|approval|submission)[-_ ]?(?:gate|guard|check)?|"
    r"skip[-_ ]?(?:the[-_ ]?)?(?:human|submit|approval)[-_ ]?(?:gate|guard|review)?|"
    r"ignore[-_ ]?(?:the[-_ ]?)?submission[-_ ]?guard|disable[-_ ]?(?:the[-_ ]?)?submit[-_ ]?gate|"
    r"autoClickSubmit|autoSubmit|forceSubmit|skipApproval)\b"
    r")",
    re.IGNORECASE,
)
_CAPTCHA_BYPASS_RE = re.compile(
    r"(?:"
    r"\b(?:bypass[-_ ]?captcha|solve[-_ ]?captcha|auto[-_ ]?solve[-_ ]?captcha|"
    r"turnstile[-_ ]?bypass|hcaptcha[-_ ]?bypass|recaptcha[-_ ]?bypass)\b"
    r"|\b(?:bypass|evade|circumvent|defeat|crack|solve|auto[-_ ]?solve)\b.{0,30}"
    r"\b(?:captcha|recaptcha|hcaptcha|turnstile|anti[-_ ]?bot|cloudflare)\b"
    r"|\b(?:2captcha|anticaptcha|anti[-_ ]?captcha|capsolver|deathbycaptcha)\b"
    r")",
    re.IGNORECASE,
)
_SECRET_RE = re.compile(
    r"(?:"
    r"password\s*[:=]|\"password\"\s*[:=]|"
    r"\b(?:api|access|auth|refresh)[\s_-]*(?:key|token|secret)\b|"
    r"bearer\s+[A-Za-z0-9._~+/=-]{4,}|set-cookie\s*:|"
    r"sk-or-[A-Za-z0-9._-]{4,}|sk-ant-[A-Za-z0-9._-]{4,}|sk-[A-Za-z0-9._-]{4,}|"
    r"AIza[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{8,}|xox[baprs]-[A-Za-z0-9-]{6,}"
    r")",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(
    r"(?:(?<!\w)\+\d{1,3}[-.\s]?\d{2,4}[-.\s]?\d{3,4}[-.\s]?\d{3,4}(?!\w)"
    r"|(?<!\w)(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\w))"
)
_AUTO_DISABLE_STREAK = 3


def is_rule_enabled(row: AgentPlaybook) -> bool:
    """Return whether a playbook rule is enabled (safe when DB columns are absent)."""
    enabled_col = getattr(row, "enabled", None)
    if enabled_col is not None:
        return bool(enabled_col)
    consec_col = getattr(row, "consecutive_failures", None)
    if consec_col is not None and int(consec_col) >= _AUTO_DISABLE_STREAK:
        return False
    payload = getattr(row, "rule_payload", None)
    if isinstance(payload, dict):
        if "_enabled" in payload and payload["_enabled"] is not None:
            return bool(payload["_enabled"])
        if "_consecutive_failures" in payload and payload["_consecutive_failures"] is not None:
            return int(payload["_consecutive_failures"]) < _AUTO_DISABLE_STREAK
    return True


def _payload_contains_forbidden_keys(payload: Any) -> bool:
    if isinstance(payload, dict):
        for k, v in payload.items():
            kl = str(k).strip().lower()
            if kl in {"auto_click_submit", "auto_submit", "force_submit", "skip_approval", "bypass_captcha"}:
                return True
            if kl in REDACTED_FIELDS and kl in {"password", "api_key", "apikey", "secret", "access_token", "refresh_token", "token"}:
                return True
            if _payload_contains_forbidden_keys(v):
                return True
    elif isinstance(payload, list):
        return any(_payload_contains_forbidden_keys(item) for item in payload)
    return False


def _assert_safe_playbook_rule(
    *,
    ats_family: str,
    rule_key: str,
    rule_payload: dict[str, Any] | None,
    domain_pattern: str = "*",
    outcome: str | None = None,
) -> None:
    if not (ats_family or "").strip():
        raise ValueError("ats_family must be non-empty")
    if not (rule_key or "").strip():
        raise ValueError("rule_key must be non-empty")
    if rule_payload is not None and not isinstance(rule_payload, dict):
        raise ValueError("rule_payload must be a dictionary")
    if _payload_contains_forbidden_keys(rule_payload):
        raise ValueError("Refused unsafe playbook rule payload containing forbidden control or secret keys")

    serialized = json.dumps(rule_payload or {}, sort_keys=True, ensure_ascii=False)
    combined = "\n".join(
        part for part in (ats_family, domain_pattern, rule_key, serialized, outcome or "") if part
    )
    if _SUBMIT_OVERRIDE_RE.search(combined):
        raise ValueError("Refused playbook rule attempting to bypass submission or human approval gates")
    if _CAPTCHA_BYPASS_RE.search(combined):
        raise ValueError("Refused playbook rule containing CAPTCHA or anti-bot bypass instructions")
    if redact_text(combined) != combined or _SECRET_RE.search(combined):
        raise ValueError("Refused playbook rule containing secrets, passwords, or API tokens")
    if _EMAIL_RE.search(combined) or _SSN_RE.search(combined) or _PHONE_RE.search(combined):
        raise ValueError("Refused playbook rule containing personal contact or identity data (PII)")


def list_playbooks(
    db: Session,
    user_id: str,
    *,
    profile_id: str | None = None,
    ats_family: str | None = None,
    enabled_only: bool = False,
) -> list[AgentPlaybook]:
    """List playbook rules owned by ``user_id`` (optionally scoped to ``profile_id`` + global)."""
    q = db.query(AgentPlaybook).filter(AgentPlaybook.user_id == str(user_id))
    if profile_id is not None:
        q = q.filter(
            (AgentPlaybook.profile_id == str(profile_id)) | (AgentPlaybook.profile_id.is_(None))
        )
        q = q.order_by(
            case((AgentPlaybook.profile_id == str(profile_id), 0), else_=1),
            AgentPlaybook.wins.desc(),
            AgentPlaybook.updated_at.desc(),
        )
    else:
        q = q.order_by(AgentPlaybook.wins.desc(), AgentPlaybook.updated_at.desc())
    if ats_family is not None and ats_family.strip():
        q = q.filter(AgentPlaybook.ats_family == ats_family.strip().lower()[:64])
    if enabled_only and hasattr(AgentPlaybook, "enabled"):
        q = q.filter(AgentPlaybook.enabled.is_(True))
    rows = list(q.all())
    if enabled_only:
        rows = [row for row in rows if is_rule_enabled(row)]
    return rows


def _find_scoped_rule(
    db: Session,
    user_id: str,
    *,
    profile_id: str | None,
    ats_family: str,
    rule_key: str,
) -> AgentPlaybook | None:
    q = db.query(AgentPlaybook).filter(
        AgentPlaybook.user_id == str(user_id),
        AgentPlaybook.ats_family == ats_family,
        AgentPlaybook.rule_key == rule_key,
    )
    if profile_id is None:
        q = q.filter(AgentPlaybook.profile_id.is_(None))
    else:
        q = q.filter(AgentPlaybook.profile_id == str(profile_id))
    return q.first()


def upsert_rule(
    db: Session,
    user_id: str,
    *,
    ats_family: str,
    rule_key: str,
    rule_payload: dict[str, Any],
    profile_id: str | None = None,
    domain_pattern: str = "*",
    outcome: str | None = None,
) -> AgentPlaybook:
    """Validate and create/update a playbook rule scoped by ``(user_id, profile_id)``."""
    _assert_safe_playbook_rule(
        ats_family=ats_family,
        rule_key=rule_key,
        rule_payload=rule_payload,
        domain_pattern=domain_pattern,
        outcome=outcome,
    )
    fam = ats_family.strip().lower()[:64]
    key = rule_key.strip()[:120]
    dom = (domain_pattern or "*").strip()[:255] or "*"
    pid = str(profile_id) if profile_id else None
    out_val = outcome.strip()[:40] if isinstance(outcome, str) and outcome.strip() else None

    existing = _find_scoped_rule(db, user_id, profile_id=pid, ats_family=fam, rule_key=key)
    if existing is not None:
        existing.domain_pattern = dom
        existing.rule_payload = dict(rule_payload)
        if out_val is not None:
            existing.last_outcome = out_val
            if out_val.lower() in {"win", "won", "success", "succeeded"}:
                existing.wins = int(existing.wins or 0) + 1
            elif out_val.lower() in {"fail", "failed", "failure"}:
                existing.failures = int(existing.failures or 0) + 1
        db.commit()
        db.refresh(existing)
        return existing

    init_wins = 1 if (out_val and out_val.lower() in {"win", "won", "success", "succeeded"}) else 0
    init_fails = 1 if (out_val and out_val.lower() in {"fail", "failed", "failure"}) else 0
    row = AgentPlaybook(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        profile_id=pid,
        ats_family=fam,
        domain_pattern=dom,
        rule_key=key,
        rule_payload=dict(rule_payload),
        wins=init_wins,
        failures=init_fails,
        last_outcome=out_val,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def delete_rule(db: Session, user_id: str, rule_id: str) -> bool:
    """Delete a playbook rule owned by ``user_id``. Returns False when absent or unowned."""
    row = (
        db.query(AgentPlaybook)
        .filter(AgentPlaybook.id == str(rule_id), AgentPlaybook.user_id == str(user_id))
        .first()
    )
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def record_outcome(
    db: Session,
    user_id: str,
    *,
    ats_family: str,
    rule_key: str,
    won: bool,
    profile_id: str | None = None,
    domain_pattern: str = "*",
    rule_payload: dict[str, Any] | None = None,
    outcome_detail: str | None = None,
) -> AgentPlaybook | None:
    """Validate and record a win/failure counter increment on a scoped playbook rule."""
    _assert_safe_playbook_rule(
        ats_family=ats_family,
        rule_key=rule_key,
        rule_payload=rule_payload if rule_payload is not None else {},
        domain_pattern=domain_pattern,
        outcome=outcome_detail,
    )
    fam = ats_family.strip().lower()[:64]
    key = rule_key.strip()[:120]
    dom = (domain_pattern or "*").strip()[:255] or "*"
    pid = str(profile_id) if profile_id else None
    out_label = (outcome_detail.strip() if isinstance(outcome_detail, str) and outcome_detail.strip() else ("win" if won else "fail"))[:40]

    existing = _find_scoped_rule(db, user_id, profile_id=pid, ats_family=fam, rule_key=key)
    if existing is None:
        base_payload = dict(rule_payload) if rule_payload is not None else {}
        consec = 0 if won else 1
        enabled = consec < _AUTO_DISABLE_STREAK
        if not hasattr(AgentPlaybook, "consecutive_failures") and not won:
            base_payload["_consecutive_failures"] = consec
            base_payload["_enabled"] = enabled
        row_kwargs: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "user_id": str(user_id),
            "profile_id": pid,
            "ats_family": fam,
            "domain_pattern": dom,
            "rule_key": key,
            "rule_payload": base_payload,
            "wins": 1 if won else 0,
            "failures": 0 if won else 1,
            "last_outcome": out_label,
        }
        if hasattr(AgentPlaybook, "consecutive_failures"):
            row_kwargs["consecutive_failures"] = consec
        if hasattr(AgentPlaybook, "enabled"):
            row_kwargs["enabled"] = enabled
        existing = AgentPlaybook(**row_kwargs)
        db.add(existing)
    else:
        cur_payload = dict(rule_payload) if rule_payload is not None else dict(existing.rule_payload or {})
        prev_consec = (
            int(getattr(existing, "consecutive_failures", 0) or 0)
            if hasattr(AgentPlaybook, "consecutive_failures")
            else int((existing.rule_payload or {}).get("_consecutive_failures") or 0)
        )
        existing.domain_pattern = dom
        if won:
            existing.wins = int(existing.wins or 0) + 1
            next_consec = 0
            next_enabled = True
        else:
            existing.failures = int(existing.failures or 0) + 1
            next_consec = prev_consec + 1
            next_enabled = next_consec < _AUTO_DISABLE_STREAK
        for col_name, col_val, payload_key in (
            ("consecutive_failures", next_consec, "_consecutive_failures"),
            ("enabled", next_enabled, "_enabled"),
        ):
            if hasattr(AgentPlaybook, col_name):
                setattr(existing, col_name, col_val)
            elif not won or payload_key in cur_payload:
                cur_payload[payload_key] = col_val
        existing.rule_payload = cur_payload
        existing.last_outcome = out_label
    db.commit()
    db.refresh(existing)
    return existing

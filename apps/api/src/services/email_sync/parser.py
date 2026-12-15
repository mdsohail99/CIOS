"""Unified email parsing, classification, and CRM matching (Section 5.1)."""
from __future__ import annotations

import email.utils
import html
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from ...core.audit import write_audit
from ...models.models import Application, ApplicationEvent, Email, Job
from .. import gmail_sync
from .base import ParsedEmail, RawEmail

_FREE_EMAIL_ROOTS = frozenset(
    {
        "gmail",
        "googlemail",
        "outlook",
        "hotmail",
        "live",
        "msn",
        "yahoo",
        "icloud",
        "me",
        "mac",
        "proton",
        "protonmail",
        "pm",
        "aol",
        "fastmail",
        "zoho",
        "mail",
    }
)

_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1>")
_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_NEWLINES_RE = re.compile(r"\n{3,}")
_COMPANY_BODY_RE = re.compile(
    r"(?:at|with|from|join)\s+([A-Z][A-Za-z0-9&.\- ]{1,48}?)(?=\s+(?:as|for|in|on|team)\b|[.,;\n]|$)"
)
_ROLE_RE = re.compile(
    r"(?:(?:position|role|opportunity)\s+(?:of|as|for)\s+(?:an?\s+)?"
    r"([A-Za-z0-9][A-Za-z0-9\s/+\-]{2,60}?)"
    r"|((?:Senior|Junior|Staff|Principal|Lead|Frontend|Backend|Full[\s-]?Stack|"
    r"DevOps|Data|ML|AI|Software|Platform|Systems|Product)\s+"
    r"(?:Engineer|Developer|Architect|Manager|Analyst|Scientist|Designer)"
    r"(?:\s+[I|V|X]+|\s+[A-Za-z0-9]+)?))"
    r"(?=\s+(?:at|with|in|role|position)\b|[.,;\n—-]|$)",
    re.IGNORECASE,
)


def strip_html_text(raw_html: str) -> str:
    """Convert HTML email bodies to normalized plain text."""
    if not raw_html:
        return ""
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw_html)
    cleaned = _TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned)
    cleaned = _NEWLINES_RE.sub("\n\n", cleaned)
    return cleaned.strip()


def extract_sender_address(sender: str) -> str:
    """Extract the bare email address from an RFC 2822 From header."""
    _, addr = email.utils.parseaddr(sender or "")
    candidate = (addr or sender or "").strip()
    return candidate


def extract_sender_domain(sender: str) -> str:
    """Extract the lowercased domain part from a sender header."""
    addr = extract_sender_address(sender)
    if "@" not in addr:
        return ""
    return addr.rsplit("@", 1)[-1].strip().lower().rstrip(">")


class EmailParser:
    """Unified rule-based parser delegating classification to ``gmail_sync.classify_email``."""

    def extract_company(self, raw: RawEmail) -> str | None:
        domain = extract_sender_domain(raw.sender)
        if domain:
            root = domain.split(".")[0]
            if root and root not in _FREE_EMAIL_ROOTS and len(root) >= 2:
                return root.capitalize()
        text = f"{raw.subject}\n{raw.body_text[:2000]}"
        match = _COMPANY_BODY_RE.search(text)
        if match:
            candidate = match.group(1).strip(" .,-")
            if candidate:
                return candidate
        return None

    def extract_role(self, raw: RawEmail) -> str | None:
        text = f"{raw.subject}\n{raw.body_text[:2000]}"
        match = _ROLE_RE.search(text)
        if match:
            role = (match.group(1) or match.group(2) or "").strip(" .,-")
            if role:
                return role
        return None

    def parse(self, raw: RawEmail) -> ParsedEmail:
        snippet = raw.body_text[:2000] if raw.body_text else ""
        kind, confidence = gmail_sync.classify_email(raw.subject, raw.sender, snippet)
        proposed, threshold, _needs_confirm = gmail_sync.KIND_MAP[kind]
        status_proposed = proposed if (proposed and confidence >= threshold) else None
        return ParsedEmail(
            kind=kind,
            confidence=confidence,
            status_proposed=status_proposed,
            company_guess=self.extract_company(raw),
            role_guess=self.extract_role(raw),
        )


def _canonical_email_id(raw: RawEmail, provider: str, account_id: str | None) -> str:
    ext = (raw.external_id or "").strip()
    if not ext:
        if provider == "imap" and raw.uid is not None:
            ext = str(raw.uid)
        else:
            return ""
    if provider == "gmail":
        msg_id = ext.removeprefix("gmail:")
        return msg_id[:200]
    if provider == "outlook":
        out = ext if ext.startswith("outlook:") else f"outlook:{ext}"
        return out[:200]
    if provider == "imap":
        if ext.startswith("imap:"):
            parts = ext.split(":", 2)
            if len(parts) == 3:
                if account_id and parts[1] != account_id:
                    out = f"imap:{account_id}:{parts[2]}"
                else:
                    out = ext
            else:
                uid_part = str(raw.uid) if raw.uid is not None else parts[1]
                out = f"imap:{account_id or 'default'}:{uid_part}"
        else:
            uid_part = str(raw.uid) if raw.uid is not None else ext
            out = f"imap:{account_id or 'default'}:{uid_part}"
        return out[:200]
    out = ext if ext.startswith(f"{provider}:") else f"{provider}:{ext}"
    return out[:200]


def _normalize_received_at(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _match_application(
    db: Session,
    user_id: str,
    raw: RawEmail,
    parsed: ParsedEmail,
) -> Application | None:
    rows = (
        db.query(Application, Job)
        .join(Job, Application.job_id == Job.id)
        .filter(Application.user_id == str(user_id))
        .order_by(Application.updated_at.desc())
        .all()
    )
    if not rows:
        return None

    company_guess = (parsed.company_guess or "").strip().lower()
    domain = extract_sender_domain(raw.sender)
    domain_root = domain.split(".")[0] if domain else ""
    corp_domain = bool(
        domain_root and domain_root not in _FREE_EMAIL_ROOTS and len(domain_root) >= 2
    )
    haystack = f"{raw.subject}\n{raw.body_text[:2000]}".lower()

    best_app: Application | None = None
    best_score = 0
    for app, job in rows:
        job_company = (job.company or "").strip().lower()
        if not job_company:
            continue
        company_matched = (
            bool(
                company_guess
                and (
                    company_guess == job_company
                    or company_guess in job_company
                    or job_company in company_guess
                )
            )
            or bool(
                corp_domain
                and (
                    domain_root in job_company
                    or job_company.replace(" ", "").startswith(domain_root)
                )
            )
            or (len(job_company) >= 3 and job_company in haystack)
        )

        if not company_matched:
            continue

        score = 1
        job_title = (job.title or "").strip().lower()
        if job_title and job_title in haystack:
            score = 2
        if score > best_score:
            best_score = score
            best_app = app
    return best_app


def process_raw_email(
    db: Session,
    user: Any,
    raw: RawEmail,
    *,
    provider: str,
    account_id: str | None = None,
    commit: bool = True,
    defer_interview: bool = False,
) -> tuple[Email | None, bool, bool]:
    """Deduplicate, classify, persist, and apply monotonic status updates for one ``RawEmail``.

    Returns ``(email_row, created, status_updated)``.
    """
    canonical_id = _canonical_email_id(raw, provider, account_id)
    if not canonical_id:
        return None, False, False

    user_id = str(user.id)
    existing = (
        db.query(Email)
        .filter(Email.user_id == user_id, Email.gmail_id == canonical_id)
        .first()
    )
    if existing is not None:
        return existing, False, False

    if gmail_sync.ALLOWED_DOMAINS:
        domain = extract_sender_domain(raw.sender)
        allowed = {d.lower() for d in gmail_sync.ALLOWED_DOMAINS}
        if domain not in allowed:
            return None, False, False

    parser = EmailParser()
    parsed = parser.parse(raw)
    _proposed, _threshold, needs_confirm = gmail_sync.KIND_MAP[parsed.kind]
    matched_app = _match_application(db, user_id, raw, parsed)

    sender_clean = (raw.sender or "").strip()[:320]
    email_row = Email(
        id=str(uuid.uuid4()),
        user_id=user_id,
        gmail_id=canonical_id,
        provider=provider,
        account_id=account_id,
        application_id=matched_app.id if matched_app is not None else None,
        kind=parsed.kind,
        confidence=parsed.confidence,
        subject=raw.subject,
        sender=sender_clean,
        received_at=_normalize_received_at(raw.received_at),
        status_proposed=parsed.status_proposed,
        confirmed=False,
    )
    db.add(email_row)
    db.flush()

    status_updated = False
    if parsed.status_proposed and not needs_confirm and matched_app is not None:
        new_rank = gmail_sync.STATUS_ORDER.get(parsed.status_proposed, 0)
        old_rank = gmail_sync.STATUS_ORDER.get(matched_app.status, 0)
        if new_rank > old_rank:
            old_status = matched_app.status
            matched_app.status = parsed.status_proposed
            db.add(
                ApplicationEvent(
                    id=str(uuid.uuid4()),
                    application_id=matched_app.id,
                    user_id=user_id,
                    event_type="email_received",
                    from_status=old_status,
                    to_status=parsed.status_proposed,
                    actor="email-sync",
                    details={
                        "provider": provider,
                        "gmail_id": canonical_id,
                        "kind": parsed.kind,
                    },
                )
            )
            write_audit(
                db,
                actor="email-sync",
                action="email.transition_applied",
                entity_type="application",
                entity_id=matched_app.id,
                user_id=user_id,
                details={
                    "provider": provider,
                    "kind": parsed.kind,
                    "to": parsed.status_proposed,
                },
            )
            status_updated = True

    if commit:
        db.commit()
        db.refresh(email_row)

    if parsed.kind == "interview" and raw.body_text and not defer_interview:
        gmail_sync.handle_interview_invite(db, user, email_row, raw.body_text)

    return email_row, True, status_updated

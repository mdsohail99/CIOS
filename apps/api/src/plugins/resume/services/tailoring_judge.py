"""Fail-open semantic quality judge for tailored resumes and cover letters."""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from ....core.llm import complete, resolve_task_route
from ....core.observability import get_logger
from ....core.redaction import redact_text

log = get_logger(__name__)

JUDGE_THRESHOLD = 70.0
JUDGE_MAX_TOKENS = 3000
JUDGE_TIMEOUT_S = 60.0
MAX_JUDGE_TOKENS_CEILING = 32000
_MAX_ISSUES = 5
MAX_JD_CHARS = 1500

_JUDGE_SCHEMA = (
    '{"score": <integer 0-100>, "verdict": "pass" | "fail", '
    '"issues": ["<short issue>", ...]}'
)


def current_judge_threshold(override: float | None = None) -> float:
    if override is not None:
        return float(override)
    raw = os.getenv("CIOS_TAILOR_JUDGE_THRESHOLD", str(JUDGE_THRESHOLD))
    try:
        val = float(raw)
        return val if math.isfinite(val) else JUDGE_THRESHOLD
    except (TypeError, ValueError):
        return JUDGE_THRESHOLD


@dataclass
class JudgeResult:
    score: float | None = None
    verdict: str = "pass"
    status: str = "skipped_unavailable"
    issues: list[str] = field(default_factory=list)
    threshold: float = JUDGE_THRESHOLD
    parse_failed: bool = False
    error: str | None = None
    provider: str | None = None
    model: str | None = None
    cost_usd: float = 0.0
    usage: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.verdict != "fail"

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "verdict": self.verdict,
            "status": self.status,
            "issues": list(self.issues),
            "threshold": self.threshold,
            "parse_failed": self.parse_failed,
            "error": self.error,
            "provider": self.provider,
            "model": self.model,
            "costUsd": self.cost_usd,
        }


def build_judge_prompt(
    *,
    document_type: str,
    candidate_text: str,
    master_text: str = "",
    target_company: str = "",
    target_role: str = "",
    job_description: str = "",
    target_language: str = "en",
) -> str:
    label = "cover letter" if document_type == "cover" else "resume"
    master_label = "MASTER COVER LETTER" if document_type == "cover" else "MASTER RESUME"
    jd = (job_description or "").strip()
    if len(jd) > MAX_JD_CHARS:
        jd = jd[:MAX_JD_CHARS] + "\n[job description truncated]"
    return (
        f"You are a strict hiring-document quality judge. Score the tailored {label}\n"
        f"below for a specific job application.\n\n"
        f"TARGET ROLE: {target_role or '(not provided)'}\n"
        f"TARGET COMPANY: {target_company or '(not provided)'}\n"
        f"REQUIRED OUTPUT LANGUAGE (ISO 639-1): {target_language or 'en'}\n\n"
        f"Score 0-100 on: (1) relevance and specificity to this role/company,\n"
        f"(2) strict faithfulness to the {master_label} — zero invented employers, metrics,\n"
        f"dates, or technologies, (3) professional tone without filler or cliches,\n"
        f"(4) prose written in language '{target_language or 'en'}' with factual entities preserved.\n"
        f"A score >= 70 means ready to send as-is. Below 70 means revision needed.\n\n"
        f"=== {master_label} ===\n{master_text}\n\n"
        f"=== TAILORED {label.upper()} ===\n{candidate_text}\n\n"
        f"=== JOB DESCRIPTION ===\n{jd or '(not provided)'}\n\n"
        f"Return ONLY one JSON object, no prose and no markdown, with this shape:\n"
        f"{_JUDGE_SCHEMA}\n"
        f"List at most {_MAX_ISSUES} short issues (empty list when none)."
    )


def parse_judge_response(raw: str | None, threshold: float | None = None) -> dict[str, Any] | None:
    """Parse strict-JSON judge output; returns None on invalid input so caller fails open."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    fence = re.match(r"^```(?:json)?\s*\n?", text, flags=re.IGNORECASE)
    if fence:
        text = text[fence.end():]
    if text.rstrip().endswith("```"):
        text = text.rstrip()[:-3].rstrip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_score = data.get("score")
    if isinstance(raw_score, bool):
        return None
    try:
        score = float(raw_score)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(score):
        return None
    score = max(0.0, min(100.0, score))
    limit = current_judge_threshold(threshold)
    raw_issues = data.get("issues")
    issues_list = raw_issues if isinstance(raw_issues, list) else []
    issues = [str(i).strip()[:200] for i in issues_list if str(i).strip()][:_MAX_ISSUES]
    verdict = "fail" if score < limit else "pass"
    return {
        "score": round(score, 1),
        "verdict": verdict,
        "status": "passed" if verdict == "pass" else "failed",
        "issues": issues,
    }


def judge_document(
    db: Session | None,
    user: Any,
    *,
    document_type: str,
    candidate_text: str,
    master_text: str = "",
    target_company: str = "",
    target_role: str = "",
    job_description: str = "",
    target_language: str = "en",
    threshold: float | None = None,
    pii_values: dict[str, str] | None = None,
    litellm_fn: Any = None,
) -> JudgeResult:
    """Score one tailored document via task='judge'; ALWAYS fails open on errors/timeouts."""
    limit = current_judge_threshold(threshold)
    if db is None or user is None:
        return JudgeResult(
            threshold=limit,
            status="skipped_unavailable",
            verdict="pass",
            parse_failed=True,
            error="no database session or user context",
        )

    try:
        route = resolve_task_route(db, user, task="judge")
    except Exception as exc:  # noqa: BLE001 — fail open if route resolution errors
        log.warning("tailoring.judge route_failed doc=%s err=%s", document_type, type(exc).__name__)
        return JudgeResult(
            threshold=limit,
            status="skipped_unavailable",
            verdict="pass",
            parse_failed=True,
            error=type(exc).__name__,
        )

    status = str(route.get("status") or "")
    reason = str(route.get("blocked_reason") or "")
    if route.get("privacy_locked") or status == "not_configured":
        return JudgeResult(
            threshold=limit,
            status="skipped_unavailable",
            verdict="pass",
            parse_failed=True,
            provider=route.get("provider"),
            model=route.get("model"),
            error=reason or "judge provider not configured or privacy-locked",
        )
    if status == "blocked":
        is_cap = "cost cap" in reason.lower() or "exchange rates" in reason.lower()
        return JudgeResult(
            threshold=limit,
            status="skipped_cap_reached" if is_cap else "skipped_unavailable",
            verdict="pass",
            parse_failed=True,
            provider=route.get("provider"),
            model=route.get("model"),
            error=reason or "judge route blocked",
        )

    prompt = build_judge_prompt(
        document_type=document_type,
        candidate_text=candidate_text or "",
        master_text=master_text or "",
        target_company=target_company or "",
        target_role=target_role or "",
        job_description=job_description or "",
        target_language=target_language or "en",
    )

    effective_pii: dict[str, str] = dict(pii_values or {})
    if getattr(user, "name", None):
        effective_pii.setdefault("NAME", str(user.name))
    if getattr(user, "email", None):
        effective_pii.setdefault("EMAIL", str(user.email))
    for raw_line in (master_text or "").splitlines()[:5]:
        cleaned_hdr = raw_line.lstrip("#").strip()
        if cleaned_hdr and len(cleaned_hdr) <= 80:
            effective_pii.setdefault("CANDIDATE", cleaned_hdr)
            break

    try:
        base_tokens = int(os.getenv("CIOS_TAILOR_JUDGE_MAX_TOKENS", str(JUDGE_MAX_TOKENS)))
        resp: dict[str, Any] = {}
        raw_reply = ""
        cost_usd = 0.0
        usage: dict[str, Any] = {}
        budgets = (base_tokens, min(base_tokens * 2, MAX_JUDGE_TOKENS_CEILING))
        for attempt_idx, budget in enumerate(budgets):
            resp = complete(
                db,
                user,
                task="judge",
                prompt=prompt,
                pii_values=effective_pii or None,
                temperature=0.0,
                max_tokens=budget,
                timeout=JUDGE_TIMEOUT_S,
                contains_resume=True,
                litellm_fn=litellm_fn,
            )
            raw_reply = str(resp.get("content") or "")
            cost_usd += float(resp.get("costUsd") or 0.0)
            usage = dict(resp.get("usage") or {})
            finish_reason = str(resp.get("finishReason") or "").lower()
            if raw_reply.strip() and finish_reason != "length":
                break
            if attempt_idx + 1 < len(budgets):
                log.warning(
                    "tailoring.judge retry_budget doc=%s attempt=%d budget=%d finish_reason=%s",
                    document_type,
                    attempt_idx + 1,
                    budget,
                    finish_reason or "empty",
                )
    except Exception as exc:  # noqa: BLE001 — judge MUST fail open on timeouts/errors
        safe_err = redact_text(f"{type(exc).__name__}: {exc}")[:240]
        log.warning("tailoring.judge failed_open doc=%s err=%s", document_type, type(exc).__name__)
        return JudgeResult(
            threshold=limit,
            status="skipped_unavailable",
            verdict="pass",
            parse_failed=True,
            provider=route.get("provider"),
            model=route.get("model"),
            error=safe_err,
        )

    provider_name = resp.get("provider") or route.get("provider")
    model_name = resp.get("model") or route.get("model")

    parsed = parse_judge_response(raw_reply, limit)
    if parsed is None:
        log.warning(
            "tailoring.judge unparseable_reply doc=%s provider=%s model=%s",
            document_type,
            provider_name,
            model_name,
        )
        return JudgeResult(
            threshold=limit,
            status="skipped_unavailable",
            verdict="pass",
            parse_failed=True,
            error="unparseable judge reply",
            provider=provider_name,
            model=model_name,
            cost_usd=cost_usd,
            usage=usage,
        )

    return JudgeResult(
        score=parsed["score"],
        verdict=parsed["verdict"],
        status=parsed["status"],
        issues=parsed["issues"],
        threshold=limit,
        parse_failed=False,
        error=None,
        provider=provider_name,
        model=model_name,
        cost_usd=cost_usd,
        usage=usage,
    )

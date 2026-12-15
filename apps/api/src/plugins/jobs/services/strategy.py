"""Apply strategy classifier (``apply-now`` / ``hold`` / ``skip``).

Deterministic decision over match score, hard automation rule evaluation,
scam risk, evidence coverage floor, and actionable upskill guidance — zero LLM
calls and zero cross-plugin imports (V2 CareerStrategy parity).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from ....core.rules_engine import RuleEvaluation

APPLY_NOW_THRESHOLD = 62
HOLD_THRESHOLD = 40
HIGH_SCAM_THRESHOLD = 70
MIN_EVIDENCE_COVERAGE = 45.0
MAX_HOLD_DAYS = 30

_RESOURCE_HINTS: dict[str, list[str]] = {
    "docker": ["https://docs.docker.com/get-started/", "Containerize a portfolio service with multi-stage builds"],
    "kubernetes": ["https://kubernetes.io/docs/tutorials/", "Deploy a sample app on local k3s/kind"],
    "aws": ["https://aws.amazon.com/training/", "Build a free-tier IAM + S3 + Lambda mini-project"],
    "terraform": ["https://developer.hashicorp.com/terraform/tutorials", "Define reusable IaC modules"],
    "redis": ["https://redis.io/docs/latest/develop/", "Implement cache-aside and rate limiting"],
    "rust": ["https://doc.rust-lang.org/book/", "Complete Rustlings exercises"],
    "go": ["https://go.dev/tour/", "Build a concurrent HTTP worker in Go"],
    "graphql": ["https://graphql.org/learn/", "Build a typed GraphQL API with DataLoader"],
    "typescript": ["https://www.typescriptlang.org/docs/", "Migrate a JS module to strict TypeScript"],
    "react": ["https://react.dev/learn", "Build a state-driven interactive dashboard component"],
    "python": ["https://docs.python.org/3/tutorial/", "Build a typed FastAPI + pytest service"],
    "postgresql": ["https://www.postgresql.org/docs/current/tutorial.html", "Practice indexing and EXPLAIN ANALYZE"],
}


def _resources_for_skill(skill: str) -> list[str]:
    low = skill.strip().lower()
    for key, resources in _RESOURCE_HINTS.items():
        if key in low:
            return list(resources)
    return [f"Study core documentation for {skill}", f"Build a small verifiable project using {skill}"]


def _build_upskill_actions(missing_skills: list[str] | None) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for idx, raw in enumerate((missing_skills or [])[:5]):
        sk = str(raw).strip()
        if not sk:
            continue
        urgency = "high" if idx < 3 else "medium"
        actions.append(
            {
                "skill": sk,
                "urgency": urgency,
                "resources": _resources_for_skill(sk),
            }
        )
    return actions


def compute_apply_strategy(
    match_score: float | None,
    rule_eval: RuleEvaluation | None = None,
    *,
    scam_score: int = 0,
    scam_override: bool = False,
    missing_skills: list[str] | None = None,
    evidence_coverage: float | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Classify a job into ``apply-now``, ``hold``, or ``skip`` with upskill & hold guidance."""
    ref_now = now or datetime.now(UTC)
    upskills = _build_upskill_actions(missing_skills)

    if rule_eval and rule_eval.blocked:
        reasons = list(rule_eval.blocked_reasons)
        return {
            "label": "skip",
            "reason": reasons[0] if reasons else "Blocked by automation rule",
            "blockedByRules": reasons,
            "holdUntil": None,
            "confidence": 0.95,
            "upskillActions": [],
        }
    if scam_score >= HIGH_SCAM_THRESHOLD and not scam_override:
        return {
            "label": "skip",
            "reason": "High scam risk",
            "blockedByRules": [],
            "holdUntil": None,
            "confidence": 0.9,
            "upskillActions": [],
        }
    if match_score is None:
        return {
            "label": "hold",
            "reason": "No match score yet",
            "blockedByRules": [],
            "holdUntil": (ref_now + timedelta(days=7)).strftime("%Y-%m-%d"),
            "confidence": 0.3,
            "upskillActions": upskills,
        }

    # Evidence coverage floor (V2 parity): hold strong matches when evidence coverage < 45%
    if (
        evidence_coverage is not None
        and evidence_coverage < MIN_EVIDENCE_COVERAGE
        and match_score >= APPLY_NOW_THRESHOLD
    ):
        hold_days = min(MAX_HOLD_DAYS, 14)
        return {
            "label": "hold",
            "reason": (
                f"Evidence coverage ({evidence_coverage:.0f}%) is below the {MIN_EVIDENCE_COVERAGE:.0f}% "
                "floor — strengthen master resume evidence before applying"
            ),
            "blockedByRules": [],
            "holdUntil": (ref_now + timedelta(days=hold_days)).strftime("%Y-%m-%d"),
            "confidence": round(max(0.2, min(0.85, (match_score / 100.0) * 0.6)), 2),
            "upskillActions": upskills,
        }

    critical_gaps = any(u["urgency"] == "high" for u in upskills)
    if match_score >= APPLY_NOW_THRESHOLD and not critical_gaps:
        reason = (
            "Auto-approved company & strong match"
            if (rule_eval and rule_eval.auto_approved)
            else "Strong match"
        )
        conf = round(max(0.5, min(0.98, (match_score / 100.0))), 2)
        return {
            "label": "apply-now",
            "reason": reason,
            "blockedByRules": [],
            "holdUntil": None,
            "confidence": conf,
            "upskillActions": upskills,
        }
    if match_score >= HOLD_THRESHOLD or (critical_gaps and match_score >= 45.0):
        hold_days = min(MAX_HOLD_DAYS, 14 if critical_gaps else 7)
        reason = (
            "Critical required skill gap(s) — upskill before applying"
            if critical_gaps and match_score >= APPLY_NOW_THRESHOLD
            else "Moderate match — review details"
        )
        return {
            "label": "hold",
            "reason": reason,
            "blockedByRules": [],
            "holdUntil": (ref_now + timedelta(days=hold_days)).strftime("%Y-%m-%d"),
            "confidence": round(max(0.35, min(0.8, match_score / 100.0)), 2),
            "upskillActions": upskills,
        }
    return {
        "label": "skip",
        "reason": "Low match score",
        "blockedByRules": [],
        "holdUntil": None,
        "confidence": round(max(0.5, min(0.95, 1.0 - (match_score / 100.0))), 2),
        "upskillActions": [],
    }

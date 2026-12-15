"""Career advisor: resume-vs-market readiness and a growth roadmap.

Deterministic only — no LLM, no invented numbers. Everything here is
computed from two real sources: the skills listed on the user's active
master resume, and ``market_skills`` demand rows. When either source is
empty the answer is zeros plus a summary that says so, never a
fabricated score.
"""
from __future__ import annotations

from sqlalchemy import func
from sqlalchemy.orm import Session

from ....core.profiles import get_active_master_resume
from ....models.models import MarketSkill, Skill
from ....schemas import CareerAdvisorOut, RoadmapStepOut
from ....services.matching import canonical_skill
from .learning import lift_for_skill

ROADMAP_LIMIT = 8
# Priority bands over the 0-100 demand score.
_HIGH_DEMAND = 70
_MEDIUM_DEMAND = 40


def _resume_skills(master) -> list[str]:
    if master is None:
        return []
    raw = (master.content or {}).get("skills") or []
    return [str(s) for s in raw] if isinstance(raw, list) else []


def _market_demand(db: Session) -> dict[str, tuple[str, int]]:
    """Best demand score per skill name across all observed locations."""
    rows = (
        db.query(Skill.name, func.max(MarketSkill.demand_score))
        .join(MarketSkill, MarketSkill.skill_id == Skill.id)
        .group_by(Skill.id, Skill.name)
        .all()
    )
    return {name: (name, int(score or 0)) for name, score in rows}


def _priority(demand: int) -> str:
    if demand >= _HIGH_DEMAND:
        return "high"
    if demand >= _MEDIUM_DEMAND:
        return "medium"
    return "low"


def _summary(readiness: int, matched: int, missing: int, has_market: bool) -> str:
    if not has_market:
        return ("No market skill data has been collected yet, so there is no readiness "
                "score to report. Refresh your job sources to build a market picture.")
    if matched + missing == 0:
        return "Your master resume lists no skills yet, so readiness cannot be scored."
    return (f"Your resume covers {matched} of the {matched + missing} skills the market is "
            f"asking for — {readiness}% readiness. {missing} skill(s) are still missing.")


def career_advisor(db: Session, *, user) -> CareerAdvisorOut:
    master = get_active_master_resume(db, user.id)
    mine = _resume_skills(master)
    mine_keys = {canonical_skill(s) for s in mine}

    demand = _market_demand(db)
    has_market = bool(demand)
    matched = sorted(name for name in demand if canonical_skill(name) in mine_keys)
    missing_rows = [(name, score) for name, (_, score) in demand.items()
                    if canonical_skill(name) not in mine_keys]

    total = len(matched) + len(missing_rows)
    coverage = (len(matched) / total) if total else 0.0
    readiness = round(coverage * 100)

    # Lift is measured against the whole market demand set: "the market
    # wants N skills and you match M" — the same formula /skills/gap uses.
    required = [name for name, _ in demand.values()]
    roadmap: list[RoadmapStepOut] = []
    for name, score in missing_rows:
        lift = lift_for_skill(required, mine, name).points
        roadmap.append(RoadmapStepOut(
            skill=name,
            priority=_priority(score),
            demandScore=float(score),
            lift=float(lift) if lift is not None else None,
            reason=f"{score} of 100 employers in the market data ask for {name}.",
        ))
    roadmap.sort(key=lambda s: (-(s.demandScore or 0), -(s.lift or 0), s.skill))
    roadmap = roadmap[:ROADMAP_LIMIT]

    return CareerAdvisorOut(
        readinessScore=readiness,
        coverage=round(coverage, 4),
        matched=matched,
        missing=sorted(name for name, _ in missing_rows),
        roadmap=roadmap,
        summary=_summary(readiness, len(matched), len(missing_rows), has_market),
    )

"""Skills gap + learning paths."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...core.audit import write_audit
from ...core.database import get_db
from ...core.plugins import require_permission, require_plugin_enabled
from ...core.profiles import get_active_master_resume
from ...core.security import get_current_user
from ...core.vault import delete_secret, has_secret, learning_secret_name, set_secret
from ...models.models import ConfigEntry, Job, MarketSkill, Skill
from ...schemas import (
    CareerAdvisorOut,
    LearningCourseOut,
    LearningPathsOut,
    LearningProviderOut,
    MissingSkillCoursesOut,
    SkillsGapOut,
)
from ...services.matching import match_score, resolve_job_required_skills
from .services import learning as learning_svc
from .services.career_advisor import career_advisor
from .services.learning import LearningProviderError, lift_for_skill

router = APIRouter(tags=["Skills"], dependencies=[Depends(require_plugin_enabled("skills"))])


@router.get("/api/v1/skills/gap", response_model=SkillsGapOut)
def skills_gap(jobId: str | None = Query(default=None), db: Session = Depends(get_db), user=Depends(get_current_user)):
    master = get_active_master_resume(db, user.id)
    mine = []
    if master:
        skills = (master.content or {}).get("skills") or []
        mine = [str(s) for s in skills] if isinstance(skills, list) else []
    required: list[str] = []
    if jobId:
        job = db.query(Job).filter(Job.id == jobId).first()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        required = resolve_job_required_skills(db, job)
    _score, matched, missing = match_score(required, mine)
    demand = []
    for skill_name in missing:
        skill = db.query(Skill).filter(Skill.name == skill_name).first()
        if skill:
            ms = db.query(MarketSkill).filter(MarketSkill.skill_id == skill.id).order_by(MarketSkill.demand_score.desc()).first()
            if ms:
                demand.append({"skill": skill_name, "demandScore": ms.demand_score})
    return SkillsGapOut(jobId=jobId, matched=matched, missing=missing, weak=[], marketDemand=demand)


@router.get("/api/v1/skills/career-advisor", response_model=CareerAdvisorOut)
def skills_career_advisor(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Resume-vs-market readiness and a growth roadmap, on /skills."""
    return career_advisor(db, user=user)


# --- Learning paths (folded in from routers/learning.py; design §3.3) ---


def _config_key(provider_id: str) -> str:
    return f"learning-provider:{provider_id}"


def _enabled_provider_ids(db, user_id: str) -> list[str]:
    rows = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == user_id,
        ConfigEntry.plugin_id.like("learning-provider:%"),
        ConfigEntry.key == "security").all()
    return [r.plugin_id.split(":", 1)[1] for r in rows if (r.value or {}).get("enabled")]


def _provider_out(provider, db, user) -> LearningProviderOut:
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == _config_key(provider.id),
        ConfigEntry.key == "security").first()
    enabled = bool((row.value or {}).get("enabled", False)) if row else False
    return LearningProviderOut(id=provider.id, name=provider.name,
                               requiresKey=provider.requires_key,
                               authDescription=provider.auth_description,
                               enabled=enabled,
                               hasApiKey=has_secret(learning_secret_name(user.id, provider.id)))


@router.get("/api/v1/learning/providers", response_model=list[LearningProviderOut])
def list_learning_providers(db: Session = Depends(get_db), user=Depends(get_current_user)):
    return [_provider_out(p, db, user) for p in learning_svc.list_learning_providers()]


class LearningProviderToggleIn(BaseModel):
    enabled: bool


@router.post("/api/v1/learning/providers/{provider_id}/toggle", response_model=LearningProviderOut)
def toggle_learning_provider(provider_id: str, body: LearningProviderToggleIn,
                             db: Session = Depends(get_db), user=Depends(get_current_user),
                             _perm=Depends(require_permission("skills", "providers.write"))):
    provider = learning_svc.get_learning_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Unknown learning provider")
    if body.enabled and provider.requires_key and not has_secret(
            learning_secret_name(user.id, provider_id)):
        raise HTTPException(status_code=409, detail="This provider needs your own API credentials first")
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == _config_key(provider_id),
        ConfigEntry.key == "security").first()
    value = dict(row.value) if row else {}
    value["enabled"] = body.enabled
    if row:
        row.value = value
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id, plugin_id=_config_key(provider_id),
                           key="security", value=value, updated_by=f"user:{user.id}"))
    write_audit(db, actor=f"user:{user.id}", action="learning.provider_toggled",
                entity_type="learning-provider", entity_id=provider_id, user_id=user.id,
                details={"enabled": body.enabled})
    db.commit()
    return _provider_out(provider, db, user)


class LearningProviderKeyIn(BaseModel):
    # Generic key for a key-based provider, or a client id/secret pair
    # (Udemy). At least one form is required. Stored as JSON in this
    # user's vault entry only — never returned, never logged.
    apiKey: str | None = None
    clientId: str | None = None
    clientSecret: str | None = None


class LearningProviderKeyStatusOut(BaseModel):
    providerId: str
    hasApiKey: bool = False


def _check_learning_provider(provider_id: str):
    provider = learning_svc.get_learning_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Unknown learning provider")
    return provider


@router.post("/api/v1/learning/providers/{provider_id}/key", response_model=LearningProviderOut)
def store_learning_provider_key(provider_id: str, body: LearningProviderKeyIn,
                                db: Session = Depends(get_db), user=Depends(get_current_user),
                                _perm=Depends(require_permission("skills", "providers.write"))):
    """Store this user's own credentials for a learning provider in the
    secure vault. The credentials are never returned, logged, or
    written to the audit log — responses carry only ``hasApiKey``."""
    import json

    provider = _check_learning_provider(provider_id)
    if not provider.requires_key:
        raise HTTPException(status_code=422, detail="This provider needs no credentials")
    payload: dict = {}
    if body.apiKey and body.apiKey.strip():
        payload["apiKey"] = body.apiKey.strip()
    if body.clientId and body.clientId.strip():
        payload["clientId"] = body.clientId.strip()
    if body.clientSecret and body.clientSecret.strip():
        payload["clientSecret"] = body.clientSecret.strip()
    if not payload:
        raise HTTPException(status_code=422, detail="Credentials are required")
    if len(json.dumps(payload)) > 4096:
        raise HTTPException(status_code=422, detail="Credentials are too long")
    set_secret(learning_secret_name(user.id, provider_id), json.dumps(payload))
    write_audit(db, actor=f"user:{user.id}", action="learning.provider_key_stored",
                entity_type="learning-provider", entity_id=provider_id, user_id=user.id,
                details={"has_api_key": True})
    db.commit()
    return _provider_out(provider, db, user)


@router.get("/api/v1/learning/providers/{provider_id}/key", response_model=LearningProviderKeyStatusOut)
def learning_provider_key_status(provider_id: str, db: Session = Depends(get_db),
                                 user=Depends(get_current_user),
                                 _perm=Depends(require_permission("skills", "providers.read"))):
    """Key presence only: whether this user has credentials stored for
    the provider. The credentials themselves are never returned."""
    _check_learning_provider(provider_id)
    return LearningProviderKeyStatusOut(
        providerId=provider_id,
        hasApiKey=has_secret(learning_secret_name(user.id, provider_id)))


@router.delete("/api/v1/learning/providers/{provider_id}/key", response_model=LearningProviderOut)
def revoke_learning_provider_key(provider_id: str, db: Session = Depends(get_db),
                                 user=Depends(get_current_user),
                                 _perm=Depends(require_permission("skills", "providers.write"))):
    """Revoke (delete) this user's stored credentials for a learning
    provider, and disable the provider for them (it cannot return
    anything without credentials). Idempotent."""
    provider = _check_learning_provider(provider_id)
    delete_secret(learning_secret_name(user.id, provider_id))
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == _config_key(provider_id),
        ConfigEntry.key == "security").first()
    if row:
        value = dict(row.value or {})
        value["enabled"] = False
        row.value = value
        row.version += 1
    write_audit(db, actor=f"user:{user.id}", action="learning.provider_key_revoked",
                entity_type="learning-provider", entity_id=provider_id, user_id=user.id,
                details={"has_api_key": False})
    db.commit()
    return _provider_out(provider, db, user)


def _gap_for_job(db, user, job_id: str | None) -> tuple[list[str], list[str]]:
    """(required, matched) for the job, from the master resume. Empty
    required when no job is selected — the lift is then uncomputable."""
    master = get_active_master_resume(db, user.id)
    mine = []
    if master:
        skills = (master.content or {}).get("skills") or []
        mine = [str(s) for s in skills] if isinstance(skills, list) else []
    required: list[str] = []
    if job_id:
        job = db.query(Job).filter(Job.id == job_id).first()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        required = resolve_job_required_skills(db, job)
    _score, matched, _missing = match_score(required, mine)
    return required, matched


def _courses_for_skill(db, user, skill: str, required: list[str], matched: list[str],
                       enabled_ids: list[str]) -> MissingSkillCoursesOut:
    lift = lift_for_skill(required if required else None, matched, skill)
    courses = []
    for course in learning_svc.search_courses_for_user(
            db, user.id, skill, provider_ids=enabled_ids):
        courses.append(LearningCourseOut(**course.to_dict(),
                                         expectedLiftPoints=lift.points,
                                         liftExplanation=lift.explanation))
    return MissingSkillCoursesOut(skill=skill, courses=courses,
                                  expectedLiftPoints=lift.points,
                                  liftExplanation=lift.explanation)


@router.get("/api/v1/learning/courses", response_model=LearningPathsOut)
def learning_courses(skill: str = Query(...), jobId: str | None = Query(default=None),
                     db: Session = Depends(get_db), user=Depends(get_current_user)):
    if not skill.strip():
        raise HTTPException(status_code=422, detail="skill is required")
    enabled = _enabled_provider_ids(db, user.id)
    required, matched = _gap_for_job(db, user, jobId)
    try:
        entry = _courses_for_skill(db, user, skill.strip(), required, matched, enabled)
    except LearningProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    note = ""
    if not enabled:
        note = "No learning provider is connected yet. Connect the free course catalogue to see courses."
    elif not entry.courses:
        note = f"No connected provider has a course for '{skill.strip()}' yet."
    return LearningPathsOut(jobId=jobId, missing=[entry], providersSearched=enabled,
                            connectedProviders=enabled, note=note)


@router.get("/api/v1/learning/paths", response_model=LearningPathsOut)
def learning_paths(jobId: str | None = Query(default=None),
                   db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Courses for every missing skill of the selected job, with the
    honest lift for each. No job -> no missing skills -> empty list
    with a note, never invented courses."""
    enabled = _enabled_provider_ids(db, user.id)
    required, matched = _gap_for_job(db, user, jobId)
    # matched is already a subset of required, so the missing list is
    # just required minus matched (match_score computes exactly that).
    _score, _matched, missing = match_score(required, matched)
    try:
        entries = [_courses_for_skill(db, user, s, required, matched, enabled) for s in missing]
    except LearningProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    note = ""
    if not jobId:
        note = "Pick a job first — learning paths are built from that job's missing skills."
    elif not enabled:
        note = "No learning provider is connected yet. Connect the free course catalogue to see courses."
    elif entries and all(not e.courses for e in entries):
        note = "No connected provider has courses for these skills yet."
    return LearningPathsOut(jobId=jobId, missing=entries, providersSearched=enabled,
                            connectedProviders=enabled, note=note)

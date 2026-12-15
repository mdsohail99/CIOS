"""Career profiles router: list, create, update, activate, delete.

Each user can maintain multiple career profiles (e.g. "Backend Engineer",
"AI Consultant") with distinct targeting rules and their own master
resume version history. Activating a profile swaps it in as the active
profile across job search, resume tailoring, settings, and apply rules.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.database import get_db
from ..core.profiles import (
    MAX_PROFILES_PER_USER,
    clean_eeo_defaults,
    clean_optional_str,
    clean_str_list,
    get_account_timezone,
    get_active_master_resume,
    get_or_create_active_profile,
    list_profiles_for_user,
    sync_profile_to_settings,
    validate_remote_preference,
)
from ..core.resume_parser import extract_profile_preview_from_resume
from ..core.security import get_current_user, get_user_settings
from ..core.storage import get_artifact_storage, user_artifact_prefix
from ..core.upload_scan import MAX_UPLOAD_BYTES, PARSABLE_UPLOAD_EXTENSIONS, validate_upload
from ..models.models import Application, CoverLetter, Profile, Resume, User
from ..schemas import (
    ExtractedProfilePreviewOut,
    ExtractProfileResumeOut,
    ProfileInput,
    ProfileOut,
    ProfileUpdateInput,
)

router = APIRouter(tags=["Profiles"])


def _profile_out(db: Session, p: Profile) -> ProfileOut:
    master = get_active_master_resume(db, p.user_id, profile_id=p.id)
    return ProfileOut(
        id=p.id,
        userId=p.user_id,
        name=p.name or "Default",
        isActive=bool(p.is_active),
        locations=list(p.location or []),
        remotePreference=p.remote_preference,
        jobTypes=list(p.job_types or []),
        industries=list(p.industries or []),
        roles=list(p.roles or []),
        salaryMin=float(p.salary_min) if p.salary_min is not None else None,
        minMatch=p.min_match,
        salaryMustBeDisclosed=bool(p.salary_must_be_disclosed),
        allowAutoApplyUndisclosedSalary=bool(p.allow_auto_apply_undisclosed_salary),
        experienceYears=p.experience_years,
        blocklistedCompanies=list(p.blocklisted_companies or []),
        blocklistedKeywords=list(p.blocklisted_keywords or []),
        workAuthorization=p.work_authorization,
        requiresSponsorship=p.requires_sponsorship,
        noticePeriod=p.notice_period,
        willingToRelocate=p.willing_to_relocate,
        eeoDefaults=dict(p.eeo_defaults) if isinstance(p.eeo_defaults, dict) else None,
        phone=p.phone,
        linkedinUrl=p.linkedin_url,
        portfolioUrl=p.portfolio_url,
        hasMasterResume=master is not None,
        masterResumeId=master.id if master else None,
        masterResumeVersion=master.version if master else None,
        masterResumeApproved=bool(master.approved) if master else False,
        createdAt=p.created_at,
        updatedAt=p.updated_at,
    )


@router.post("/api/v1/profiles/extract-resume", response_model=ExtractProfileResumeOut)
def extract_profile_resume(
    file: UploadFile = File(...),
    profile_id: str | None = Form(default=None),
    use_llm: bool = Form(default=True),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Scan and extract structured profile fields from an uploaded resume without mutating Profile."""
    if profile_id:
        owned = db.query(Profile).filter(Profile.id == profile_id, Profile.user_id == user.id).first()
        if not owned:
            raise HTTPException(status_code=404, detail="Profile not found")

    filename = file.filename or ""
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    scan = validate_upload(filename, data)
    if not scan.ok:
        raise HTTPException(status_code=422, detail=f"Upload rejected: {scan.reason}")

    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in PARSABLE_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported resume format {ext or '(none)'} — upload a .txt, .md, .pdf, or .docx file.",
        )

    try:
        preview = extract_profile_preview_from_resume(
            db, user, filename, data, use_llm=use_llm
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Unable to parse resume upload: {exc}") from exc

    return ExtractProfileResumeOut(
        extracted=ExtractedProfilePreviewOut(**preview["extracted"]),
        resumeContent=preview["resumeContent"],
        mode=preview["mode"],
        fieldsFound=preview["fieldsFound"],
        missingFields=preview["missingFields"],
    )


@router.get("/api/v1/profiles", response_model=list[ProfileOut])
def list_profiles(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    profiles = list_profiles_for_user(db, user.id)
    if not profiles:
        get_or_create_active_profile(db, user.id)
        db.commit()
        profiles = list_profiles_for_user(db, user.id)
    elif not any(p.is_active for p in profiles):
        profiles[0].is_active = True
        db.commit()
    return [_profile_out(db, p) for p in profiles]


@router.post("/api/v1/profiles", response_model=ProfileOut, status_code=201)
def create_profile(body: ProfileInput, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Profile name is required")
    existing = list_profiles_for_user(db, user.id)
    if not existing:
        get_or_create_active_profile(db, user.id)
        existing = list_profiles_for_user(db, user.id)
    if len(existing) >= MAX_PROFILES_PER_USER:
        raise HTTPException(
            status_code=409,
            detail=f"Profile limit reached ({MAX_PROFILES_PER_USER} profiles max per user).",
        )

    source: Profile | None = None
    if body.copyFromProfileId:
        source = db.query(Profile).filter(
            Profile.id == body.copyFromProfileId, Profile.user_id == user.id
        ).first()
        if not source:
            raise HTTPException(status_code=404, detail="Source profile not found")

    sent = body.model_fields_set
    remote_pref = (
        validate_remote_preference(body.remotePreference)
        if "remotePreference" in sent
        else (source.remote_preference if source else None)
    )
    locations = clean_str_list(body.locations) if "locations" in sent else (list(source.location or []) if source else [])
    job_types = clean_str_list(body.jobTypes) if "jobTypes" in sent else (list(source.job_types or []) if source else [])
    industries = clean_str_list(body.industries) if "industries" in sent else (list(source.industries or []) if source else [])
    roles = clean_str_list(body.roles) if "roles" in sent else (list(source.roles or []) if source else [])
    salary_min = (
        Decimal(str(body.salaryMin)) if ("salaryMin" in sent and body.salaryMin is not None)
        else (None if "salaryMin" in sent else (source.salary_min if source else None))
    )
    min_match = body.minMatch if "minMatch" in sent else (source.min_match if source else None)
    salary_disclosed = (
        body.salaryMustBeDisclosed if "salaryMustBeDisclosed" in sent
        else (bool(source.salary_must_be_disclosed) if source else False)
    )
    allow_undisclosed = (
        body.allowAutoApplyUndisclosedSalary if "allowAutoApplyUndisclosedSalary" in sent
        else (bool(source.allow_auto_apply_undisclosed_salary) if source else False)
    )
    exp_years = body.experienceYears if "experienceYears" in sent else (source.experience_years if source else None)
    blocked_co = (
        clean_str_list(body.blocklistedCompanies) if "blocklistedCompanies" in sent
        else (list(source.blocklisted_companies or []) if source else [])
    )
    blocked_kw = (
        clean_str_list(body.blocklistedKeywords) if "blocklistedKeywords" in sent
        else (list(source.blocklisted_keywords or []) if source else [])
    )
    work_auth = (
        clean_optional_str(body.workAuthorization) if "workAuthorization" in sent
        else (source.work_authorization if source else None)
    )
    req_spons = (
        body.requiresSponsorship if "requiresSponsorship" in sent
        else (source.requires_sponsorship if source else None)
    )
    notice = (
        clean_optional_str(body.noticePeriod) if "noticePeriod" in sent
        else (source.notice_period if source else None)
    )
    relocate = (
        body.willingToRelocate if "willingToRelocate" in sent
        else (source.willing_to_relocate if source else None)
    )
    eeo = (
        clean_eeo_defaults(body.eeoDefaults) if "eeoDefaults" in sent
        else (dict(source.eeo_defaults) if source and isinstance(source.eeo_defaults, dict) else None)
    )
    phone = (
        clean_optional_str(body.phone) if "phone" in sent
        else (source.phone if source else None)
    )
    linkedin = (
        clean_optional_str(body.linkedinUrl) if "linkedinUrl" in sent
        else (source.linkedin_url if source else None)
    )
    portfolio = (
        clean_optional_str(body.portfolioUrl) if "portfolioUrl" in sent
        else (source.portfolio_url if source else None)
    )

    if body.activate:
        for p in existing:
            p.is_active = False

    profile = Profile(
        id=str(uuid.uuid4()),
        user_id=user.id,
        name=name,
        is_active=bool(body.activate),
        location=locations,
        remote_preference=remote_pref,
        job_types=job_types,
        industries=industries,
        roles=roles,
        salary_min=salary_min,
        min_match=min_match,
        salary_must_be_disclosed=salary_disclosed,
        allow_auto_apply_undisclosed_salary=allow_undisclosed,
        experience_years=exp_years,
        blocklisted_companies=blocked_co,
        blocklisted_keywords=blocked_kw,
        work_authorization=work_auth,
        requires_sponsorship=req_spons,
        notice_period=notice,
        willing_to_relocate=relocate,
        eeo_defaults=eeo,
        phone=phone,
        linkedin_url=linkedin,
        portfolio_url=portfolio,
        timezone=get_account_timezone(db, user.id),
    )
    db.add(profile)
    db.flush()
    if profile.is_active:
        settings_row = get_user_settings(db, uuid.UUID(user.id))
        sync_profile_to_settings(db, profile, settings_row)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="profile.created",
        entity_type="profile",
        entity_id=profile.id,
        user_id=user.id,
        details={"name": profile.name, "activated": profile.is_active},
    )
    db.commit()
    db.refresh(profile)
    return _profile_out(db, profile)


@router.patch("/api/v1/profiles/{profile_id}", response_model=ProfileOut)
def update_profile(profile_id: str, body: ProfileUpdateInput, db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    profile = db.query(Profile).filter(Profile.id == profile_id, Profile.user_id == user.id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    sent = body.model_fields_set
    if "name" in sent:
        cleaned = (body.name or "").strip()
        if not cleaned:
            raise HTTPException(status_code=422, detail="Profile name cannot be empty")
        profile.name = cleaned
    if "locations" in sent:
        profile.location = clean_str_list(body.locations)
    if "remotePreference" in sent:
        profile.remote_preference = validate_remote_preference(body.remotePreference)
    if "jobTypes" in sent:
        profile.job_types = clean_str_list(body.jobTypes)
    if "industries" in sent:
        profile.industries = clean_str_list(body.industries)
    if "roles" in sent:
        profile.roles = clean_str_list(body.roles)
    if "salaryMin" in sent:
        profile.salary_min = Decimal(str(body.salaryMin)) if body.salaryMin is not None else None
    if "minMatch" in sent:
        profile.min_match = body.minMatch
    if "salaryMustBeDisclosed" in sent and body.salaryMustBeDisclosed is not None:
        profile.salary_must_be_disclosed = body.salaryMustBeDisclosed
    if "allowAutoApplyUndisclosedSalary" in sent and body.allowAutoApplyUndisclosedSalary is not None:
        profile.allow_auto_apply_undisclosed_salary = body.allowAutoApplyUndisclosedSalary
    if "experienceYears" in sent:
        profile.experience_years = body.experienceYears
    if "blocklistedCompanies" in sent:
        profile.blocklisted_companies = clean_str_list(body.blocklistedCompanies)
    if "blocklistedKeywords" in sent:
        profile.blocklisted_keywords = clean_str_list(body.blocklistedKeywords)
    if "workAuthorization" in sent:
        profile.work_authorization = clean_optional_str(body.workAuthorization)
    if "requiresSponsorship" in sent:
        profile.requires_sponsorship = body.requiresSponsorship
    if "noticePeriod" in sent:
        profile.notice_period = clean_optional_str(body.noticePeriod)
    if "willingToRelocate" in sent:
        profile.willing_to_relocate = body.willingToRelocate
    if "eeoDefaults" in sent:
        profile.eeo_defaults = clean_eeo_defaults(body.eeoDefaults)
    if "phone" in sent:
        profile.phone = clean_optional_str(body.phone)
    if "linkedinUrl" in sent:
        profile.linkedin_url = clean_optional_str(body.linkedinUrl)
    if "portfolioUrl" in sent:
        profile.portfolio_url = clean_optional_str(body.portfolioUrl)

    if profile.is_active:
        settings_row = get_user_settings(db, uuid.UUID(user.id))
        sync_profile_to_settings(db, profile, settings_row)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="profile.updated",
        entity_type="profile",
        entity_id=profile.id,
        user_id=user.id,
        details={"name": profile.name},
    )
    db.commit()
    db.refresh(profile)
    return _profile_out(db, profile)


@router.post("/api/v1/profiles/{profile_id}/activate", response_model=ProfileOut)
def activate_profile(profile_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    profile = db.query(Profile).filter(Profile.id == profile_id, Profile.user_id == user.id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    for p in list_profiles_for_user(db, user.id):
        p.is_active = p.id == profile.id
    settings_row = get_user_settings(db, uuid.UUID(user.id))
    sync_profile_to_settings(db, profile, settings_row)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="profile.activated",
        entity_type="profile",
        entity_id=profile.id,
        user_id=user.id,
        details={"name": profile.name},
    )
    db.commit()
    db.refresh(profile)
    return _profile_out(db, profile)


@router.delete("/api/v1/profiles/{profile_id}")
def delete_profile(profile_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    profiles = list_profiles_for_user(db, user.id)
    target = next((p for p in profiles if p.id == profile_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Profile not found")
    if len(profiles) <= 1:
        raise HTTPException(status_code=409, detail="Cannot delete your only profile")
    was_active = bool(target.is_active)
    uid = str(user.id)
    prof_resumes = db.query(Resume).filter(Resume.user_id == uid, Resume.profile_id == profile_id).all()
    prof_covers = db.query(CoverLetter).filter(CoverLetter.user_id == uid, CoverLetter.profile_id == profile_id).all()
    artifact_keys = [
        k
        for k in (
            *(k for r in prof_resumes for k in (r.pdf_artifact_key, r.docx_artifact_key)),
            *(k for c in prof_covers for k in (c.pdf_artifact_key, c.docx_artifact_key)),
        )
        if k
    ]
    res_ids = [r.id for r in prof_resumes]
    cov_ids = [c.id for c in prof_covers]
    if res_ids:
        db.query(Application).filter(Application.user_id == uid, Application.resume_id.in_(res_ids)).update(
            {"resume_id": None}, synchronize_session=False
        )
    if cov_ids:
        db.query(Application).filter(Application.user_id == uid, Application.cover_letter_id.in_(cov_ids)).update(
            {"cover_letter_id": None}, synchronize_session=False
        )
    for doc in (*prof_resumes, *prof_covers):
        db.delete(doc)
    db.delete(target)
    db.flush()
    next_active_id: str | None = None
    remaining = list_profiles_for_user(db, user.id)
    if was_active and remaining:
        remaining[0].is_active = True
        next_active_id = remaining[0].id
        settings_row = get_user_settings(db, uuid.UUID(user.id))
        sync_profile_to_settings(db, remaining[0], settings_row)
    elif remaining:
        active = next((p for p in remaining if p.is_active), remaining[0])
        next_active_id = active.id
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="profile.deleted",
        entity_type="profile",
        entity_id=profile_id,
        user_id=user.id,
        details={"activeProfileId": next_active_id},
    )
    db.commit()
    storage = get_artifact_storage()
    prefix = user_artifact_prefix(uid)
    for rid in res_ids:
        storage.delete_prefix(f"{prefix}documents/resume/{rid}/")
    for cid in cov_ids:
        storage.delete_prefix(f"{prefix}documents/cover_letter/{cid}/")
    for key in artifact_keys:
        try:
            storage.delete(key)
        except (OSError, ValueError, NotImplementedError):
            pass
    return {"deleted": True, "profileId": profile_id, "activeProfileId": next_active_id}

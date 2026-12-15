"""Shared career-profile and per-profile master-resume helpers.

One user may own multiple career profiles (e.g. "Backend Engineer",
"AI Consultant"), with exactly one active profile at a time and each
profile able to hold its own master resume version history.

Settings compatibility:
- Job-targeting rules (locations, job_types, salary_min, min_match,
  salary_must_be_disclosed, allow_auto_apply_undisclosed_salary) live on
  each Profile and are mirrored onto the user's Settings row whenever the
  active profile changes or is edited through /api/v1/profiles.
- Updating those fields through PATCH /api/v1/settings writes both
  Settings and the active Profile, so existing callers and direct-ORM
  test setups keep working without drift.
- Account-wide preferences (timezone, mode, auto_cap_per_day, currency,
  locale, hours_per_week, notification_preferences) stay shared across
  all of a user's profiles.
"""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..models.models import Profile, Resume, Settings

REMOTE_PREFERENCES = frozenset({"remote", "hybrid", "onsite", "any"})
MAX_PROFILES_PER_USER = 10

PROFILE_GAP_SPEC: tuple[tuple[str, str, str], ...] = (
    ("fullName", "Full name", "What full name should appear on your profile and applications?"),
    ("phone", "Phone number", "What phone number should we use on application forms?"),
    ("locations", "Preferred locations", "Which cities or regions are you targeting?"),
    ("roles", "Target roles", "What target job titles are you looking for?"),
    ("industries", "Target industries", "Which industries are you interested in (e.g. FinTech, SaaS, Healthcare)?"),
    ("jobTypes", "Job types", "Which employment types do you want (full-time, contract, part-time, internship)?"),
    ("remotePreference", "Work mode", "Do you prefer remote, hybrid, onsite, or any work mode?"),
    ("experienceYears", "Years of experience", "How many total years of professional experience do you have?"),
    ("salaryMin", "Minimum salary", "What is your minimum annual salary floor?"),
    ("workAuthorization", "Work authorization", "What is your current work authorization / visa status?"),
    ("requiresSponsorship", "Visa sponsorship", "Will you require visa sponsorship now or in the future (yes/no)?"),
    ("noticePeriod", "Notice period", "What is your notice period or earliest start availability?"),
    ("willingToRelocate", "Relocation", "Are you willing to relocate for the right role (yes/no)?"),
    ("linkedinUrl", "LinkedIn URL", "What is your LinkedIn profile URL?"),
    ("portfolioUrl", "Portfolio / GitHub URL", "Do you have a portfolio or GitHub URL to include?"),
)


def list_profiles_for_user(db: Session, user_id: str) -> list[Profile]:
    uid = str(user_id)
    return (
        db.query(Profile)
        .filter(Profile.user_id == uid)
        .order_by(Profile.created_at.asc(), Profile.id.asc())
        .all()
    )


def get_active_profile(db: Session, user_id: str) -> Profile | None:
    """Return the user's active Profile without inserting a row."""
    uid = str(user_id)
    active = (
        db.query(Profile)
        .filter(Profile.user_id == uid, Profile.is_active.is_(True))
        .order_by(Profile.created_at.asc(), Profile.id.asc())
        .first()
    )
    if active:
        return active
    return (
        db.query(Profile)
        .filter(Profile.user_id == uid)
        .order_by(Profile.created_at.asc(), Profile.id.asc())
        .first()
    )


def get_or_create_active_profile(db: Session, user_id: str) -> Profile:
    """Return the user's active Profile, creating a 'Default' profile if none exists."""
    uid = str(user_id)
    existing = get_active_profile(db, uid)
    if existing:
        if not existing.is_active:
            existing.is_active = True
            db.flush()
        return existing
    # Seed initial targeting from existing Settings if present so a legacy
    # test or install that created Settings first keeps its rules.
    settings_row = db.query(Settings).filter(Settings.user_id == uid).first()
    profile = Profile(
        id=str(uuid.uuid4()),
        user_id=uid,
        name="Default",
        is_active=True,
        location=list(settings_row.locations or []) if settings_row else [],
        job_types=list(settings_row.job_types or []) if settings_row else [],
        salary_min=settings_row.salary_min if settings_row else None,
        min_match=settings_row.min_match if settings_row else None,
        salary_must_be_disclosed=bool(settings_row.salary_must_be_disclosed) if settings_row else False,
        allow_auto_apply_undisclosed_salary=(
            bool(settings_row.allow_auto_apply_undisclosed_salary) if settings_row else False
        ),
    )
    db.add(profile)
    db.flush()
    return profile


def sync_profile_to_settings(db: Session, profile: Profile, settings_row: Settings | None = None) -> Settings:
    """Mirror an active Profile's job-targeting rules onto Settings."""
    uid = str(profile.user_id)
    s = settings_row or db.query(Settings).filter(Settings.user_id == uid).first()
    if not s:
        s = Settings(id=str(uuid.uuid4()), user_id=uid, mode="review", auto_cap_per_day=10)
        db.add(s)
        db.flush()
    s.locations = list(profile.location or [])
    s.job_types = list(profile.job_types or [])
    s.salary_min = Decimal(str(profile.salary_min)) if profile.salary_min is not None else None
    s.min_match = profile.min_match
    s.salary_must_be_disclosed = bool(profile.salary_must_be_disclosed)
    s.allow_auto_apply_undisclosed_salary = bool(profile.allow_auto_apply_undisclosed_salary)
    return s


def sync_settings_to_profile(profile: Profile, settings_row: Settings) -> None:
    """Mirror Settings targeting fields back onto the active Profile."""
    profile.location = list(settings_row.locations or [])
    profile.job_types = list(settings_row.job_types or [])
    profile.salary_min = Decimal(str(settings_row.salary_min)) if settings_row.salary_min is not None else None
    profile.min_match = settings_row.min_match
    profile.salary_must_be_disclosed = bool(settings_row.salary_must_be_disclosed)
    profile.allow_auto_apply_undisclosed_salary = bool(settings_row.allow_auto_apply_undisclosed_salary)


def sync_account_timezone(db: Session, user_id: str, tz_name: str | None) -> None:
    """Keep account-wide timezone consistent across all of a user's profiles."""
    uid = str(user_id)
    for prof in db.query(Profile).filter(Profile.user_id == uid).all():
        prof.timezone = tz_name


def get_account_timezone(db: Session, user_id: str) -> str | None:
    """Return the user's account-wide timezone (stored on profiles)."""
    uid = str(user_id)
    active = db.query(Profile).filter(Profile.user_id == uid, Profile.is_active.is_(True)).first()
    if active and active.timezone:
        return active.timezone
    any_tz = (
        db.query(Profile.timezone)
        .filter(Profile.user_id == uid, Profile.timezone.isnot(None))
        .first()
    )
    return any_tz[0] if any_tz else None


def get_active_master_resume(db: Session, user_id: str, profile_id: str | None = None) -> Resume | None:
    """Return the latest master resume for the target or active profile.

    Legacy rows with ``profile_id IS NULL`` (e.g. from test fixtures or
    pre-0010 data) resolve for the user's single/earliest profile so
    existing flows keep working, while a newly created secondary profile
    starts clean without inheriting another profile's resume.
    """
    uid = str(user_id)
    pid: str | None
    if profile_id is not None:
        pid = str(profile_id)
        prof = db.query(Profile).filter(Profile.id == pid, Profile.user_id == uid).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profile not found")
    else:
        prof = get_active_profile(db, uid)
        pid = prof.id if prof else None

    if pid is not None:
        scoped = (
            db.query(Resume)
            .filter(Resume.user_id == uid, Resume.kind == "master", Resume.profile_id == pid)
            .order_by(Resume.version.desc(), Resume.created_at.desc())
            .first()
        )
        if scoped:
            return scoped

    profiles = list_profiles_for_user(db, uid)
    is_primary_profile = not profiles or (pid is not None and profiles[0].id == pid)
    if is_primary_profile:
        return (
            db.query(Resume)
            .filter(Resume.user_id == uid, Resume.kind == "master", Resume.profile_id.is_(None))
            .order_by(Resume.version.desc(), Resume.created_at.desc())
            .first()
        )
    return None


def next_master_version(db: Session, user_id: str, profile_id: str) -> int:
    uid = str(user_id)
    latest = (
        db.query(Resume)
        .filter(Resume.user_id == uid, Resume.kind == "master", Resume.profile_id == profile_id)
        .order_by(Resume.version.desc())
        .first()
    )
    if latest:
        return latest.version + 1
    profiles = list_profiles_for_user(db, uid)
    if not profiles or profiles[0].id == profile_id:
        legacy = (
            db.query(Resume)
            .filter(Resume.user_id == uid, Resume.kind == "master", Resume.profile_id.is_(None))
            .order_by(Resume.version.desc())
            .first()
        )
        if legacy:
            return legacy.version + 1
    return 1


def clean_str_list(values: list[str] | None) -> list[str]:
    return [str(x).strip() for x in (values or []) if str(x).strip()]


def clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def clean_eeo_defaults(values: dict[str, str] | None) -> dict[str, str] | None:
    if values is None:
        return None
    return {
        str(k).strip(): str(v).strip()
        for k, v in values.items()
        if str(k).strip() and str(v).strip()
    }


def validate_remote_preference(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if cleaned not in REMOTE_PREFERENCES:
        raise HTTPException(status_code=422, detail="remotePreference must be remote|hybrid|onsite|any")
    return cleaned


def validate_safe_http_url(value: str | None, *, field_name: str = "url") -> str | None:
    """Validate that a profile link is an http(s) URL with a hostname (no javascript:/data:)."""
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if any(ord(ch) < 32 or ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_name} must not contain whitespace or control characters")
    if not cleaned.lower().startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        raise ValueError(f"{field_name} must be a valid http(s) URL")
    return cleaned[:500]


def compute_profile_gaps(user: Any, profile: Profile | None) -> dict[str, Any]:
    """Compute profile completeness percentage, filled keys, and missing fields with human questions."""
    if profile is None:
        all_missing = [
            {"field": field, "label": label, "question": question}
            for field, label, question in PROFILE_GAP_SPEC
        ]
        return {
            "profileId": "",
            "profileName": "Default",
            "completenessPct": 0,
            "filled": [],
            "missing": all_missing,
        }

    checks: dict[str, bool] = {
        "fullName": bool(str(getattr(user, "name", "") or "").strip()),
        "phone": bool(str(profile.phone or "").strip()),
        "locations": bool([x for x in (profile.location or []) if str(x).strip()]),
        "roles": bool([x for x in (profile.roles or []) if str(x).strip()]),
        "industries": bool([x for x in (profile.industries or []) if str(x).strip()]),
        "jobTypes": bool([x for x in (profile.job_types or []) if str(x).strip()]),
        "remotePreference": bool(str(profile.remote_preference or "").strip()),
        "experienceYears": profile.experience_years is not None,
        "salaryMin": profile.salary_min is not None,
        "workAuthorization": bool(str(profile.work_authorization or "").strip()),
        "requiresSponsorship": profile.requires_sponsorship is not None,
        "noticePeriod": bool(str(profile.notice_period or "").strip()),
        "willingToRelocate": profile.willing_to_relocate is not None,
        "linkedinUrl": bool(str(profile.linkedin_url or "").strip()),
        "portfolioUrl": bool(str(profile.portfolio_url or "").strip()),
    }

    filled: list[str] = []
    missing: list[dict[str, str]] = []
    for field, label, question in PROFILE_GAP_SPEC:
        if checks.get(field):
            filled.append(field)
        else:
            missing.append({"field": field, "label": label, "question": question})

    pct = round((len(filled) / len(PROFILE_GAP_SPEC)) * 100)
    return {
        "profileId": str(profile.id),
        "profileName": str(profile.name or "Default"),
        "completenessPct": pct,
        "filled": filled,
        "missing": missing,
    }

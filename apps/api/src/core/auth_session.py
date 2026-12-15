"""Shared session token, cookie, and onboarding helpers for auth & mobile-access routers."""
from __future__ import annotations

import uuid

from fastapi import Request, Response
from sqlalchemy.orm import Session

from ..models.models import User
from .config import settings
from .profiles import get_account_timezone, get_active_profile
from .security import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    create_access_token,
    create_refresh_token,
)


def onboarding_status(db: Session, user: User) -> dict:
    """Compute required profile onboarding completeness for ``user``."""
    profile = get_active_profile(db, user.id)
    missing = []
    if not (user.name or "").strip():
        missing.append("name")
    if not (profile.location if profile else None):
        missing.append("locations")
    if not (profile.job_types if profile else None):
        missing.append("jobTypes")
    return {
        "complete": not missing,
        "missing": missing,
        "profile": {
            "name": user.name,
            "locations": list(profile.location or []) if profile else [],
            "jobTypes": list(profile.job_types or []) if profile else [],
            "timezone": get_account_timezone(db, user.id),
        },
    }


def tokens_for(user: User) -> dict:
    """Mint an access/refresh token pair for ``user``."""
    return {
        "accessToken": create_access_token(uuid.UUID(user.id), getattr(user, "role", "user") or "user"),
        "refreshToken": create_refresh_token(uuid.UUID(user.id)),
        "expiresInSeconds": settings.jwt_expires_seconds,
        "tokenType": "Bearer",
    }


def is_https_request(request: Request | None) -> bool:
    """Return True when the request arrived over HTTPS directly or behind an HTTPS proxy."""
    if request is None:
        return False
    if request.url.scheme == "https":
        return True
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    return forwarded == "https"


def set_auth_cookies(response: Response, tokens: dict, request: Request | None = None) -> None:
    """Issue HttpOnly, SameSite=Lax access and refresh cookies alongside JSON tokens."""
    secure = settings.environment != "local" or is_https_request(request)
    response.set_cookie(
        key=ACCESS_COOKIE,
        value=tokens["accessToken"],
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=settings.jwt_expires_seconds,
        path="/",
    )
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=tokens["refreshToken"],
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=settings.refresh_expires_seconds,
        path="/auth",
    )

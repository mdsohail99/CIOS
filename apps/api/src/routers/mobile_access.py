"""Mobile Access router: embedded tsnet Tailnet lifecycle + 60-second QR quick-pair.

Endpoints (locked shared API contract):
- ``GET  /api/v1/mobile-access/status``
- ``POST /api/v1/mobile-access/enable``
- ``POST /api/v1/mobile-access/disable``
- ``POST /api/v1/mobile-access/pair-token``
- ``POST /api/v1/mobile-access/pair-exchange``
"""
from __future__ import annotations

import hashlib
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.auth_session import onboarding_status as _onboarding_status
from ..core.auth_session import set_auth_cookies as _set_auth_cookies
from ..core.auth_session import tokens_for as _tokens_for
from ..core.database import get_db
from ..core.security import get_current_user, require_role
from ..core.state_store import get_state_store
from ..core.tailnet import get_tailnet_manager, validate_tailnet_hostname
from ..models.models import User

router = APIRouter(prefix="/api/v1/mobile-access", tags=["Mobile Access"])

PAIR_TOKEN_TTL_SECONDS = 60
_PAIR_KEY_PREFIX = "mobile_pair:"


def _hash_pair_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _pair_store_key(raw_token: str) -> str:
    return f"{_PAIR_KEY_PREFIX}{_hash_pair_token(raw_token)}"


class MobileAccessStatusOut(BaseModel):
    enabled: bool
    state: Literal["disabled", "starting", "needs_auth", "connected", "error", "unavailable"]
    transport: Literal["embedded", "system", "none"] = "none"
    binaryAvailable: bool
    systemTailscaleAvailable: bool = False
    tailnetUrl: str | None = None
    authUrl: str | None = None
    hostname: str
    error: str | None = None


class MobileAccessEnableIn(BaseModel):
    hostname: str | None = None


class MobilePairTokenOut(BaseModel):
    pairUrl: str
    expiresInSeconds: int
    expiresAt: str


class MobilePairExchangeIn(BaseModel):
    token: str


@router.get("/status", response_model=MobileAccessStatusOut)
def mobile_access_status(_user: User = Depends(get_current_user)) -> MobileAccessStatusOut:
    return MobileAccessStatusOut(**get_tailnet_manager().status())


@router.post("/enable", response_model=MobileAccessStatusOut)
def mobile_access_enable(
    body: MobileAccessEnableIn | None = Body(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(require_role("owner")),
) -> MobileAccessStatusOut:
    raw_hostname = body.hostname if body is not None else None
    try:
        clean_hostname = validate_tailnet_hostname(raw_hostname)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    status = get_tailnet_manager().enable(hostname=clean_hostname)
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="mobile_access.enabled",
        entity_type="mobile_access",
        entity_id=status["hostname"],
        user_id=user.id,
        details={
            "hostname": status["hostname"],
            "state": status["state"],
            "transport": status["transport"],
            "binary_available": status["binaryAvailable"],
            "system_tailscale_available": status["systemTailscaleAvailable"],
        },
    )
    db.commit()
    return MobileAccessStatusOut(**status)


@router.post("/disable", response_model=MobileAccessStatusOut)
def mobile_access_disable(
    db: Session = Depends(get_db),
    user: User = Depends(require_role("owner")),
) -> MobileAccessStatusOut:
    status = get_tailnet_manager().disable()
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="mobile_access.disabled",
        entity_type="mobile_access",
        entity_id=status["hostname"],
        user_id=user.id,
        details={"hostname": status["hostname"], "state": status["state"]},
    )
    db.commit()
    return MobileAccessStatusOut(**status)


@router.post("/pair-token", response_model=MobilePairTokenOut)
def mobile_access_pair_token(
    user: User = Depends(require_role("owner")),
) -> MobilePairTokenOut:
    manager = get_tailnet_manager()
    status = manager.status()
    tailnet_url = status.get("tailnetUrl")
    if not (status.get("enabled") and status.get("state") == "connected" and tailnet_url):
        raise HTTPException(
            status_code=409,
            detail="Mobile access must be connected before generating a pair token",
        )

    raw_token = secrets.token_urlsafe(32)
    key = _pair_store_key(raw_token)
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=PAIR_TOKEN_TTL_SECONDS)

    get_state_store().set(
        key,
        {
            "user_id": str(user.id),
            "generation": manager.generation,
            "expires_at": time.time() + PAIR_TOKEN_TTL_SECONDS,
            "single_use": True,
        },
        ttl_seconds=float(PAIR_TOKEN_TTL_SECONDS),
    )
    manager.track_pair_token_key(key)

    pair_url = f"{str(tailnet_url).rstrip('/')}/login?pair={raw_token}"
    return MobilePairTokenOut(
        pairUrl=pair_url,
        expiresInSeconds=PAIR_TOKEN_TTL_SECONDS,
        expiresAt=expires_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


@router.post("/pair-exchange")
def mobile_access_pair_exchange(
    body: MobilePairExchangeIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    manager = get_tailnet_manager()
    raw_token = (body.token or "").strip()
    if not raw_token or not manager.is_connected():
        raise HTTPException(status_code=401, detail="Pair token invalid or expired")

    key = _pair_store_key(raw_token)
    entry = get_state_store().consume_once(key)
    manager.untrack_pair_token_key(key)

    if not isinstance(entry, dict):
        raise HTTPException(status_code=401, detail="Pair token invalid or expired")
    if entry.get("generation") != manager.generation:
        raise HTTPException(status_code=401, detail="Pair token invalid or expired")
    if time.time() > float(entry.get("expires_at", 0)):
        raise HTTPException(status_code=401, detail="Pair token invalid or expired")

    user_id = str(entry.get("user_id") or "")
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="Pair token invalid or expired")

    tokens = _tokens_for(user)
    _set_auth_cookies(response, tokens, request=request)
    onboarding = _onboarding_status(db, user)

    write_audit(
        db,
        actor=f"user:{user.id}",
        action="mobile_access.pair_exchanged",
        entity_type="mobile_access",
        entity_id=str(user.id),
        user_id=user.id,
        details={"hostname": manager.hostname},
    )
    db.commit()

    return {
        **tokens,
        "user": {
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "role": getattr(user, "role", "user") or "user",
            "authProvider": getattr(user, "auth_provider", "local") or "local",
            "createdAt": user.created_at,
        },
        "onboardingComplete": onboarding["complete"],
        "missingProfileFields": onboarding["missing"],
    }

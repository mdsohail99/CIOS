"""Registration / onboarding, persistent refresh-token revocation,
user-timezone cap day, and the launch gate.

- Registration: validated input, password rules, first user is owner,
  later users are regular users, duplicate email rejected, audit-logged.
- Revocation: stored in the database (revoked_refresh_tokens), so a
  restart does not forget it. The restart test below builds a real
  throwaway file DB, revokes, tears the engine down, rebuilds it from
  the same file ("restart"), and verifies the token is still rejected.
- Timezone: Profile.timezone drives the cap day; unset means UTC.
  No hardcoded city anywhere, including defaults.
"""
from __future__ import annotations

import os
import tempfile
from datetime import UTC, date, datetime

import pytest
from _helpers import HEADERS, _override_db, make_job, make_master_resume, set_auto_mode
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.core import security as security_mod
from src.core.apply import cap_today, cap_today_for_user
from src.core.config import settings as app_settings
from src.core.database import Base, get_db
from src.main import app
from src.models.models import AuditLog, Profile, RevokedRefreshToken, Settings, User


@pytest.fixture(autouse=True)
def _no_rate_limit():
    """Rate limiting (10/min on /auth/register and /auth/login) is a
    shipped behaviour, not what these tests measure — and the bucket is
    shared across the whole pytest process. Disable it for this module
    so test count, not timing, decides the outcome."""
    old = app_settings.rate_limit_enabled
    app_settings.rate_limit_enabled = False
    yield
    app_settings.rate_limit_enabled = old


def _register(client, email="new@example.com", password="CorrectHorse123", name=None):
    body = {"email": email, "password": password}
    if name is not None:
        body["name"] = name
    return client.post("/auth/register", json=body)


def _auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# --- Registration ---------------------------------------------------------

def test_register_creates_user_profile_and_tokens(client, db):
    r = _register(client, name="Test Person")
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["accessToken"] and data["refreshToken"]
    assert data["user"]["email"] == "new@example.com"
    assert data["onboardingComplete"] is False
    assert data["missingProfileFields"] == ["locations", "jobTypes"]
    user = db.query(User).filter(User.email == "new@example.com").first()
    assert user is not None and user.password_hash and user.password_hash != "CorrectHorse123"
    assert user.auth_provider == "local"
    assert db.query(Profile).filter(Profile.user_id == user.id).first() is not None
    assert db.query(AuditLog).filter(AuditLog.action == "auth.registered").count() == 1


def test_first_registered_user_is_owner_later_users_are_users(client, db):
    r1 = _register(client, email="first@example.com")
    r2 = _register(client, email="second@example.com")
    assert r1.status_code == 201 and r2.status_code == 201, (r1.text, r2.text)
    assert db.query(User).filter(User.email == "first@example.com").first().role == "owner"
    assert db.query(User).filter(User.email == "second@example.com").first().role == "user"


def test_first_registrant_is_owner_after_install_token_use(client, db):
    """The per-install holder is not a registrant: using the install
    token first must not stop the first real registrant becoming
    owner, and the second registrant is a regular user."""
    from src.core.security import get_local_install_user

    me = client.get("/auth/me", headers=HEADERS)
    assert me.status_code == 200
    holder = get_local_install_user(db)
    assert me.json()["id"] == holder.id
    assert me.json()["name"] is None  # no baked-in display name
    r = _register(client, email="first@example.com")
    assert r.status_code == 201, r.text
    assert db.query(User).filter(User.email == "first@example.com").first().role == "owner"
    r2 = _register(client, email="second@example.com")
    assert r2.status_code == 201, r2.text
    assert db.query(User).filter(User.email == "second@example.com").first().role == "user"
    assert holder.role == "user"


def test_register_duplicate_email_is_409(client):
    assert _register(client).status_code == 201
    r = _register(client)
    assert r.status_code == 409, r.text


def test_register_rejects_weak_passwords_and_bad_email(client):
    assert _register(client, email="a@example.com", password="short1").status_code == 422
    assert _register(client, email="a2@example.com", password="1234567").status_code == 422
    assert _register(client, email="not-an-email", password="simplepass").status_code == 422
    # Relaxed local sign-up: 8+ characters works without forced letter+digit mix.
    assert _register(client, email="b@example.com", password="simplepass").status_code == 201
    assert _register(client, email="c@example.com", password="12345678").status_code == 201


def test_login_after_register_and_local_install_user_still_works(client, db):
    assert _register(client).status_code == 201
    r = client.post("/auth/login", json={"email": "new@example.com", "password": "CorrectHorse123"})
    assert r.status_code == 200, r.text
    assert r.json()["onboardingComplete"] is False
    assert r.json()["missingProfileFields"] == ["name", "locations", "jobTypes"]
    # Local-install path alongside registration: unchanged, and the
    # holder is the same identity the fixture/user rows belong to.
    from src.core.security import get_local_install_user

    me = client.get("/auth/me", headers=HEADERS)
    assert me.status_code == 200 and me.json()["id"] == get_local_install_user(db).id
    assert me.json()["name"] is None


# --- Onboarding -----------------------------------------------------------

def test_onboarding_flow_completes_and_me_reflects_it(client, db):
    assert _register(client).status_code == 201
    login = client.post("/auth/login", json={"email": "new@example.com", "password": "CorrectHorse123"})
    headers = _auth_headers(login.json()["accessToken"])
    client.cookies.clear()
    assert client.get("/auth/onboarding", headers=headers).json() == {
        "complete": False, "missing": ["name", "locations", "jobTypes"],
        "profile": {"name": None, "locations": [], "jobTypes": [], "timezone": None},
    }
    # Partial completion is reported honestly, not as done.
    r = client.post("/auth/onboarding", json={"name": "Test Person", "locations": ["Remote"]}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["complete"] is False and r.json()["missing"] == ["jobTypes"]
    r = client.post("/auth/onboarding", json={"jobTypes": ["full-time"]}, headers=headers)
    assert r.json()["complete"] is True and r.json()["missing"] == []
    me = client.get("/auth/me", headers=headers).json()
    assert me["onboardingComplete"] is True and me["missingProfileFields"] == []
    assert db.query(AuditLog).filter(AuditLog.action == "auth.onboarding_completed").count() == 1


def test_onboarding_rejects_unknown_timezone(client):
    assert _register(client).status_code == 201
    login = client.post("/auth/login", json={"email": "new@example.com", "password": "CorrectHorse123"})
    headers = _auth_headers(login.json()["accessToken"])
    client.cookies.clear()
    r = client.post("/auth/onboarding", json={"timezone": "Not/AZone"}, headers=headers)
    assert r.status_code == 422, r.text


# --- Persistent revocation --------------------------------------------------

def test_no_in_memory_revocation_set_remains():
    assert not hasattr(security_mod, "REVOKED_REFRESH_TOKENS")


def test_refresh_rotates_and_old_token_is_rejected(client):
    assert _register(client).status_code == 201
    login = client.post("/auth/login", json={"email": "new@example.com", "password": "CorrectHorse123"})
    refresh_token = login.json()["refreshToken"]
    # Exercise non-cookie JSON-body refresh (CLI/Tauri path; cookie-CSRF is tested separately).
    client.cookies.clear()
    r = client.post("/auth/refresh", json={"refreshToken": refresh_token})
    assert r.status_code == 200, r.text
    assert r.json()["refreshToken"] != refresh_token
    # Rotation revoked the presented token: replaying it fails.
    client.cookies.clear()
    r2 = client.post("/auth/refresh", json={"refreshToken": refresh_token})
    assert r2.status_code == 401, r2.text
    # And the revocation is a database row, not memory.
    assert db_count_revoked() == 1


def db_count_revoked() -> int:
    from _helpers import TestingSession

    s = TestingSession()
    try:
        return s.query(RevokedRefreshToken).count()
    finally:
        s.close()


def test_revocation_survives_restart():
    """The restart test: a throwaway file DB (never the real cios.db).
    Revoke, tear the engine down, rebuild it from the same file as a
    fresh process would, and verify the token is still rejected."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "restart.db")
        engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
        engine2 = None
        Base.metadata.create_all(bind=engine)
        factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

        def _override():
            session = factory()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = _override
        try:
            c1 = TestClient(app)
            assert _register(c1, email="restart@example.com").status_code == 201
            login = c1.post("/auth/login", json={"email": "restart@example.com",
                                                 "password": "CorrectHorse123"})
            refresh_token = login.json()["refreshToken"]
            c1.cookies.clear()
            assert c1.post("/auth/revoke", json={"refreshToken": refresh_token}).status_code == 204
            assert c1.post("/auth/refresh", json={"refreshToken": refresh_token}).status_code == 401

            # --- simulated restart: new engine, new sessions, same file ---
            engine.dispose()
            engine2 = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
            factory2 = sessionmaker(bind=engine2, autoflush=False, autocommit=False, future=True)

            def _override2():
                session = factory2()
                try:
                    yield session
                finally:
                    session.close()

            app.dependency_overrides[get_db] = _override2
            c2 = TestClient(app)
            # The revoked token is STILL rejected after the restart.
            assert c2.post("/auth/refresh", json={"refreshToken": refresh_token}).status_code == 401
            # And a fresh login still works — the DB is alive, not wedged.
            login2 = c2.post("/auth/login", json={"email": "restart@example.com",
                                                  "password": "CorrectHorse123"})
            assert login2.status_code == 200, login2.text
            c2.cookies.clear()
            assert c2.post("/auth/refresh",
                           json={"refreshToken": login2.json()["refreshToken"]}).status_code == 200
        finally:
            engine.dispose()
            if engine2 is not None:
                engine2.dispose()
            app.dependency_overrides[get_db] = _override_db


# --- User timezone + cap day ------------------------------------------------

def test_settings_timezone_round_trips_and_invalid_is_422(client, db, user):
    r = client.patch("/api/v1/settings", json={"timezone": "Australia/Sydney"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["timezone"] == "Australia/Sydney"
    assert client.get("/api/v1/settings", headers=HEADERS).json()["timezone"] == "Australia/Sydney"
    assert client.patch("/api/v1/settings", json={"timezone": "No/SuchZone"}, headers=HEADERS).status_code == 422
    # Clearing returns to the UTC default.
    r = client.patch("/api/v1/settings", json={"timezone": None}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["timezone"] is None


def test_unset_timezone_means_utc(client, db, user):
    assert client.get("/api/v1/settings", headers=HEADERS).json()["timezone"] is None
    assert cap_today_for_user(db, user.id) == datetime.now(UTC).date()


class _FrozenDatetime:
    """datetime stand-in frozen at 2026-06-01 15:00 UTC: that instant is
    2026-06-02 01:00 in Sydney (+10) and 2026-06-01 11:00 in New York
    (-4) — so the three cap days differ / coincide exactly as the
    timezone, not the clock, decides."""
    _fixed = datetime(2026, 6, 1, 15, 0, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls._fixed if tz is None else cls._fixed.astimezone(tz)


def test_cap_day_boundary_follows_set_timezone(client, db, user, monkeypatch):
    monkeypatch.setattr("src.core.apply.datetime", _FrozenDatetime)
    assert cap_today() == date(2026, 6, 1)  # UTC default
    assert cap_today("Australia/Sydney") == date(2026, 6, 2)
    assert cap_today("America/New_York") == date(2026, 6, 1)
    profile = Profile(id="tz-profile", user_id=user.id)
    db.add(profile)
    db.commit()
    profile.timezone = "Australia/Sydney"
    db.commit()
    assert cap_today_for_user(db, user.id) == date(2026, 6, 2)
    profile.timezone = "America/New_York"
    db.commit()
    assert cap_today_for_user(db, user.id) == date(2026, 6, 1)
    profile.timezone = None
    db.commit()
    assert cap_today_for_user(db, user.id) == date(2026, 6, 1)


def test_prepare_cap_uses_user_timezone_date(client, db, user, monkeypatch):
    monkeypatch.setattr("src.core.apply.datetime", _FrozenDatetime)
    make_master_resume(db, user, approved=True)
    set_auto_mode(db, user, cap=10)
    profile = db.query(Profile).filter(Profile.user_id == user.id).first()
    if not profile:
        profile = Profile(id="tz-profile-2", user_id=user.id)
        db.add(profile)
        db.commit()
    profile.timezone = "Australia/Sydney"
    db.commit()
    job = make_job(db)
    r = client.post(f"/api/v1/jobs/{job.id}/apply", json={"mode": "auto"},
                    headers={**HEADERS, "Idempotency-Key": "tz-cap-1"})
    assert r.status_code == 201, r.text
    s = db.query(Settings).filter(Settings.user_id == user.id).first()
    # 15:00 UTC on 1 June is 2 June in Sydney: the cap day is the
    # user's date, not the UTC date.
    assert s.auto_applied_date == date(2026, 6, 2)


# --- Launch gate ------------------------------------------------------------

def test_launch_gate_reports_and_never_blocks_local_use(client):
    # This module disables rate limiting (see _no_rate_limit above);
    # the gate's rate-limit check exercises the real middleware, so
    # re-enable it for this test only.
    old = app_settings.rate_limit_enabled
    app_settings.rate_limit_enabled = True
    try:
        r = client.get("/auth/launch-gate", headers=HEADERS)
    finally:
        app_settings.rate_limit_enabled = old
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["localUseBlocked"] is False
    by_id = {c["id"]: c for c in data["checks"]}
    # Live-exercised code checks pass for real now, not vacuously.
    assert by_id["persistent_revocation"]["status"] == "pass"
    assert by_id["auth_live"]["status"] == "pass"
    assert "exercised live" in by_id["auth_live"]["detail"]
    assert by_id["rate_limits"]["status"] == "pass"
    assert "429" in by_id["rate_limits"]["detail"]
    assert by_id["audit_chain"]["status"] == "pass"
    # Human-evidence items stay honestly manual when no docs/evidence/ directory is shipped.
    assert by_id["backups_tested"]["status"] == "manual"
    assert by_id["incident_runbook"]["status"] == "manual"
    assert by_id["penetration_test"]["status"] == "manual"
    assert by_id["scraping_legal_review"]["status"] == "manual"
    assert by_id["dependency_secret_scan"]["status"] == "manual"
    assert by_id["pii_encryption_redaction"]["status"] == "manual"
    assert by_id["privacy_terms_export_delete"]["status"] == "manual"
    # So the gate is not ready — and the report says so instead of
    # pretending otherwise.
    assert data["launchReady"] is False
    assert client.get("/health").json()["status"] == "ok"


def test_read_evidence_parses_marker_lines_from_directory(tmp_path, monkeypatch):
    from src.core import security as sec

    ev_dir = tmp_path / "evidence"
    ev_dir.mkdir()
    (ev_dir / "drill.md").write_text(
        "# Backup drill\nLaunch-gate: backups_tested: PASS verified restore\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sec, "_EVIDENCE_DIR", ev_dir)
    found = sec._read_evidence()
    assert found["backups_tested"] == ("drill.md", "verified restore")

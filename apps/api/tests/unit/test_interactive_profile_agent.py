"""Unit tests for Interactive Resume Import + Full-App CIOS Conversational AI Agent."""
from __future__ import annotations

import io
import uuid
from decimal import Decimal

import pytest
from _helpers import HEADERS, make_job

from src.core.profiles import (
    MAX_PROFILES_PER_USER,
    compute_profile_gaps,
    get_or_create_active_profile,
)
from src.core.resume_parser import extract_profile_fields_from_resume_content
from src.models.models import (
    Application,
    AuditLog,
    FollowUp,
    NetworkingContact,
    Profile,
    Resume,
    SavedSearch,
)
from src.plugins.agent.runner import AgentToolContext, run_agent_chat
from src.plugins.agent.service_loader import load_agent_worker


def test_compute_profile_gaps_tracks_completeness_and_falsy_filled_values(db, user):
    user.name = ""
    profile = get_or_create_active_profile(db, user.id)
    profile.phone = None
    profile.location = []
    profile.roles = []
    profile.industries = []
    profile.job_types = []
    profile.remote_preference = None
    profile.experience_years = None
    profile.salary_min = None
    profile.work_authorization = None
    profile.requires_sponsorship = None
    profile.notice_period = None
    profile.willing_to_relocate = None
    profile.linkedin_url = None
    profile.portfolio_url = None
    db.commit()

    empty_gaps = compute_profile_gaps(user, profile)
    assert empty_gaps["profileId"] == profile.id
    assert empty_gaps["completenessPct"] == 0
    assert empty_gaps["filled"] == []
    assert len(empty_gaps["missing"]) == 15
    assert all({"field", "label", "question"} <= set(m.keys()) for m in empty_gaps["missing"])

    # Fill every single field including explicit False and 0 values
    user.name = "Ada Lovelace"
    profile.phone = "+61 400 123 456"
    profile.location = ["Sydney"]
    profile.roles = ["Backend Engineer"]
    profile.industries = ["FinTech"]
    profile.job_types = ["full-time"]
    profile.remote_preference = "remote"
    profile.experience_years = 0
    profile.salary_min = Decimal(0)
    profile.work_authorization = "Australian Citizen"
    profile.requires_sponsorship = False
    profile.notice_period = "2 weeks"
    profile.willing_to_relocate = False
    profile.linkedin_url = "https://linkedin.com/in/ada"
    profile.portfolio_url = "https://github.com/ada"
    db.commit()

    full_gaps = compute_profile_gaps(user, profile)
    assert full_gaps["completenessPct"] == 100
    assert full_gaps["missing"] == []
    assert len(full_gaps["filled"]) == 15


def test_extract_resume_endpoint_extracts_explicit_preferences_and_reports_missing_fields(client, db, user):
    resume_md = (
        b"Jane Smith\n"
        b"Senior Backend Engineer\n"
        b"jane@example.com | +1 415-555-0100 | Austin, TX | https://linkedin.com/in/janesmith\n\n"
        b"Summary\n"
        b"8+ years building Python APIs. Industries: FinTech, SaaS. Seeking full-time, remote-only roles.\n"
        b"Work Authorization: US Citizen. No visa sponsorship required. Notice period: 2 weeks. "
        b"Willing to relocate.\n\n"
        b"Skills\nPython, FastAPI, PostgreSQL, Docker\n"
    )

    resp = client.post(
        "/api/v1/profiles/extract-resume",
        files={"file": ("jane_resume.md", io.BytesIO(resume_md), "text/markdown")},
        data={"use_llm": "false"},
        headers=HEADERS,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    ext = body["extracted"]
    assert ext["fullName"] == "Jane Smith"
    assert ext["industries"] == ["FinTech", "SaaS"]
    assert "full-time" in ext["jobTypes"]
    assert ext["remotePreference"] == "remote"
    assert ext["workAuthorization"] == "US Citizen"
    assert ext["requiresSponsorship"] is False
    assert ext["noticePeriod"] == "2 weeks"
    assert ext["willingToRelocate"] is True
    assert "salaryMin" in body["missingFields"]
    assert "workAuthorization" not in body["missingFields"]

    # Sparse resume must NOT invent optional preference fields
    sparse_md = (
        b"Alex Minimal\n"
        b"Software Engineer\n"
        b"alex@example.com\n\n"
        b"Skills\nPython\n"
    )
    resp2 = client.post(
        "/api/v1/profiles/extract-resume",
        files={"file": ("alex.md", io.BytesIO(sparse_md), "text/markdown")},
        data={"use_llm": "false"},
        headers=HEADERS,
    )
    assert resp2.status_code == 200, resp2.text
    ext2 = resp2.json()["extracted"]
    assert ext2["industries"] == []
    assert ext2["jobTypes"] == []
    assert ext2["remotePreference"] is None
    assert ext2["workAuthorization"] is None
    assert ext2["requiresSponsorship"] is None
    assert ext2["noticePeriod"] is None
    assert ext2["willingToRelocate"] is None
    assert "remotePreference" in resp2.json()["missingFields"]
    assert "workAuthorization" in resp2.json()["missingFields"]


def test_extract_profile_fields_from_stored_resume_content():
    extracted = extract_profile_fields_from_resume_content({
        "name": "Sam Builder",
        "headline": "Staff ML Engineer",
        "phone": "+44 7700 900123",
        "location": "London, UK",
        "linkedin": "https://linkedin.com/in/sambuilder",
        "github": "https://github.com/sambuilder",
        "summary": "10+ years in AI. Hybrid work preferred. British Citizen. Available immediately.",
        "skills": ["Python", "PyTorch"],
    })
    assert extracted["fullName"] == "Sam Builder"
    assert extracted["location"] == ["London, UK"]
    assert extracted["remotePreference"] == "hybrid"
    assert extracted["workAuthorization"] == "British Citizen"
    assert extracted["requiresSponsorship"] is False
    assert extracted["noticePeriod"] == "Available immediately"
    assert extracted["portfolioUrl"] == "https://github.com/sambuilder"


def test_complete_profile_intent_and_offline_chat_lists_missing_questions(db, user):
    _graph_mod, tools_mod = load_agent_worker()
    for phrase in (
        "complete my profile",
        "show missing profile fields",
        "fill the remaining profile fields",
        "ask me to complete my profile",
    ):
        assert tools_mod.parse_intent(phrase)["intent"] == "complete_profile"
        planned = tools_mod.plan(phrase)
        assert planned == [{"tool": "get_profile_gaps", "params": {}}]

    res = run_agent_chat(db, user, "complete my profile")
    assert res["intent"] == "complete_profile"
    assert "complete" in res["reply"].lower()
    assert any(c.get("kind") == "profile" for c in res["cards"])


def test_profile_tools_full_lifecycle_and_guards(db, user):
    ctx = AgentToolContext(db, user)
    bag: dict = {}

    # 1. list_profiles creates default if needed
    listed = ctx.list_profiles_tool({}, bag)
    assert listed["summary"]["count"] >= 1
    assert listed["cards"][0]["kind"] == "profile"

    # 2. create_profile + audit log + unique name guard
    created = ctx.create_profile_tool(
        {
            "name": "AI Consultant",
            "roles": ["AI Engineer", "ML Architect"],
            "locations": ["Sydney", "Remote"],
            "industries": ["AI", "SaaS"],
            "jobTypes": ["contract"],
            "remotePreference": "remote",
            "experienceYears": 7,
            "salaryMin": 160000,
            "activate": True,
        },
        bag,
    )
    assert created["summary"]["name"] == "AI Consultant"
    assert created["summary"]["isActive"] is True
    assert created["cards"][0]["kind"] == "profile"
    assert (
        db.query(AuditLog)
        .filter(AuditLog.user_id == user.id, AuditLog.action == "agent.create_profile")
        .first()
        is not None
    )

    with pytest.raises(ValueError, match="already exists"):
        ctx.create_profile_tool({"name": "ai consultant"}, bag)

    # 3. switch_profile by case-insensitive name + audit log
    default_name = listed["summary"]["profiles"][0]["name"]
    switched = ctx.switch_profile_tool({"name": default_name.lower()}, bag)
    assert switched["summary"]["name"] == default_name
    assert switched["summary"]["isActive"] is True
    assert (
        db.query(AuditLog)
        .filter(AuditLog.user_id == user.id, AuditLog.action == "agent.switch_profile")
        .first()
        is not None
    )

    # 4. fill_profile_from_resume (fills blank only, then overwrite=True)
    active = get_or_create_active_profile(db, user.id)
    active.phone = "+1 555-0000"
    active.roles = []
    active.work_authorization = None
    db.commit()

    master = Resume(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=active.id,
        kind="master",
        approved=True,
        version=1,
        content={
            "name": "Resume Name",
            "phone": "+1 999-9999",
            "headline": "Principal Backend Engineer",
            "location": "Melbourne",
            "summary": "12+ years in FinTech. Industries: FinTech. Australian Citizen. 4 weeks notice.",
            "linkedin": "https://linkedin.com/in/resumename",
        },
    )
    db.add(master)
    db.commit()

    filled = ctx.fill_profile_from_resume_tool({}, bag)
    assert "roles" in filled["summary"]["updated"]
    assert "phone" not in filled["summary"]["updated"]  # preserved existing non-blank phone
    assert active.phone == "+1 555-0000"

    overwritten = ctx.fill_profile_from_resume_tool({"overwrite": True}, bag)
    assert "phone" in overwritten["summary"]["updated"]
    db.refresh(active)
    assert active.phone == "+1 999-9999"
    assert (
        db.query(AuditLog)
        .filter(AuditLog.user_id == user.id, AuditLog.action == "agent.fill_profile_from_resume")
        .first()
        is not None
    )

    # 5. update_profile_fields validation & persistence
    upd = ctx.update_profile_fields_tool(
        {
            "salaryMin": 180000,
            "willingToRelocate": False,
            "portfolioUrl": "https://github.com/resumename",
            "blocklistedCompanies": ["SpamCorp"],
        },
        bag,
    )
    assert set(upd["summary"]["updated"]) == {
        "salaryMin",
        "willingToRelocate",
        "portfolioUrl",
        "blocklistedCompanies",
    }
    assert (
        db.query(AuditLog)
        .filter(AuditLog.user_id == user.id, AuditLog.action == "agent.update_profile")
        .first()
        is not None
    )

    with pytest.raises(ValueError, match="remotePreference"):
        ctx.update_profile_fields_tool({"remotePreference": "spaceship"}, bag)
    with pytest.raises(ValueError, match="http"):
        ctx.update_profile_fields_tool({"linkedinUrl": "javascript:alert(1)"}, bag)
    with pytest.raises(ValueError, match="experienceYears"):
        ctx.update_profile_fields_tool({"experienceYears": -2}, bag)
    with pytest.raises(ValueError, match="salaryMin"):
        ctx.update_profile_fields_tool({"salaryMin": -100}, bag)
    with pytest.raises(ValueError, match="Unsupported"):
        ctx.update_profile_fields_tool({"passwordHash": "nope"}, bag)

    # 6. MAX_PROFILES_PER_USER enforcement
    current_count = db.query(Profile).filter(Profile.user_id == user.id).count()
    for idx in range(MAX_PROFILES_PER_USER - current_count):
        ctx.create_profile_tool({"name": f"Extra Profile {idx}", "activate": False}, bag)
    with pytest.raises(ValueError, match="Profile limit reached"):
        ctx.create_profile_tool({"name": "One Too Many"}, bag)


def test_full_app_control_tools_and_safety_guards(db, user):
    ctx = AgentToolContext(db, user)
    bag: dict = {}

    job = make_job(db, title="Platform Engineer", company="Acme Cloud")
    app = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status="ready-to-submit",
        mode="review",
    )
    db.add(app)
    db.commit()

    # update_application_status refuses flipping to 'applied' without verified receipt
    with pytest.raises(ValueError, match="verified submission receipt"):
        ctx.update_application_status_tool({"application_id": app.id, "status": "applied"}, bag)

    # Valid status transition works and writes audit log
    moved = ctx.update_application_status_tool({"application_id": app.id, "status": "interview"}, bag)
    assert moved["summary"]["status"] == "interview"
    assert moved["cards"][0]["kind"] == "application"
    assert (
        db.query(AuditLog)
        .filter(AuditLog.user_id == user.id, AuditLog.action == "agent.update_application_status")
        .first()
        is not None
    )

    # create_saved_search + duplicate rejection
    ss = ctx.create_saved_search_tool(
        {"name": "Remote Python", "query": "Python Engineer", "location": "Sydney", "remote_only": True},
        bag,
    )
    assert ss["summary"]["name"] == "Remote Python"
    assert db.query(SavedSearch).filter(SavedSearch.user_id == user.id, SavedSearch.name == "Remote Python").count() == 1
    with pytest.raises(ValueError, match="already exists"):
        ctx.create_saved_search_tool({"name": "Remote Python", "query": "Python"}, bag)

    # update_settings allowlist + bounds + secret rejection
    st = ctx.update_settings_tool(
        {"applyMode": "hybrid", "autoCapPerDay": 15, "minMatch": 70, "currency": "AUD", "autoStopped": True},
        bag,
    )
    assert st["summary"]["applyMode"] == "hybrid"
    assert st["summary"]["autoCapPerDay"] == 15
    assert st["summary"]["minMatch"] == 70
    assert st["summary"]["currency"] == "AUD"
    assert st["summary"]["autoStopped"] is True

    with pytest.raises(ValueError, match="Unsupported"):
        ctx.update_settings_tool({"openaiApiKey": "sk-secret"}, bag)
    with pytest.raises(ValueError, match="autoCapPerDay"):
        ctx.update_settings_tool({"autoCapPerDay": 99}, bag)
    with pytest.raises(ValueError, match="minMatch"):
        ctx.update_settings_tool({"minMatch": 120}, bag)

    # create_contact + list_contacts
    c = ctx.create_contact_tool(
        {
            "name": "Taylor Recruiter",
            "role": "Tech Recruiter",
            "company": "Acme Cloud",
            "email": "taylor@acme.example",
            "linkedinUrl": "https://linkedin.com/in/taylor",
            "application_id": app.id,
        },
        bag,
    )
    assert c["summary"]["name"] == "Taylor Recruiter"
    assert db.query(NetworkingContact).filter(NetworkingContact.user_id == user.id).count() == 1

    listed_c = ctx.list_contacts_tool({"application_id": app.id}, bag)
    assert listed_c["summary"]["count"] == 1

    # get_dashboard_summary
    db.add(
        FollowUp(
            id=str(uuid.uuid4()),
            user_id=user.id,
            application_id=app.id,
            subject="Checking in",
            body="Hello",
            status="draft",
        )
    )
    db.commit()

    dash = ctx.get_dashboard_summary_tool({}, bag)
    assert dash["summary"]["totalJobs"] >= 1
    assert dash["summary"]["totalApplications"] == 1
    assert dash["summary"]["applicationsByStatus"] == {"interview": 1}
    assert dash["summary"]["pendingFollowUps"] == 1
    assert "completenessPct" in dash["summary"]["activeProfile"]

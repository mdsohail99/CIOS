"""Tests for Section 3.3 Wave 2: Agent Q&A Memory & Playbook REST API."""
from __future__ import annotations

import uuid
from typing import Any

from _helpers import HEADERS

from src.core.profiles import get_or_create_active_profile
from src.core.security import create_access_token
from src.models.models import AgentPlaybook, AuditLog, Profile, User


def test_qa_memory_and_playbooks_require_auth(client: Any) -> None:
    assert client.get("/api/v1/agent/qa-memory").status_code == 401
    assert (
        client.post(
            "/api/v1/agent/qa-memory",
            json={"questionText": "Work auth?", "answerText": "Citizen"},
        ).status_code
        == 401
    )
    assert client.patch("/api/v1/agent/qa-memory/mem-1", json={"answerText": "Updated"}).status_code == 401
    assert client.delete("/api/v1/agent/qa-memory/mem-1").status_code == 401
    assert client.get("/api/v1/agent/playbooks").status_code == 401
    assert client.delete("/api/v1/agent/playbooks/rule-1").status_code == 401


def test_qa_memory_respects_agent_plugin_toggle(client: Any, db: Any, user: Any) -> None:
    try:
        r_off = client.post("/api/v1/plugins/agent/toggle", json={"enabled": False}, headers=HEADERS)
        assert r_off.status_code == 200
        assert client.get("/api/v1/agent/qa-memory", headers=HEADERS).status_code == 403
        assert client.get("/api/v1/agent/playbooks", headers=HEADERS).status_code == 403
    finally:
        client.post("/api/v1/plugins/agent/toggle", json={"enabled": True}, headers=HEADERS)


def test_qa_memory_crud_profile_scoping_audit_and_unsafe_rejection(
    client: Any, db: Any, user: Any
) -> None:
    active_profile = get_or_create_active_profile(db, user.id)
    secondary_profile = Profile(
        id=str(uuid.uuid4()),
        user_id=user.id,
        name="Secondary Track",
        is_active=False,
    )
    other_user = User(id=str(uuid.uuid4()), email="other-mem@example.com", name="Other User")
    db.add_all([secondary_profile, other_user])
    db.flush()
    foreign_profile = Profile(
        id=str(uuid.uuid4()),
        user_id=other_user.id,
        name="Foreign Profile",
        is_active=True,
    )
    db.add(foreign_profile)
    db.commit()

    # Create without profileId defaults to caller's active profile.
    r_create = client.post(
        "/api/v1/agent/qa-memory",
        json={
            "questionText": "Are you authorized to work in Australia?",
            "answerText": "Yes, Australian citizen",
            "fieldCategory": "work_authorization",
        },
        headers=HEADERS,
    )
    assert r_create.status_code == 200, r_create.text
    created = r_create.json()
    assert created["profileId"] == active_profile.id
    assert created["questionText"] == "Are you authorized to work in Australia?"
    assert created["answerText"] == "Yes, Australian citizen"
    assert created["fieldCategory"] == "work_authorization"
    assert created["source"] == "user"

    # Explicit owned secondary profile succeeds.
    r_create_sec = client.post(
        "/api/v1/agent/qa-memory",
        json={
            "questionText": "Notice period?",
            "answerText": "2 weeks",
            "fieldCategory": "availability",
            "profileId": secondary_profile.id,
        },
        headers=HEADERS,
    )
    assert r_create_sec.status_code == 200, r_create_sec.text
    assert r_create_sec.json()["profileId"] == secondary_profile.id

    # Foreign profileId is rejected with 404.
    assert (
        client.post(
            "/api/v1/agent/qa-memory",
            json={
                "questionText": "Willing to relocate?",
                "answerText": "Yes",
                "profileId": foreign_profile.id,
            },
            headers=HEADERS,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/agent/qa-memory?profileId={foreign_profile.id}",
            headers=HEADERS,
        ).status_code
        == 404
    )

    # List filtered by profileId and category.
    r_list = client.get(
        f"/api/v1/agent/qa-memory?profileId={active_profile.id}&category=work_authorization",
        headers=HEADERS,
    )
    assert r_list.status_code == 200
    assert [row["id"] for row in r_list.json()] == [created["id"]]

    # PATCH updates owned entry.
    r_patch = client.patch(
        f"/api/v1/agent/qa-memory/{created['id']}",
        json={"answerText": "Yes, permanent resident", "fieldCategory": "eligibility"},
        headers=HEADERS,
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["answerText"] == "Yes, permanent resident"
    assert r_patch.json()["fieldCategory"] == "eligibility"

    # Cross-user isolation: User B gets 404 trying to PATCH or DELETE User A's memory.
    other_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other_user.id))}"}
    assert (
        client.patch(
            f"/api/v1/agent/qa-memory/{created['id']}",
            json={"answerText": "Hijacked"},
            headers=other_headers,
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v1/agent/qa-memory/{created['id']}", headers=other_headers).status_code == 404

    # Unsafe secret / OTP / API key / DOB / CAPTCHA bypass attempts return 422.
    unsafe_cases = [
        {"questionText": "Account password?", "answerText": "super-secret-pass123"},
        {"questionText": "Enter OTP verification code", "answerText": "482910"},
        {"questionText": "OpenAI API key", "answerText": "sk-proj-abc1234567890abcdef"},
        {"questionText": "Key", "answerText": "API key sk-12345"},
        {"questionText": "Date of birth", "answerText": "1992-05-14"},
        {"questionText": "How to handle captcha?", "answerText": "bypass captcha automatically"},
    ]
    for payload in unsafe_cases:
        r_bad = client.post("/api/v1/agent/qa-memory", json=payload, headers=HEADERS)
        assert r_bad.status_code == 422, f"Expected 422 for {payload}: {r_bad.status_code} {r_bad.text}"

    # DELETE owned memory works and audits.
    r_del = client.delete(f"/api/v1/agent/qa-memory/{created['id']}", headers=HEADERS)
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "id": created["id"]}
    assert client.delete(f"/api/v1/agent/qa-memory/{created['id']}", headers=HEADERS).status_code == 404

    actions = {
        row.action
        for row in db.query(AuditLog).filter(AuditLog.user_id == user.id, AuditLog.entity_type == "qa_memory")
    }
    assert {"agent.qa_memory_saved", "agent.qa_memory_updated", "agent.qa_memory_deleted"} <= actions


def test_agent_playbooks_list_delete_and_cross_user_isolation(client: Any, db: Any, user: Any) -> None:
    profile = get_or_create_active_profile(db, user.id)
    other_user = User(id=str(uuid.uuid4()), email="other-pb@example.com", name="Other Playbook")
    db.add(other_user)
    db.flush()

    rule_a = AgentPlaybook(
        id=str(uuid.uuid4()),
        user_id=user.id,
        profile_id=profile.id,
        ats_family="greenhouse",
        domain_pattern="boards.greenhouse.io",
        rule_key="resume_upload_selector",
        rule_payload={"selector": "input[type=file][name=resume]"},
        wins=3,
        failures=0,
        last_outcome="filled",
    )
    rule_b = AgentPlaybook(
        id=str(uuid.uuid4()),
        user_id=other_user.id,
        ats_family="lever",
        domain_pattern="jobs.lever.co",
        rule_key="phone_selector",
        rule_payload={"selector": "input[name=phone]"},
        wins=1,
        failures=0,
    )
    db.add_all([rule_a, rule_b])
    db.commit()

    r_list = client.get("/api/v1/agent/playbooks?atsFamily=greenhouse", headers=HEADERS)
    assert r_list.status_code == 200, r_list.text
    rows = r_list.json()
    assert len(rows) == 1
    assert rows[0]["id"] == rule_a.id
    assert rows[0]["atsFamily"] == "greenhouse"
    assert rows[0]["wins"] == 3

    # User B cannot delete User A's rule; User A cannot delete User B's rule.
    other_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other_user.id))}"}
    assert client.delete(f"/api/v1/agent/playbooks/{rule_a.id}", headers=other_headers).status_code == 404
    assert client.delete(f"/api/v1/agent/playbooks/{rule_b.id}", headers=HEADERS).status_code == 404

    r_del = client.delete(f"/api/v1/agent/playbooks/{rule_a.id}", headers=HEADERS)
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "id": rule_a.id}
    assert client.get("/api/v1/agent/playbooks", headers=HEADERS).json() == []

    actions = {
        row.action
        for row in db.query(AuditLog).filter(AuditLog.user_id == user.id, AuditLog.entity_type == "agent_playbook")
    }
    assert "agent.playbook_deleted" in actions

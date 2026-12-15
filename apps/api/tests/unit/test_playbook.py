"""Unit tests for SQLAlchemy-backed AgentPlaybook service."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from src.models.models import AgentPlaybook, User
from src.plugins.agent.services import playbook


@pytest.fixture(autouse=True)
def _clean_playbook_table(db):
    db.execute(delete(AgentPlaybook))
    db.commit()
    yield
    db.execute(delete(AgentPlaybook))
    db.commit()


def _make_user(db, email: str) -> User:
    u = User(id=str(uuid.uuid4()), email=email, name=email.split("@")[0])
    db.add(u)
    db.commit()
    return u


def test_playbook_upsert_outcome_and_delete(db, user):
    row = playbook.upsert_rule(
        db,
        user.id,
        ats_family="greenhouse",
        domain_pattern="boards.greenhouse.io",
        rule_key="resume_upload_selector",
        rule_payload={"selector": "input[type='file']"},
        profile_id="prof-a",
        outcome="applied_ok",
    )
    assert row.id
    assert row.wins == 0
    assert row.failures == 0
    assert row.last_outcome == "applied_ok"

    updated = playbook.record_outcome(
        db,
        user.id,
        ats_family="greenhouse",
        domain_pattern="boards.greenhouse.io",
        rule_key="resume_upload_selector",
        won=True,
        profile_id="prof-a",
        outcome_detail="ready_to_submit",
    )
    assert updated is not None
    assert updated.id == row.id
    assert updated.wins == 1
    assert updated.failures == 0
    assert updated.last_outcome == "ready_to_submit"

    failed = playbook.record_outcome(
        db,
        user.id,
        ats_family="greenhouse",
        domain_pattern="boards.greenhouse.io",
        rule_key="resume_upload_selector",
        won=False,
        profile_id="prof-a",
        outcome_detail="field_missing",
    )
    assert failed is not None
    assert failed.wins == 1
    assert failed.failures == 1
    assert failed.last_outcome == "field_missing"

    listed = playbook.list_playbooks(
        db, user.id, profile_id="prof-a", ats_family="greenhouse"
    )
    assert [r.id for r in listed] == [row.id]

    assert playbook.delete_rule(db, user.id, row.id) is True
    assert playbook.delete_rule(db, user.id, row.id) is False


@pytest.mark.parametrize(
    ("rule_key", "payload"),
    [
        ("auto_click_submit", {"enabled": True}),
        ("auto_submit", {"selector": "button[type='submit']"}),
        ("force_submit", {"on_step": 3}),
        ("skip_approval", {"mode": "silent"}),
        ("bypass_captcha", {"provider": "turnstile"}),
        ("submit_strategy", {"action": "skip_human_approval and auto submit form"}),
        ("captcha_solver", {"service": "2captcha", "api_key": "sk-test-123456"}),
        ("secret_rule", {"note": "API key sk-12345"}),
        ("login_helper", {"password": "my-secret-password"}),
    ],
)
def test_playbook_refuses_unsafe_rules_before_db_write(db, user, rule_key, payload):
    with pytest.raises(ValueError):
        playbook.upsert_rule(
            db,
            user.id,
            ats_family="greenhouse",
            rule_key=rule_key,
            rule_payload=payload,
        )
    with pytest.raises(ValueError):
        playbook.record_outcome(
            db,
            user.id,
            ats_family="greenhouse",
            rule_key=rule_key,
            won=True,
            rule_payload=payload,
        )
    assert db.query(AgentPlaybook).count() == 0


def test_playbook_user_and_profile_isolation(db, user):
    other = _make_user(db, "other-pb@example.com")
    r1 = playbook.upsert_rule(
        db,
        user.id,
        ats_family="lever",
        domain_pattern="jobs.lever.co",
        rule_key="step_strategy",
        rule_payload={"next": "Continue"},
        profile_id="prof-1",
    )
    playbook.upsert_rule(
        db,
        user.id,
        ats_family="lever",
        domain_pattern="jobs.lever.co",
        rule_key="step_strategy",
        rule_payload={"next": "Next Page"},
        profile_id="prof-2",
    )

    assert playbook.list_playbooks(db, other.id) == []
    assert playbook.delete_rule(db, other.id, r1.id) is False
    p1 = playbook.list_playbooks(db, user.id, profile_id="prof-1")
    p2 = playbook.list_playbooks(db, user.id, profile_id="prof-2")
    assert len(p1) == 1 and p1[0].rule_payload == {"next": "Continue"}
    assert len(p2) == 1 and p2[0].rule_payload == {"next": "Next Page"}


@pytest.mark.parametrize(
    ("rule_key", "payload"),
    [
        ("contact_hint", {"note": "send to ada.lovelace@example.com"}),
        ("id_hint", {"default": "123-45-6789"}),
        ("phone_intl", {"note": "call +1 415 555 0199"}),
        ("phone_us_paren", {"note": "reach (415) 555-0199"}),
        ("phone_us_dash", {"note": "reach 415-555-0199"}),
    ],
)
def test_playbook_refuses_pii_values(db, user, rule_key, payload):
    with pytest.raises(ValueError, match="PII"):
        playbook.upsert_rule(
            db,
            user.id,
            ats_family="greenhouse",
            rule_key=rule_key,
            rule_payload=payload,
        )
    with pytest.raises(ValueError, match="PII"):
        playbook.record_outcome(
            db,
            user.id,
            ats_family="greenhouse",
            rule_key=rule_key,
            won=False,
            rule_payload=payload,
        )
    assert db.query(AgentPlaybook).count() == 0


def test_playbook_auto_disables_after_three_consecutive_failures_and_reenables_on_win(db, user):
    for i in range(2):
        row = playbook.record_outcome(
            db,
            user.id,
            ats_family="workday",
            rule_key="form_fill_step",
            won=False,
            profile_id="prof-a",
            outcome_detail=f"fail_{i + 1}",
        )
        assert row is not None
        assert playbook.is_rule_enabled(row) is True
    assert len(playbook.list_playbooks(db, user.id, profile_id="prof-a", enabled_only=True)) == 1

    disabled_row = playbook.record_outcome(
        db,
        user.id,
        ats_family="workday",
        rule_key="form_fill_step",
        won=False,
        profile_id="prof-a",
        outcome_detail="fail_3",
    )
    assert disabled_row is not None
    assert disabled_row.failures == 3
    assert playbook.is_rule_enabled(disabled_row) is False
    assert playbook.list_playbooks(db, user.id, profile_id="prof-a", enabled_only=True) == []
    # Unfiltered view still returns disabled rule for inspection/editing.
    assert len(playbook.list_playbooks(db, user.id, profile_id="prof-a", enabled_only=False)) == 1

    recovered = playbook.record_outcome(
        db,
        user.id,
        ats_family="workday",
        rule_key="form_fill_step",
        won=True,
        profile_id="prof-a",
        outcome_detail="ready-to-submit",
    )
    assert recovered is not None
    assert recovered.wins == 1
    assert recovered.failures == 3
    assert playbook.is_rule_enabled(recovered) is True
    assert len(playbook.list_playbooks(db, user.id, profile_id="prof-a", enabled_only=True)) == 1

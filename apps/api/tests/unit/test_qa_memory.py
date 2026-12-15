"""Unit tests for SQLAlchemy-backed Q&A Memory service and chat teaching."""
from __future__ import annotations

import uuid

import pytest
from _helpers import HEADERS
from sqlalchemy import delete

from src.models.models import AgentLog, AgentRun, QaMemory, User
from src.plugins.agent.services import qa_memory


@pytest.fixture(autouse=True)
def _clean_qa_tables(db):
    db.execute(delete(QaMemory))
    db.commit()
    yield
    db.execute(delete(QaMemory))
    db.commit()


def _make_user(db, email: str) -> User:
    u = User(id=str(uuid.uuid4()), email=email, name=email.split("@")[0])
    db.add(u)
    db.commit()
    return u


def test_qa_memory_crud_and_bump_use(db, user):
    saved = qa_memory.save_memory(
        db,
        user.id,
        "What is your notice period?",
        "4 weeks",
        profile_id="prof-eng",
        category="availability",
        source="user",
    )
    assert saved.id
    assert saved.use_count == 0
    assert saved.profile_id == "prof-eng"

    rows = qa_memory.list_memories(db, user.id, profile_id="prof-eng")
    assert [r.id for r in rows] == [saved.id]

    matched = qa_memory.lookup_memory(
        db,
        user.id,
        "Notice period length",
        profile_id="prof-eng",
        bump_use=True,
    )
    assert matched is not None
    mem, score = matched
    assert mem.id == saved.id
    assert score >= 0.72
    db.refresh(saved)
    assert saved.use_count == 1

    updated = qa_memory.update_memory(db, user.id, saved.id, answer="2 weeks")
    assert updated is not None
    assert updated.answer_text == "2 weeks"

    assert qa_memory.delete_memory(db, user.id, saved.id) is True
    assert qa_memory.delete_memory(db, user.id, saved.id) is False
    assert qa_memory.list_memories(db, user.id, profile_id="prof-eng") == []


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("What is your Greenhouse password?", "hunter2-secret"),
        ("What is your API key?", "sk-or-v1-supersecret123456"),
        ("Key", "API key sk-12345"),
        ("Note", "access token tok-1234"),
        ("Workday token", "ghp_secretpat1234567890"),
        ("OpenAI key", "sk-live-abcdef123456"),
        ("Gemini key", "AIzaSyD-secretkeyexample"),
        ("Slack token", "xoxb-12345-67890-secret"),
        ("Auth header", "Bearer top-secret-jwt"),
        ("What is your OTP verification code?", "482910"),
        ("2FA security pin", "9911"),
        ("Social Security Number (SSN)", "123-45-6789"),
        ("Australian TFN", "123 456 789"),
        ("Date of birth", "1990-05-14"),
        ("DOB", "05/14/1990"),
        ("Bank account number", "1234567890"),
        ("Routing number", "021000021"),
        ("IBAN", "DE89370400440532013000"),
        ("BSB code", "062-000"),
        ("Sort code", "20-00-00"),
        ("Credit card number", "4111 1111 1111 1111"),
        ("Debit card CVV", "123"),
        ("How to pass Cloudflare Turnstile", "use 2captcha to bypass captcha"),
    ],
)
def test_qa_memory_hard_safety_refusal_never_writes_db(db, user, question, answer):
    with pytest.raises(ValueError):
        qa_memory.save_memory(db, user.id, question, answer)
    assert db.query(QaMemory).count() == 0

    safe = qa_memory.save_memory(db, user.id, "Preferred city", "Sydney")
    with pytest.raises(ValueError):
        qa_memory.update_memory(db, user.id, safe.id, question=question, answer=answer)
    db.refresh(safe)
    assert safe.question_text == "Preferred city"
    assert safe.answer_text == "Sydney"


def test_qa_memory_strict_user_and_profile_isolation(db, user):
    other = _make_user(db, "other-qa@example.com")
    p1 = qa_memory.save_memory(
        db,
        user.id,
        "Desired salary",
        "180000 AUD",
        profile_id="profile-1",
        category="compensation",
    )
    qa_memory.save_memory(
        db,
        user.id,
        "Desired salary",
        "240000 AUD",
        profile_id="profile-2",
        category="compensation",
    )

    assert qa_memory.list_memories(db, other.id) == []
    assert qa_memory.lookup_memory(db, other.id, "Desired salary", profile_id="profile-1") is None
    assert qa_memory.update_memory(db, other.id, p1.id, answer="999") is None
    assert qa_memory.delete_memory(db, other.id, p1.id) is False

    res_p1 = qa_memory.lookup_memory(db, user.id, "Desired salary", profile_id="profile-1")
    res_p2 = qa_memory.lookup_memory(db, user.id, "Desired salary", profile_id="profile-2")
    assert res_p1 is not None and res_p1[0].answer_text == "180000 AUD"
    assert res_p2 is not None and res_p2[0].answer_text == "240000 AUD"

    # A profile-1 memory never leaks into an unknown profile-3 lookup.
    assert qa_memory.lookup_memory(db, user.id, "Desired salary", profile_id="profile-3") is None


def test_qa_memory_antonym_conflict_and_sensitive_category_guards(db, user):
    qa_memory.save_memory(
        db,
        user.id,
        "Are you legally authorized to work in Australia?",
        "Yes",
        category="work_authorization",
    )
    # Must not cross-match sponsorship question against authorization memory.
    assert (
        qa_memory.lookup_memory(
            db,
            user.id,
            "Do you require visa sponsorship now or in the future?",
            min_score=0.45,
        )
        is None
    )

    qa_memory.save_memory(
        db,
        user.id,
        "Desired annual salary",
        "185000",
        category="compensation",
    )
    assert (
        qa_memory.lookup_memory(
            db,
            user.id,
            "Current hourly rate",
            min_score=0.45,
        )
        is None
    )

    # Sensitive category with weak non-overlapping wording must not blind-match.
    qa_memory.save_memory(
        db,
        user.id,
        "Preferred pronouns",
        "they/them",
        category="eeo_gender",
    )
    assert qa_memory.lookup_memory(db, user.id, "Tell us about yourself", min_score=0.35) is None


def test_agent_chat_remembers_safe_qa_and_refuses_secrets(client, db, user):
    from src.core.plugins import get_registry
    from src.core.subscribers import register_all_subscribers

    register_all_subscribers(get_registry())

    ok_resp = client.post(
        "/api/v1/agent/chat",
        headers=HEADERS,
        json={"message": "Remember my notice period is 4 weeks"},
    )
    assert ok_resp.status_code == 200
    body = ok_resp.json()
    assert "notice period" in body["reply"].lower()
    rows = db.query(QaMemory).filter(QaMemory.user_id == user.id).all()
    assert len(rows) == 1
    assert rows[0].answer_text == "4 weeks"
    assert rows[0].source == "chat"

    recall_resp = client.post(
        "/api/v1/agent/chat",
        headers=HEADERS,
        json={"message": "What do you remember about notice period?"},
    )
    assert recall_resp.status_code == 200
    assert "4 weeks" in recall_resp.json()["reply"]

    secret_val = "sk-or-v1-neverstore998877"
    bad_resp = client.post(
        "/api/v1/agent/chat",
        headers=HEADERS,
        json={"message": f"Remember my API key is {secret_val}"},
    )
    assert bad_resp.status_code == 200
    bad_body = bad_resp.json()
    assert "refused" in bad_body["reply"].lower()
    assert secret_val not in bad_body["reply"]
    assert db.query(QaMemory).filter(QaMemory.user_id == user.id).count() == 1

    # Secrets must never leak into persisted AgentRun or AgentLog rows.
    for run in db.query(AgentRun).all():
        assert secret_val not in str(run.kind or "")
        assert secret_val not in str(run.status or "")
    for entry in db.query(AgentLog).all():
        assert secret_val not in str(entry.input_summary or "")
        assert secret_val not in str(entry.output_summary or "")

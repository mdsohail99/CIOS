"""Unit tests for batched screening AgentInputRequest service, API, and channel Q&A bridge."""
from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from _helpers import HEADERS, make_job, make_master_resume
from sqlalchemy import delete

from src.core import channel_bridge
from src.core.event_bus import reset as reset_event_bus
from src.core.plugins import get_registry
from src.core.state_store import InMemoryStateStore
from src.core.subscribers import register_all_subscribers
from src.core.vault import channel_secret_name, set_secret
from src.models.models import AgentInputRequest, Application, AuditLog, QaMemory
from src.plugins.agent import browser_store
from src.plugins.agent.services import input_requests as input_req_svc
from src.plugins.channels.services.dispatcher import ChannelDispatcher
from src.plugins.channels.services.telegram import TelegramTransport
from src.plugins.channels.services.whatsapp_gateway import PlaywrightWhatsAppAdapter


@pytest.fixture(autouse=True)
def _clean_input_request_tables(db):
    db.execute(delete(AgentInputRequest))
    db.execute(delete(QaMemory))
    db.commit()
    yield
    db.execute(delete(AgentInputRequest))
    db.execute(delete(QaMemory))
    db.commit()
    channel_bridge.reset()
    reset_event_bus()


@dataclass
class _ResumeFakeSession:
    user_id: str
    run_id: str
    job_id: str | None = None
    job_title: str = "Senior Backend Engineer"
    application_id: str | None = None
    current_url: str = "https://boards.greenhouse.io/acme/jobs/555"
    status: str = "waiting-for-user"
    live: bool = True
    paused: bool = False
    control: str = "agent"
    _had_takeover: bool = False
    _frozen_fields: set[str] = field(default_factory=set)
    snapshot_payload: dict[str, Any] = field(default_factory=dict)
    fill_calls: list[list[dict[str, Any]]] = field(default_factory=list)
    logs: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self):
        self._page = _ResumeFakePage(self)

    def _require_agent_driving(self):
        return None

    def _run_on_browser_thread(self, fn):
        return fn(self._page)

    def _log(self, action: str, url: str, *, detail: str = ""):
        self.logs.append({"action": action, "url": url, "detail": detail})

    def mark_waiting_for_user(self, reason: str):
        self.status = "waiting-for-user"
        self._log("waiting-for-user", self.current_url, detail=reason)

    def mark_ready_to_submit(self):
        self.status = "ready-to-submit"
        self._log("ready-to-submit", self.current_url, detail="Stopped before Submit")

    def to_dict(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "userId": self.user_id,
            "jobId": self.job_id,
            "jobTitle": self.job_title,
            "applicationId": self.application_id,
            "status": self.status,
            "control": self.control,
            "paused": self.paused,
            "currentUrl": self.current_url,
            "live": self.live,
            "liveError": None,
            "dryRun": False,
            "steps": [],
            "latestScreenshotId": None,
            "latestScreenshot": None,
            "screenshotCount": 0,
        }


class _ResumeFakePage:
    def __init__(self, session: _ResumeFakeSession):
        self._session = session
        self.url = session.current_url

    def evaluate(self, script: str, arg: Any = None):
        if "ancestorsVisible" in script:
            return self._session.snapshot_payload
        if isinstance(arg, list):
            self._session.fill_calls.append(arg)
            for item in arg:
                for f in self._session.snapshot_payload.get("fields") or []:
                    if (item.get("id") and f.get("id") == item.get("id")) or (
                        item.get("name") and f.get("name") == item.get("name")
                    ):
                        f["value"] = item.get("value", "")
            return [{"key": item.get("key"), "ok": True} for item in arg]
        return None


def test_create_list_answer_and_persist_qa_memory(client, db, user):
    job = make_job(db, title="Staff Engineer", company="Acme")
    app = Application(user_id=user.id, job_id=job.id, status="waiting-for-user", mode="review")
    db.add(app)
    db.commit()

    req = input_req_svc.create_input_request(
        db,
        user.id,
        [
            {
                "field_key": "visa_sponsorship",
                "label": "Do you require visa sponsorship?",
                "type": "select",
                "options": ["Yes", "No"],
                "required": True,
            },
            {
                "field_key": "why_company",
                "label": "Why do you want to work at this company?",
                "type": "textarea",
                "required": True,
            },
            # Password fields are silently stripped and never queued.
            {"field_key": "secret_pw", "label": "Account password", "type": "password", "required": True},
        ],
        run_id="run-71-alpha",
        application_id=app.id,
        job_id=job.id,
        job_title=job.title,
        ats_family="greenhouse",
    )
    assert len(req.questions) == 2

    # Deduplication on identical run_id + labels returns existing pending request.
    dup = input_req_svc.create_input_request(
        db,
        user.id,
        [
            {"field_key": "visa_sponsorship", "label": "Do you require visa sponsorship?", "required": True},
            {"field_key": "why_company", "label": "Why do you want to work at this company?", "required": True},
        ],
        run_id="run-71-alpha",
    )
    assert dup.id == req.id

    # GET lists pending requests and respects ?runId= filter.
    resp_all = client.get("/api/v1/agent/input-requests", headers=HEADERS)
    assert resp_all.status_code == 200
    items = resp_all.json()
    assert len(items) == 1
    assert items[0]["id"] == req.id
    assert items[0]["atsFamily"] == "greenhouse"
    assert [q["fieldKey"] for q in items[0]["questions"]] == ["visa_sponsorship", "why_company"]

    resp_other = client.get("/api/v1/agent/input-requests?runId=nonexistent", headers=HEADERS)
    assert resp_other.status_code == 200
    assert resp_other.json() == []

    # POST answer persists reusable answer to qa_memories and skips company-specific one.
    ans_resp = client.post(
        f"/api/v1/agent/input-requests/{req.id}/answer",
        headers=HEADERS,
        json={
            "answers": {
                "visa_sponsorship": "No",
                "why_company": "Love your distributed systems work",
            },
            "saveToMemory": True,
        },
    )
    assert ans_resp.status_code == 200, ans_resp.text
    body = ans_resp.json()
    assert body["status"] == "answered"
    assert body["answeredAt"] is not None
    assert body["savedToMemory"] == 1
    assert body["skippedMemoryKeys"] == ["why_company"]

    memories = db.query(QaMemory).filter(QaMemory.user_id == user.id).all()
    assert len(memories) == 1
    assert memories[0].question_text == "Do you require visa sponsorship?"
    assert memories[0].answer_text == "No"

    # Answering again returns 409 Conflict.
    again = client.post(
        f"/api/v1/agent/input-requests/{req.id}/answer",
        headers=HEADERS,
        json={"answers": {"visa_sponsorship": "Yes"}},
    )
    assert again.status_code == 409


def test_answer_one_off_without_saving_to_memory_and_cancel(client, db, user):
    req1 = input_req_svc.create_input_request(
        db,
        user.id,
        [{"field_key": "notice", "label": "What is your notice period?", "required": True}],
        run_id="run-oneoff",
    )
    resp = client.post(
        f"/api/v1/agent/input-requests/{req1.id}/answer",
        headers=HEADERS,
        json={"answers": {"notice": "3 weeks"}, "saveToMemory": False},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "answered"
    assert resp.json()["savedToMemory"] == 0
    assert db.query(QaMemory).filter(QaMemory.user_id == user.id).count() == 0

    req2 = input_req_svc.create_input_request(
        db,
        user.id,
        [{"field_key": "reloc", "label": "Are you willing to relocate?", "required": True}],
        run_id="run-cancel",
    )
    cancel = client.post(f"/api/v1/agent/input-requests/{req2.id}/cancel", headers=HEADERS)
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "cancelled"
    assert client.get("/api/v1/agent/input-requests", headers=HEADERS).json() == []


@pytest.mark.parametrize(
    ("label", "value"),
    [
        ("Greenhouse password", "hunter2-secret"),
        ("OpenAI API key", "sk-or-v1-supersecret999"),
        ("Email verification code (OTP)", "482910"),
        ("Social Security Number", "123-45-6789"),
        ("Date of birth", "1992-07-04"),
        ("Bank account number", "987654321"),
        ("IBAN", "GB29NWBK60161331926819"),
        ("Routing number", "121000358"),
        ("Credit card CVV", "456"),
    ],
)
def test_sensitive_answers_refused_cleanly_never_persisted(client, db, user, label, value):
    req = input_req_svc.create_input_request(
        db,
        user.id,
        [
            {"field_key": "safe_q", "label": "Preferred start date", "required": True},
            {"field_key": "bad_q", "label": label, "required": True},
        ],
        run_id=f"run-sec-{uuid.uuid4().hex[:6]}",
    )
    for save_flag in (True, False):
        resp = client.post(
            f"/api/v1/agent/input-requests/{req.id}/answer",
            headers=HEADERS,
            json={"answers": {"safe_q": "Immediately", "bad_q": value}, "saveToMemory": save_flag},
        )
        assert resp.status_code == 422, resp.text
        db.refresh(req)
        assert req.status == "pending"
        assert req.answers is None
        assert db.query(QaMemory).filter(QaMemory.user_id == user.id).count() == 0
        for row in db.query(AuditLog).all():
            assert value not in str(row.details or "")


def test_cross_user_idor_rejected_with_404(client, db, user):
    req = input_req_svc.create_input_request(
        db,
        user.id,
        [{"field_key": "notice", "label": "What is your notice period?", "required": True}],
        run_id="run-idor-owner",
    )
    reg = client.post(
        "/auth/register",
        json={"email": "other-input-req@example.com", "password": "Password12345", "name": "Other"},
    )
    assert reg.status_code == 201
    tok_other = reg.json()["accessToken"]
    client.cookies.clear()
    other_headers = {"Authorization": f"Bearer {tok_other}"}

    assert client.get("/api/v1/agent/input-requests", headers=other_headers).json() == []
    ans = client.post(
        f"/api/v1/agent/input-requests/{req.id}/answer",
        headers=other_headers,
        json={"answers": {"notice": "2 weeks"}},
    )
    assert ans.status_code == 404
    cancel = client.post(f"/api/v1/agent/input-requests/{req.id}/cancel", headers=other_headers)
    assert cancel.status_code == 404

    db.refresh(req)
    assert req.status == "pending"


def test_answer_endpoint_resumes_paused_browser_and_respects_frozen_fields(client, db, user):
    r = make_master_resume(db, user)
    r.content = {**dict(r.content or {}), "fullName": "Ada Lovelace", "email": "ada@example.com"}
    db.commit()

    run_id = "run-resume-qa-1"
    session = _ResumeFakeSession(
        user_id=user.id,
        run_id=run_id,
        _had_takeover=True,
        _frozen_fields={"first_name"},
        snapshot_payload={
            "url": "https://boards.greenhouse.io/acme/jobs/555",
            "title": "Acme — Senior Backend Engineer",
            "body_text": "Powered by Greenhouse application form.",
            "fields": [
                {
                    "id": "first_name",
                    "name": "first_name",
                    "type": "text",
                    "label": "First Name",
                    "value": "UserManualName",
                    "required": True,
                    "visible": True,
                },
                {
                    "id": "clearance_level",
                    "name": "clearance_level",
                    "type": "text",
                    "label": "Security clearance level",
                    "value": "",
                    "required": True,
                    "visible": True,
                },
            ],
            "buttons": [{"text": "Submit Application", "type": "submit", "visible": True}],
        },
    )
    browser_store.register(session)

    req = input_req_svc.create_input_request(
        db,
        user.id,
        [
            {
                "field_key": "clearance_level",
                "label": "Security clearance level",
                "required": True,
            }
        ],
        run_id=run_id,
        ats_family="greenhouse",
    )

    resp = client.post(
        f"/api/v1/agent/input-requests/{req.id}/answer",
        headers=HEADERS,
        json={"answers": {"clearance_level": "NV1"}, "saveToMemory": True},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["resumedBrowser"] is True
    assert data["browserStatus"] == "ready-to-submit"
    assert session.status == "ready-to-submit"

    filled_map = {item["id"]: item["value"] for batch in session.fill_calls for item in batch}
    assert filled_map["clearance_level"] == "NV1"
    # Frozen manual edit was NEVER overwritten on resume.
    assert "first_name" not in filled_map
    assert session.snapshot_payload["fields"][0]["value"] == "UserManualName"


def test_telegram_and_whatsapp_screening_questions_status_and_answer_bridge(
    db, user, tmp_path, monkeypatch
):
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path / "vault"))
    register_all_subscribers(get_registry())

    uid = str(user.id)
    set_secret(channel_secret_name(uid, "telegram"), "111222:VALIDTOKEN12345")
    get_registry().set_plugin_config(
        db,
        uid,
        "channels",
        {
            "allowed_telegram_user_id": "424242",
            "telegram_chat_id": "424242",
            "allowed_whatsapp_jid": "15551112222@s.whatsapp.net",
        },
        updated_by=f"user:{uid}",
    )
    db.commit()

    req = input_req_svc.create_input_request(
        db,
        uid,
        [
            {
                "field_key": "q_notice",
                "label": "What is your notice period?",
                "required": True,
            },
            {
                "field_key": "q_relocate",
                "label": "Are you willing to relocate?",
                "options": ["Yes", "No"],
                "required": True,
            },
        ],
        run_id="run-chan-qa",
        job_title="Staff Platform Engineer",
        ats_family="lever",
    )

    sent_tg: list[dict] = []

    def _tg_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_tg.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    tg = TelegramTransport(
        token="111222:VALIDTOKEN12345",
        allowed_user_id="424242",
        chat_id="424242",
        user_id=uid,
        http_transport=httpx.MockTransport(_tg_handler),
    )
    wa_sent: list[tuple[str, str]] = []

    class _FakeWaTransport:
        async def send_text(self, target: str, text: str) -> dict:
            wa_sent.append((target, text))
            return {"ok": True}

    wa = PlaywrightWhatsAppAdapter(
        allowed_whatsapp_jid="15551112222@s.whatsapp.net",
        user_id=uid,
        store=InMemoryStateStore(),
        transport=_FakeWaTransport(),
    )
    disp = ChannelDispatcher(store=InMemoryStateStore(), telegram_transport=tg, whatsapp_gateway=wa)

    # 1. /status notes pending screening questions.
    st_res = asyncio.run(
        disp.process_telegram_update(
            db,
            user,
            {"update_id": 20, "message": {"from": {"id": 424242}, "chat": {"id": 424242}, "text": "/status"}},
        )
    )
    assert st_res["ok"] is True
    assert "2 waiting" in st_res["reply"]
    assert "/questions" in st_res["reply"]

    # 2. /questions lists numbered screening questions on Telegram.
    q_res = asyncio.run(
        disp.process_telegram_update(
            db,
            user,
            {"update_id": 21, "message": {"from": {"id": 424242}, "chat": {"id": 424242}, "text": "/questions"}},
        )
    )
    assert q_res["ok"] is True and q_res["action"] == "screening_questions"
    assert "1. [Required] [Staff Platform Engineer] What is your notice period?" in q_res["reply"]
    assert "2. [Required] [Staff Platform Engineer] Are you willing to relocate?" in q_res["reply"]

    # 3. /answer 1 answers first question incrementally and saves to qa_memories.
    a1 = asyncio.run(
        disp.process_telegram_update(
            db,
            user,
            {
                "update_id": 22,
                "message": {"from": {"id": 424242}, "chat": {"id": 424242}, "text": "/answer 1 4 weeks"},
            },
        )
    )
    assert a1["ok"] is True and a1["action"] == "screening_answer"
    assert "saved to Q&A memory" in a1["reply"]
    assert "1 required question(s) remaining" in a1["reply"]
    db.refresh(req)
    assert req.status == "pending"

    # 4. WhatsApp /answer 1 answers the remaining question and completes the request.
    a2 = asyncio.run(
        disp.process_whatsapp_message(
            db,
            user,
            {"from": "15551112222@s.whatsapp.net", "text": "/answer 1 Yes"},
        )
    )
    assert a2["ok"] is True and a2["action"] == "screening_answer"
    assert wa_sent and "Recorded answer" in wa_sent[-1][1]
    db.refresh(req)
    assert req.status == "answered"
    assert req.answers == {"q_notice": "4 weeks", "q_relocate": "Yes"}
    assert db.query(QaMemory).filter(QaMemory.user_id == uid).count() == 2

    # 5. /questions reports none left.
    q_empty = asyncio.run(
        disp.process_whatsapp_message(
            db,
            user,
            {"from": "15551112222@s.whatsapp.net", "text": "/questions"},
        )
    )
    assert "No pending screening questions" in q_empty["reply"]


def test_normalize_questions_filters_sensitive_financial_and_secret_labels():
    cleaned = input_req_svc.normalize_questions(
        [
            {"field_key": "notice", "label": "Notice period?", "type": "text", "required": True},
            {"field_key": "bank_acct", "label": "Bank account number", "type": "text", "required": True},
            {"field_key": "routing", "label": "Routing number", "type": "text", "required": True},
            {"field_key": "iban_f", "label": "IBAN", "type": "text", "required": True},
            {"field_key": "bsb_f", "label": "BSB", "type": "text", "required": True},
            {"field_key": "sort_f", "label": "Sort code", "type": "text", "required": True},
            {"field_key": "card_f", "label": "Credit card number", "type": "text", "required": True},
            {"field_key": "cvv_f", "label": "CVV", "type": "text", "required": True},
            {"field_key": "api_k", "label": "OpenAI API key", "type": "text", "required": True},
        ]
    )
    assert [q["field_key"] for q in cleaned] == ["notice"]


def test_partial_answer_input_request_keeps_pending_until_all_required_answered(client, db, user):
    req = input_req_svc.create_input_request(
        db,
        user.id,
        [
            {"field_key": "q_one", "label": "What is your notice period?", "required": True},
            {"field_key": "q_two", "label": "Are you willing to relocate?", "required": True},
            {"field_key": "q_opt", "label": "Optional portfolio note", "required": False},
        ],
        run_id="run-partial-ans",
    )

    first = client.post(
        f"/api/v1/agent/input-requests/{req.id}/answer",
        headers=HEADERS,
        json={"answers": {"q_one": "2 weeks"}, "saveToMemory": False},
    )
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "pending"
    assert first.json()["answeredAt"] is None
    assert first.json()["answers"] == {"q_one": "2 weeks"}

    second = client.post(
        f"/api/v1/agent/input-requests/{req.id}/answer",
        headers=HEADERS,
        json={"answers": {"q_two": "Yes"}, "saveToMemory": False},
    )
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "answered"
    assert second.json()["answeredAt"] is not None
    assert second.json()["answers"] == {"q_one": "2 weeks", "q_two": "Yes"}


def test_browser_agent_persists_frozen_fields_and_publishes_input_request_event(db, user):
    from src.core.event_bus import subscribe
    from src.plugins.agent.services.browser_agent import BrowserMission, BrowserSubAgent

    r = make_master_resume(db, user)
    r.content = {**dict(r.content or {}), "fullName": "Ada Lovelace", "email": "ada@example.com"}
    job = make_job(db, title="Platform Lead", company="Nordic")
    app = Application(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=job.id,
        status="waiting-for-user",
        mode="review",
        frozen_fields_json=json.dumps(["first_name"]),
    )
    db.add(app)
    db.commit()

    events: list[tuple[str, dict[str, Any]]] = []
    subscribe("agent.input_request_created", lambda ev, pl: events.append((ev, pl)))

    session = _ResumeFakeSession(
        user_id=user.id,
        run_id="run-frozen-persist",
        job_id=job.id,
        job_title=job.title,
        application_id=app.id,
        _had_takeover=True,
        snapshot_payload={
            "url": "https://boards.greenhouse.io/nordic/jobs/1",
            "title": "Nordic — Platform Lead",
            "body_text": "Powered by Greenhouse application form.",
            "fields": [
                {
                    "id": "first_name",
                    "name": "first_name",
                    "type": "text",
                    "label": "First Name",
                    "value": "ManualAda",
                    "required": True,
                    "visible": True,
                },
                {
                    "id": "notice_period",
                    "name": "notice_period",
                    "type": "text",
                    "label": "What is your notice period?",
                    "value": "",
                    "required": True,
                    "visible": True,
                },
            ],
            "buttons": [],
        },
    )
    mission = BrowserMission(
        job_url=job.url,
        job_id=job.id,
        application_id=app.id,
        mode="review",
        company=job.company,
        role=job.title,
    )
    result = BrowserSubAgent().run_mission(db, user, session, mission)
    assert result.status == "waiting-for-user"
    assert result.fields_preserved == 1
    assert result.input_request_id is not None

    db.refresh(app)
    saved_frozen = json.loads(app.frozen_fields_json or "[]")
    assert "first_name" in saved_frozen

    assert len(events) == 1
    ev_name, payload = events[0]
    assert ev_name == "agent.input_request_created"
    assert payload["request_id"] == result.input_request_id
    assert payload["user_id"] == str(user.id)
    assert payload["application_id"] == app.id
    assert "Nordic" in payload["app_label"]


def test_channel_dispatcher_flushes_unnotified_input_requests_and_marks_notified(
    db, user, tmp_path, monkeypatch
):
    monkeypatch.setenv("CIOS_VAULT_DIR", str(tmp_path / "vault"))
    uid = str(user.id)
    set_secret(channel_secret_name(uid, "telegram"), "111222:VALIDTOKEN12345")
    get_registry().set_plugin_config(
        db,
        uid,
        "channels",
        {"allowed_telegram_user_id": "424242", "telegram_chat_id": "424242"},
        updated_by=f"user:{uid}",
    )
    db.commit()

    job = make_job(db, title="Systems Engineer", company="Acme")
    req = input_req_svc.create_input_request(
        db,
        uid,
        [{"field_key": "notice", "label": "Notice period?", "required": True}],
        run_id="run-notify-1",
        job_id=job.id,
        job_title=job.title,
    )
    assert req.channel_notified is False

    sent_texts: list[str] = []

    def _tg_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_texts.append(json.loads(request.content.decode("utf-8"))["text"])
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    tg = TelegramTransport(
        token="111222:VALIDTOKEN12345",
        allowed_user_id="424242",
        chat_id="424242",
        user_id=uid,
        http_transport=httpx.MockTransport(_tg_handler),
    )
    disp = ChannelDispatcher(store=InMemoryStateStore(), telegram_transport=tg)

    count = asyncio.run(disp.flush_unnotified_input_requests(db, user))
    assert count == 1
    assert len(sent_texts) == 1
    assert "Acme — Systems Engineer" in sent_texts[0]
    assert "Notice period?" in sent_texts[0]

    db.refresh(req)
    assert req.channel_notified is True

    # Calling flush again does not re-send.
    assert asyncio.run(disp.flush_unnotified_input_requests(db, user)) == 0
    assert len(sent_texts) == 1

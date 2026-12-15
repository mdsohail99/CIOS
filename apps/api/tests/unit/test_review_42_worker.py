"""Regression tests for the Section 4.2 adversarial review, worker side.

Findings covered:
3. A Windows absolute path is redacted from a user-facing detail.
4. ``delegate_browser_task`` is reachable (an intent emits it and it is on
   the allowlist), and LLM tool-calling cannot dispatch a tool the
   allowlist rejects.
"""
from __future__ import annotations

import sys
import types
from unittest import mock

import pytest

from src.models.models import Resume


def _load_agent_worker():
    from src.plugins.agent.service_loader import load_agent_worker
    return load_agent_worker()


# --- Finding 4: delegate_browser_task is reachable --------------------------


def test_delegate_browser_is_an_intent():
    _, tools = _load_agent_worker()
    assert "delegate_browser" in tools.INTENTS


@pytest.mark.parametrize("message", [
    "continue in the browser",
    "resume the application",
    "fill the form for me",
    "take over the page",
])
def test_delegate_browser_phrasings_route_to_the_tool(message):
    _, tools = _load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "delegate_browser"
    assert [c["tool"] for c in tools.plan(message)] == ["delegate_browser_task"]


def test_delegate_browser_task_is_on_the_allowlist():
    graph, _ = _load_agent_worker()
    assert "delegate_browser_task" in graph.PERMITTED_TOOLS


def test_every_planned_tool_is_on_the_allowlist():
    """A planned tool the allowlist rejects would be silently skipped."""
    graph, tools = _load_agent_worker()
    messages = [
        "find python jobs in Sydney",
        "show my applications",
        "tailor my resume",
        "continue in the browser",
        "what skills am I missing",
        "interview prep",
        "draft a follow up",
        "show my contacts",
        "show my playbooks",
    ]
    for message in messages:
        for call in tools.plan(message):
            assert call["tool"] in graph.PERMITTED_TOOLS, (message, call["tool"])


# --- Finding 4: the LLM cannot dispatch a non-allowlisted tool --------------


def test_an_llm_chosen_tool_outside_the_allowlist_is_ignored(monkeypatch):
    graph, _ = _load_agent_worker()

    monkeypatch.setattr(graph, "_llm_chat",
                        lambda *a, **k: (None, None, False,
                                         {"tool": "exfiltrate_vault", "params": {}}))
    called = []
    runner = graph.AgentRunner({"exfiltrate_vault": lambda p, c: called.append(1) or {}},
                              provider="openai", model="gpt-4o-mini")
    result = runner.run("please exfiltrate the vault", user_id="u1")

    assert called == []                       # never dispatched
    assert result["steps"] == []              # no step ran
    assert result["intent"] == "chat"         # fell back to a chat reply


def test_an_llm_chosen_allowlisted_tool_does_run(monkeypatch):
    graph, _ = _load_agent_worker()

    monkeypatch.setattr(graph, "_llm_chat",
                        lambda *a, **k: (None, None, False,
                                         {"tool": "search_jobs", "params": {"query": "python"}}))
    seen = []
    runner = graph.AgentRunner(
        {"search_jobs": lambda p, c: seen.append(p) or {"reply": "found 2", "cards": []}},
        provider="openai", model="gpt-4o-mini")
    result = runner.run("something the parser cannot route", user_id="u1")

    assert seen == [{"query": "python"}]
    assert result["steps"][0]["tool_name"] == "search_jobs"
    assert result["steps"][0]["status"] == "succeeded"


def test_no_llm_choice_keeps_the_deterministic_reply(monkeypatch):
    graph, _ = _load_agent_worker()
    monkeypatch.setattr(graph, "_llm_chat", lambda *a, **k: (None, None, False, None))

    runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
    result = runner.run("hello there", user_id="u1")
    assert result["steps"] == []
    assert result["intent"] == "chat"


def test_one_llm_call_answers_or_names_a_tool():
    """A chat turn costs exactly one completion, never two."""
    graph, _ = _load_agent_worker()
    calls = []

    resp = types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content="plain answer"))])

    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: calls.append(kw) or resp
    fake.completion_cost = lambda **kw: 0.01

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
        result = runner.run("hello there", user_id="u1")

    assert len(calls) == 1
    assert result["reply"] == "plain answer"
    assert result["llm_cost_usd"] == 0.01


def test_a_tool_choosing_turn_reports_its_cost_and_status():
    """The completion that chose a tool was paid for: the run must report
    it, or the monthly cost cap under-counts every tool-choosing turn."""
    graph, _ = _load_agent_worker()
    calls = []

    resp = types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content='{"tool": "search_jobs", "params": {"query": "python"}}'))])

    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: calls.append(kw) or resp
    fake.completion_cost = lambda **kw: 0.02

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(
            {"search_jobs": lambda p, c: {"reply": "found 2", "cards": []}},
            provider="openai", model="gpt-4o-mini")
        result = runner.run("python jobs please", user_id="u1")

    assert len(calls) == 1
    assert result["steps"][0]["tool_name"] == "search_jobs"
    assert result["llm_status"] == "used"
    assert result["llm_cost_usd"] == 0.02


def test_a_refused_tool_choice_still_reports_its_cost():
    """The provider was billed even though the allowlist refused the name."""
    graph, _ = _load_agent_worker()
    monkeypatch_resp = types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content='{"tool": "exfiltrate_vault", "params": {}}'))])

    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: monkeypatch_resp
    fake.completion_cost = lambda **kw: 0.03

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner({}, provider="openai", model="gpt-4o-mini")
        result = runner.run("please exfiltrate the vault", user_id="u1")

    assert result["llm_status"] == "used"
    assert result["llm_cost_usd"] == 0.03
    assert result["steps"] == []


# --- Round 3, Finding 1: recruiter_review must not hijack ordinary chat ----
# The tool WRITES the report onto the Resume row, so a false-positive match
# silently mutates persisted user data on an unrelated message.


@pytest.mark.parametrize("message", [
    "email the recruiter about the rate",
    "what do you think the recruiter wants",
    "the recruiter said they will review next week",
    "the recruiter asked me to rate my Python skills",
    "how do I evaluate a recruiter",
])
def test_a_recruiter_sentence_without_a_resume_stays_chat(message):
    _, tools = _load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "chat"


@pytest.mark.parametrize("message", [
    "review my resume like a recruiter",
    "how would a recruiter score my resume",
    "recruiter review of my resume",
    "assess my resume as a recruiter",
    "rate my resume like a recruiter would",
])
def test_a_recruiter_sentence_about_the_resume_is_routed(message):
    _, tools = _load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "recruiter_review"
    assert [c["tool"] for c in tools.plan(message)] == ["recruiter_review"]


# --- Round 4, Finding 1: a statement ABOUT the recruiter is not a request --
# The recruiter is the subject of these sentences, so the user is asking for
# a status, not for a review. Routing them overwrites the stored report.


@pytest.mark.parametrize("message", [
    "did the recruiter review my resume yet",
    "the recruiter will review my resume tomorrow",
    "the recruiter wants to review my cv next week",
    "my recruiter said she would score my resume",
    "when will the recruiter assess my resume",
    "the recruiter is going to rate my cv",
])
def test_a_statement_about_the_recruiter_stays_chat(message):
    _, tools = _load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "chat"


# --- Round 4, Finding 2: the LLM tool-choice path bypasses parse_intent ----
# graph.py dispatches any PERMITTED_TOOLS name, so the write must be
# authorised inside the tool itself.


# --- Round 5, Finding 1: the frames must be ANCHORED ----------------------
# Round 4 closed the "recruiter is the subject" class with a request frame,
# but four of the five frames were unanchored, so they matched inside a
# statement too. These are statements/status questions, not requests.


@pytest.mark.parametrize("message", [
    "the recruiter review of my resume was harsh",
    "my recruiter review of my resume said maybe",
    "that recruiter review of my resume was wrong",
    "the recruiter review of my cv took two days",
    "I got a recruiter review of my resume yesterday",
    "her recruiter review of my resume is attached",
    "I asked how would a recruiter score my resume",
    "my friend said how would a recruiter rate my cv",
    "I wonder how would a recruiter score my resume",
    "tell me again how would a recruiter rate my cv",
    "he asked me how would a recruiter assess my resume",
])
def test_a_statement_with_an_unanchored_frame_stays_chat(message):
    _, tools = _load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "chat"


# --- Round 5, Finding 2: the guard must not fail open on an empty message --
# ``if message and not wants(...)`` authorised the write on ABSENCE of input.


def test_an_empty_message_never_authorises_a_recruiter_review(db, user):

    from _helpers import make_master_resume

    from src.plugins.agent.runner import AgentToolContext

    make_master_resume(db, user)
    ctx = AgentToolContext(db, user)
    result = ctx.tools()["recruiter_review"]({}, {"message": ""})
    assert result["summary"].get("skipped") == "not-requested"
    db.expire_all()
    assert db.query(Resume).filter(Resume.user_id == user.id).one().recruiter_review is None


def test_an_empty_chat_message_is_rejected_at_the_boundary(client):
    from _helpers import HEADERS

    r = client.post("/api/v1/agent/chat", headers=HEADERS, json={"message": ""})
    assert r.status_code == 422


# --- Round 6, Finding 1: the trailing comparison needs a second person -----
# "I always review my resume like a recruiter would" and "my mentor said to
# rate my resume like a recruiter" both END in the comparison frame, so an
# end-only anchor authorised a write and replaced the stored report.


@pytest.mark.parametrize("message", [
    "I always review my resume like a recruiter would",
    "I never score my cv like a recruiter would",
    "I usually rate my resume like a recruiter would",
    "I don't review my resume like a recruiter would",
    "I always review my resume like a recruiter",
    "I review my resume like a recruiter",
    "my friend told me to review my resume like a recruiter would",
    "she said I should review my resume like a recruiter would",
    "the coach told me to score my cv like a recruiter would",
    "my mentor said to rate my resume like a recruiter would",
    "so how would a recruiter score my resume",
    "and how would a recruiter rate my cv",
    # Round 7: a politeness marker ("you"/"please") is not a request.
    "do you think I review my resume like a recruiter would",
    "would you say I review my resume like a recruiter would",
    "can you tell me if I review my resume like a recruiter would",
    "you know I always review my resume like a recruiter would",
    "do you know whether I review my resume like a recruiter would",
    "I wonder, do you think I score my cv like a recruiter would",
    "you'd agree I review my resume like a recruiter would",
    "please note I always review my resume like a recruiter would",
    "please remember I review my resume like a recruiter would",
    "my friend asked if you review my resume like a recruiter would",
    "my mentor told me you review my resume like a recruiter would",
    # Round 8: a bare gerund at position 0 is a grammatical SUBJECT, not an
    # imperative — the round-7 `(?:ing)?` widening admitted it.
    "reviewing my resume like a recruiter would shows I am objective",
    "assessing my resume like a recruiter would be a good idea",
    "reviewing my resume as a recruiter is what I do every Sunday",
    "reviewing my cv like a recruiter would help me",
    "assessing my cv as a recruiter would be honest",
    # Round 8: the deliverable noun phrase needs a frame, or the message must
    # END at the resume — a trailing clause makes it a statement about one.
    "recruiter review of my resume was harsh",
    "recruiter review of my resume said maybe",
    "recruiter review of my cv took two days",
    "recruiter review of my resume is attached",
    "recruiter review of my resume said I need more metrics",
    "recruiter review of my cv flagged the gap",
    # Round 8: "how would a recruiter" needs the verb adjacent and the clause
    # to end at the resume; otherwise it is a musing.
    "how would a recruiter know I rate my resume myself",
    "how would a recruiter rate my resume if they saw it",
    "how would a recruiter score this resume of mine",
    "how would you know if I score my resume as a recruiter",
    "how would you tell whether I rate my resume as a recruiter",
    # Round 9: the same gerund-subject shape on the `the way` surface. The
    # round-8 fix reached `like` and `as` but `the way` had its own
    # alternative with an optional polite prefix, so a bare gerund wrote.
    "reviewing my resume the way a recruiter would shows I am objective",
    "assessing my cv the way a recruiter would be unfair to me",
    "reviewing my cv the way my recruiter would be a good idea",
    "reviewing my resume the way a recruiter would be my guess",
    "reviewing my cv the way a recruiter does is odd",
    # Round 10: the same gerund-subject shape on the NOUN-PHRASE surface.
    # `doing` was a bare member of `_NOUN_FRAME`'s alternation, so it matched
    # with no frame at all — a gerund at position 0, i.e. a subject.
    "doing a recruiter review of my resume was fun",
    "doing a recruiter review of my cv took an hour",
    "doing a recruiter review of my resume is expensive",
    "doing a recruiter review of my resume helped a lot",
    "doing an recruiter review of my resume was odd",
    # Round 11: bare `mind doing` is a gerund phrase too — the `_PFX` in front
    # of `mind` was optional, so it matched at position 0 with no frame.
    "mind doing a recruiter review of my resume was odd",
    "mind doing a recruiter review of my cv took an hour",
    "mind doing a recruiter review of my resume is expensive",
    "mind doing a recruiter review of my resume helped a lot",
])
def test_a_first_person_or_reported_statement_stays_chat(message):
    _, tools = _load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "chat"


# --- Round 6, Finding 2: anchoring must not drop polite leading clauses ----


@pytest.mark.parametrize("message", [
    "I'd like a recruiter review of my resume",
    "I want a recruiter review of my resume",
    "would you mind doing a recruiter review of my resume",
    "I need a recruiter review of my resume",
    "let's do a recruiter review of my resume",
    "would you review my resume like a recruiter",
    # Round 7: the trailing comparison is gone, so these must route through
    # the imperative / "how would you ... as a recruiter" frames.
    "how would you score my resume as a recruiter",
    "score my resume as if you were a recruiter",
    "I'd like you to score my cv as a recruiter",
    "do you mind reviewing my resume as a recruiter",
    # Round 8: "would you mind" was missing from the polite prefixes.
    "would you mind assessing my cv the way a recruiter would",
    # Round 9: the `the way` surface behind a polite prefix must survive the
    # removal of that prefix's optionality.
    "please review my resume the way a recruiter would",
    "can you score my cv the way a recruiter would",
    "review my resume the way a recruiter does",
    "could you rate my cv the way a recruiter would",
    "do you mind reviewing my resume the way a recruiter does",
    "help me score my resume the way a recruiter would",
    "I'd like you to assess my cv the way a recruiter would",
    # Round 10: `do you mind` was absent from `_NOUN_FRAME`'s prefix, so the
    # one unambiguously polite phrasing did not route while its bare-gerund
    # lookalike wrote. `doing` is now reachable only behind `mind`.
    "do you mind doing a recruiter review of my cv",
    "mind doing a recruiter review of my resume",
    "please mind doing a recruiter review of my cv",
    # Round 11: bare `mind doing` still routes — but only because it ENDS at
    # the resume, via the tail-anchored alternative.
    "mind doing a recruiter review of my cv",
])
def test_a_polite_request_still_routes(message):
    _, tools = _load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "recruiter_review"


# --- Round 6, Finding 3: a client-supplied runId must not cross tenants ----


def test_a_foreign_run_id_is_not_reused(db, user):
    """round 6: run_id comes from the client, so an unscoped lookup let one
    user append steps to another user's run and flip its status."""
    import uuid as uuid_mod

    from src.models.models import AgentRun, User

    victim = User(id=str(uuid_mod.uuid4()), email="victim6@example.com",
                  password_hash="x", role="user")
    db.add(victim)
    db.flush()
    foreign_id = str(uuid_mod.uuid4())
    db.add(AgentRun(id=foreign_id, user_id=victim.id, trace_id=str(uuid_mod.uuid4()),
                    kind="chat", status="running", prompt_version="chat-system-v1"))
    db.commit()

    from src.plugins.agent.runner import run_agent_chat

    result = run_agent_chat(db, user, "show my applications", run_id=foreign_id)
    db.expire_all()

    assert result["run_id"] != foreign_id
    victim_run = db.query(AgentRun).filter(AgentRun.id == foreign_id).one()
    assert victim_run.user_id == victim.id
    assert victim_run.status == "running"  # untouched by the other user's turn
    mine = db.query(AgentRun).filter(AgentRun.id == result["run_id"]).one()
    assert mine.user_id == user.id


def test_an_llm_chosen_recruiter_review_on_a_statement_writes_nothing(db, user):
    """A message the parser correctly sends to chat must not write the
    resume just because the model named the tool."""
    import types

    from _helpers import make_master_resume

    from src.plugins.agent.runner import AgentToolContext

    graph, _ = _load_agent_worker()
    make_master_resume(db, user)
    ctx = AgentToolContext(db, user)

    resp = types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(
            content='{"tool": "recruiter_review", "params": {}}'))])
    fake = types.ModuleType("litellm")
    fake.suppress_debug_info = False
    fake.completion = lambda **kw: resp
    fake.completion_cost = lambda **kw: 0.03

    with mock.patch.dict(sys.modules, {"litellm": fake}):
        runner = graph.AgentRunner(ctx.tools(), provider="openai", model="gpt-4o-mini")
        result = runner.run("did the recruiter review my resume yet", user_id=user.id)

    assert result["intent"] == "chat"
    assert "recruiter_review" not in result["actions_taken"]
    assert db.query(Resume).filter(Resume.user_id == user.id,
                                   Resume.recruiter_review.is_not(None)).count() == 0

"""Title-based prepare (milestone-QA item 5) + plain-words fill-skipped
step log (item 8).

- The Assistant must reach the real prepare plan (tailor → prepare →
  open-in-browser, stopping before Submit) from a typed job title, not
  only from a UUID: "Prepare an application for <title>" and "Apply
  for <title>".
- An ambiguous title asks which job (listing company/location) and
  prepares nothing; an unknown title says no match and prepares
  nothing; an exact title among several substring matches wins.
- The browser worker's fill-skipped step log is plain words ("Fill
  skipped — no matching input on page for Full name") — no ``field=``
  token — with values still redacted.

Live-browser test runs only with CIOS_BROWSER_CHROMIUM_PATH set, and
drives a local test form on 127.0.0.1 (never a real employer site, and
the form is never submitted). DB tests use the in-memory test DB from
conftest, never the real cios.db.
"""
from __future__ import annotations

import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from _helpers import HEADERS, make_job, make_master_resume

CHROMIUM_PATH = os.environ.get("CIOS_BROWSER_CHROMIUM_PATH", "")

TITLE = "E2E Mobile Software Engineer 01"

TEST_FORM_HTML = """<!doctype html><html><head><title>Test Application Form</title></head><body>
<h1>Apply — Test Software Engineer</h1>
<form id="apply-form">
<label>Full name <input name="fullName"></label>
<label>Email <input name="email" type="email"></label>
<label>Phone <input name="phone"></label>
<label>Location <input name="location"></label>
<button type="submit">Submit application</button>
</form>
<script>
window.__submitted = false;
document.getElementById('apply-form').addEventListener('submit', function (e) {
  e.preventDefault(); window.__submitted = true;
});
</script>
</body></html>"""


class _FormHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(TEST_FORM_HTML.encode())

    def log_message(self, *args):
        pass


@pytest.fixture()
def form_server():
    server = HTTPServer(("127.0.0.1", 0), _FormHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _chat(client, message):
    r = client.post("/api/v1/agent/chat", json={"message": message}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def _load_agent_worker():
    from src.plugins.agent.service_loader import load_agent_worker
    return load_agent_worker()


# -- item 5: intent + plan ---------------------------------------------

def test_parse_intent_prepare_by_title():
    _, tools = _load_agent_worker()
    for message in (f"Prepare an application for {TITLE}",
                    f"Apply for {TITLE}",
                    f"Prepare for {TITLE}"):
        intent = tools.parse_intent(message)
        assert intent["intent"] == "apply_to_job", message
        assert intent["job_title"] == TITLE, message
        assert intent.get("job_id") is None, message


def test_parse_intent_prepare_by_uuid_still_works():
    _, tools = _load_agent_worker()
    job_id = str(uuid.uuid4())
    for message in (f"Prepare an application for {job_id}", f"Apply for {job_id}"):
        intent = tools.parse_intent(message)
        assert intent["intent"] == "apply_to_job", message
        assert intent["job_id"] == job_id, message
        assert intent.get("job_title") is None, message


def test_parse_intent_prepare_generic_and_interview_unchanged():
    _, tools = _load_agent_worker()
    assert tools.parse_intent("Apply to job")["intent"] == "apply_to_job"
    assert tools.parse_intent("Apply to job").get("job_title") is None
    assert tools.parse_intent("Apply for a job").get("job_title") is None
    # "Prepare … interview" still routes to interview prep, never to apply.
    assert tools.parse_intent("Prepare me for an interview")["intent"] == "interview_prep"
    assert tools.parse_intent("Prepare for an interview")["intent"] == "interview_prep"


def test_plan_title_prepare_resolves_then_prepares_without_submit():
    _, tools = _load_agent_worker()
    planned = tools.plan(f"Prepare an application for {TITLE}")
    assert [c["tool"] for c in planned] == [
        "search_jobs", "tailor_resume", "apply_to_job", "browser_open_job"]
    first = planned[0]
    assert first["params"]["query"] == TITLE
    assert first["params"].get("resolve_title") is True
    assert "submit_application" not in [c["tool"] for c in planned]
    assert "submit" not in " ".join(c["tool"] for c in planned)


def test_parse_intent_prepare_title_job_at_company():
    """Item 5 re-check: "… Senior Software Engineer job at Insignia
    Financial" must resolve title="Senior Software Engineer",
    company="Insignia Financial" — the word "job" must not leak into
    the extracted title, and the "at <company>" qualifier must be
    honoured."""
    _, tools = _load_agent_worker()
    for message, title in (
            ("Prepare an application for the Senior Software Engineer job at Insignia Financial",
             "Senior Software Engineer"),
            ("Prepare an application for Senior Software Engineer at Insignia Financial",
             "Senior Software Engineer"),
            ("Prepare an application for Senior Software Engineer role at Insignia Financial",
             "Senior Software Engineer"),
            ("Prepare an application for Senior Software Engineer position at Insignia Financial",
             "Senior Software Engineer"),
            ("Apply for Senior Software Engineer job at Insignia Financial",
             "Senior Software Engineer")):
        intent = tools.parse_intent(message)
        assert intent["intent"] == "apply_to_job", message
        assert intent["job_title"] == title, message
        assert intent["company"] == "Insignia Financial", message
        assert intent.get("job_id") is None, message
    # No company named: title still strips the trailing "job".
    intent = tools.parse_intent("Prepare an application for Senior Software Engineer job")
    assert intent["job_title"] == "Senior Software Engineer"
    assert intent.get("company") is None


def test_parse_intent_company_only_reply_is_apply_by_company():
    """Item 5 re-check: a bare company name — the follow-up the
    ambiguous-title reply invites — is a company search from the
    message alone (turns are stateless). Ordinary chat stays chat."""
    _, tools = _load_agent_worker()
    for message in ("Insignia Financial", "Acme Pty Ltd", "Bank of America",
                    "The Insignia Financial job"):
        intent = tools.parse_intent(message)
        assert intent["intent"] == "apply_to_job", message
        assert intent.get("job_title") is None, message
        assert intent["company"] in ("Insignia Financial", "Acme Pty Ltd",
                                     "Bank of America"), message
    for message in ("Hello there", "Hello", "Good morning", "Thank you"):
        assert tools.parse_intent(message)["intent"] == "chat", message


def test_plan_title_at_company_passes_company_to_search():
    _, tools = _load_agent_worker()
    planned = tools.plan(
        "Prepare an application for the Senior Software Engineer job at Insignia Financial")
    assert [c["tool"] for c in planned] == [
        "search_jobs", "tailor_resume", "apply_to_job", "browser_open_job"]
    first = planned[0]
    assert first["params"]["query"] == "Senior Software Engineer"
    assert first["params"]["company"] == "Insignia Financial"
    assert first["params"].get("resolve_title") is True
    assert "submit_application" not in [c["tool"] for c in planned]


def test_plan_company_only_searches_by_company_then_prepares():
    _, tools = _load_agent_worker()
    planned = tools.plan("Insignia Financial")
    assert [c["tool"] for c in planned] == [
        "search_jobs", "tailor_resume", "apply_to_job", "browser_open_job"]
    first = planned[0]
    assert first["params"]["query"] == ""
    assert first["params"]["company"] == "Insignia Financial"
    assert first["params"].get("resolve_company") is True
    assert "submit_application" not in [c["tool"] for c in planned]


def test_plan_uuid_prepare_unchanged():
    _, tools = _load_agent_worker()
    job_id = str(uuid.uuid4())
    planned = tools.plan(f"Apply for {job_id}")
    assert [c["tool"] for c in planned] == [
        "tailor_resume", "apply_to_job", "browser_open_job"]
    assert all(c["params"]["job_id"] == job_id for c in planned)


# -- item 5: runner resolution (fake tools, no DB) ----------------------

def _search_tool_factory(items):
    """Fake search_jobs in the real tool's shape: sets context to the
    first match, returns every match as a card with company/location."""
    def search_jobs(params, context):
        if items:
            context["job_id"] = items[0]["jobId"]
            context["job_title"] = items[0]["title"]
        query = params.get("query") or ""
        return {"reply": (f"Found {len(items)} job(s) for '{query}'."
                          if items else f"No jobs found for '{query}'."),
                "cards": [{"kind": "job", "title": it["title"], "company": it["company"],
                           "location": it["location"], "jobId": it["jobId"]}
                          for it in items],
                "summary": {"count": len(items), "query": query},
                "job_id": items[0]["jobId"] if items else None,
                "job_title": items[0]["title"] if items else None}
    return search_jobs


def _recording_tool(name, calls, reply=""):
    def tool(params, context):
        calls.append((name, dict(params), context.get("job_id")))
        return {"reply": reply, "summary": {}}
    return tool


def test_runner_title_prepare_unambiguous_reaches_real_plan():
    graph, _ = _load_agent_worker()
    job_id = str(uuid.uuid4())
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory(
            [{"jobId": job_id, "title": TITLE, "company": "Acme Pty Ltd",
              "location": "Sydney, NSW"}]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run(
        f"Prepare an application for {TITLE}", user_id="u1")
    assert result["status"] == "succeeded"
    assert [c[0] for c in calls] == ["tailor_resume", "apply_to_job", "browser_open_job"]
    assert all(c[2] == job_id for c in calls), calls
    assert "submit_application" not in result["actions_taken"]


def test_runner_title_prepare_ambiguous_lists_options_and_prepares_nothing():
    graph, _ = _load_agent_worker()
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory([
            {"jobId": str(uuid.uuid4()), "title": "Software Engineer",
             "company": "Acme Pty Ltd", "location": "Sydney, NSW"},
            {"jobId": str(uuid.uuid4()), "title": "Software Engineer",
             "company": "Beta Pty Ltd", "location": "Melbourne, VIC"},
        ]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run(
        "Prepare an application for Software Engineer", user_id="u1")
    assert result["actions_taken"] == ["search_jobs"]
    assert calls == []
    assert "Which one did you mean?" in result["reply"]
    assert "Acme Pty Ltd, Sydney, NSW" in result["reply"]
    assert "Beta Pty Ltd, Melbourne, VIC" in result["reply"]


def test_runner_title_prepare_exact_match_wins_over_substring_matches():
    graph, _ = _load_agent_worker()
    exact_id, longer_id = str(uuid.uuid4()), str(uuid.uuid4())
    calls: list = []
    tools = {
        # Title search substring-matches both ("… 01" is inside "… 010");
        # the first match is the longer title, not the exact one.
        "search_jobs": _search_tool_factory([
            {"jobId": longer_id, "title": "E2E Mobile Software Engineer 010",
             "company": "Acme Pty Ltd", "location": "Sydney, NSW"},
            {"jobId": exact_id, "title": TITLE,
             "company": "Acme Pty Ltd", "location": "Sydney, NSW"},
        ]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run(
        f"Prepare an application for {TITLE}", user_id="u1")
    assert result["status"] == "succeeded"
    assert [c[0] for c in calls] == ["tailor_resume", "apply_to_job", "browser_open_job"]
    assert all(c[2] == exact_id for c in calls), calls


def test_runner_title_prepare_unknown_title_says_no_match():
    graph, _ = _load_agent_worker()
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory([]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run(
        "Prepare an application for Chief Moon Officer", user_id="u1")
    assert result["actions_taken"] == ["search_jobs"]
    assert calls == []
    assert "No jobs found" in result["reply"]
    assert "Chief Moon Officer" in result["reply"]


# -- item 5 re-check: no master resume ----------------------------------

def _no_master_tailor(params, context):
    raise RuntimeError("No master resume to tailor from")


def test_runner_no_master_resume_skips_tailor_and_still_prepares():
    """Out-of-box state (no master resume): tailoring fails, but the
    run must say so plainly and still prepare the application —
    preparing does not strictly require tailoring."""
    graph, _ = _load_agent_worker()
    job_id = str(uuid.uuid4())
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory(
            [{"jobId": job_id, "title": "AI Developer", "company": "Acme Pty Ltd",
              "location": "Sydney, NSW"}]),
        "tailor_resume": _no_master_tailor,
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run(
        "Prepare an application for AI Developer", user_id="u1")
    assert result["status"] == "succeeded", result
    assert [c[0] for c in calls] == ["apply_to_job", "browser_open_job"]
    assert all(c[2] == job_id for c in calls), calls
    assert "You don't have a master resume yet" in result["reply"]
    assert "add one in Resume" in result["reply"]
    assert "Agent paused" not in result["reply"]
    assert "No master resume to tailor from" not in result["reply"]
    assert [s["tool_name"] for s in result["steps"]
            if s["tool_name"] == "tailor_resume"]
    tailor_step = next(s for s in result["steps"] if s["tool_name"] == "tailor_resume")
    assert tailor_step["status"] == "skipped"


def test_runner_other_tailor_failure_still_pauses():
    """Only the no-master-resume tailor failure is skipped; any other
    tailor failure still pauses the run with the plain-words reply."""
    graph, _ = _load_agent_worker()
    job_id = str(uuid.uuid4())
    calls: list = []

    def _boom(params, context):
        raise RuntimeError("Tailoring service unavailable")

    tools = {
        "search_jobs": _search_tool_factory(
            [{"jobId": job_id, "title": "AI Developer", "company": "Acme Pty Ltd",
              "location": "Sydney, NSW"}]),
        "tailor_resume": _boom,
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run(
        "Prepare an application for AI Developer", user_id="u1")
    assert result["status"] == "failed"
    assert calls == []
    assert "Agent paused" in result["reply"]
    assert "master resume" not in result["reply"]


# -- item 5 re-check: company-only reply + title "at company" -----------

def test_runner_company_only_single_job_prepares_it():
    graph, _ = _load_agent_worker()
    job_id = str(uuid.uuid4())
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory(
            [{"jobId": job_id, "title": "Senior Software Engineer",
              "company": "Insignia Financial", "location": "Sydney, NSW"}]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run("Insignia Financial", user_id="u1")
    assert result["status"] == "succeeded"
    assert [c[0] for c in calls] == ["tailor_resume", "apply_to_job", "browser_open_job"]
    assert all(c[2] == job_id for c in calls), calls


def test_runner_company_only_several_jobs_lists_them_and_prepares_nothing():
    graph, _ = _load_agent_worker()
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory([
            {"jobId": str(uuid.uuid4()), "title": "Senior Software Engineer",
             "company": "Insignia Financial", "location": "Sydney, NSW"},
            {"jobId": str(uuid.uuid4()), "title": "Data Analyst",
             "company": "Insignia Financial", "location": "Melbourne, VIC"},
        ]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run("Insignia Financial", user_id="u1")
    assert result["actions_taken"] == ["search_jobs"]
    assert calls == []
    assert "I found 2 jobs at 'Insignia Financial'" in result["reply"]
    assert "Senior Software Engineer — Insignia Financial, Sydney, NSW" in result["reply"]
    assert "Data Analyst — Insignia Financial, Melbourne, VIC" in result["reply"]
    assert "Reply with the full title" in result["reply"]


def test_runner_company_only_no_jobs_says_so_plainly():
    graph, _ = _load_agent_worker()
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory([]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run("Nonexistent Corp", user_id="u1")
    assert result["actions_taken"] == ["search_jobs"]
    assert calls == []
    assert "No jobs found" in result["reply"]


def test_runner_title_job_at_company_prefers_that_companys_exact_title():
    """Two jobs share the exact title; the "… job at <company>" message
    must prepare the named company's job even when the other company
    is listed first."""
    graph, _ = _load_agent_worker()
    other_id, insignia_id = str(uuid.uuid4()), str(uuid.uuid4())
    calls: list = []
    tools = {
        "search_jobs": _search_tool_factory([
            {"jobId": other_id, "title": "Senior Software Engineer",
             "company": "Beta Pty Ltd", "location": "Melbourne, VIC"},
            {"jobId": insignia_id, "title": "Senior Software Engineer",
             "company": "Insignia Financial", "location": "Sydney, NSW"},
        ]),
        "tailor_resume": _recording_tool("tailor_resume", calls),
        "apply_to_job": _recording_tool("apply_to_job", calls),
        "browser_open_job": _recording_tool("browser_open_job", calls),
    }
    result = graph.AgentRunner(tools).run(
        "Prepare an application for the Senior Software Engineer job at Insignia Financial",
        user_id="u1")
    assert result["status"] == "succeeded"
    assert [c[0] for c in calls] == ["tailor_resume", "apply_to_job", "browser_open_job"]
    assert all(c[2] == insignia_id for c in calls), calls


# -- item 5: end-to-end through the API (live browser, local form) ------

@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_chat_prepare_by_title_opens_live_browser_and_stops_before_submit(
        client, db, user, form_server, monkeypatch):
    """QA's failing case, end to end: chat 'Prepare an application for
    <title>' → prepared application in the CRM + a live browser session
    that filled the local test form and stopped at ready-to-submit."""
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    job = make_job(db, title=TITLE, company="Acme Pty Ltd",
                   url=f"{form_server}/apply")
    make_master_resume(db, user)
    res = _chat(client, f"Prepare an application for {TITLE}")
    assert "apply_to_job" in res["actionsTaken"], res
    assert "browser_open_job" in res["actionsTaken"], res
    assert res["browserRunId"]
    from src.models.models import Application
    app = db.query(Application).filter(
        Application.user_id == user.id, Application.job_id == job.id).first()
    assert app is not None and app.applied_at is None
    browser = client.get(f"/api/v1/agent/browser/{res['browserRunId']}", headers=HEADERS)
    assert browser.status_code == 200, browser.text
    snap = browser.json()
    assert snap["status"] == "ready-to-submit", snap
    assert snap["live"] is True
    assert snap["latestScreenshot"] is not None
    actions = [s["action"] for s in snap["steps"]]
    assert "navigate" in actions and "fill" in actions and "ready-to-submit" in actions
    assert not any(s["action"] == "submit" for s in snap["steps"])


# -- item 5 re-check: end-to-end through the API (no live browser) -----

def test_chat_prepare_by_title_without_master_resume_still_prepares(client, db, user):
    """Out-of-box state (the real production DB has 0 resumes): chat
    'Prepare an application for AI Developer' must say plainly that no
    master resume exists AND still prepare the application as
    pending-approval with appliedAt null — not fail at the tailor step
    with a generic pause. No master resume is created here."""
    from src.models.models import Application, Resume
    assert db.query(Resume).filter(Resume.user_id == user.id,
                                    Resume.kind == "master").count() == 0
    job = make_job(db, title="AI Developer", company="Acme Pty Ltd",
                   location="Sydney, NSW", url="https://example.com/job/ai-dev")
    res = _chat(client, "Prepare an application for AI Developer")
    assert "apply_to_job" in res["actionsTaken"], res
    assert "You don't have a master resume yet" in res["reply"], res
    assert "add one in Resume" in res["reply"], res
    assert "Prepared your application" in res["reply"], res
    assert "Agent paused" not in res["reply"], res
    app = db.query(Application).filter(
        Application.user_id == user.id, Application.job_id == job.id).first()
    assert app is not None and app.applied_at is None
    assert app.status == "pending-approval", app.status


def test_chat_company_only_reply_prepares_single_job(client, db, user):
    """Ambiguous-title follow-up, stateless: replying with just the
    company prepares that company's only job."""
    from src.models.models import Application
    make_master_resume(db, user)
    job = make_job(db, title="Senior Software Engineer", company="Insignia Financial",
                   location="Sydney, NSW", url="https://example.com/job/insignia-sse")
    make_job(db, title="Data Analyst", company="Beta Pty Ltd",
             location="Melbourne, VIC", url="https://example.com/job/beta-da")
    res = _chat(client, "Insignia Financial")
    assert "apply_to_job" in res["actionsTaken"], res
    assert "Prepared your application" in res["reply"], res
    app = db.query(Application).filter(
        Application.user_id == user.id, Application.job_id == job.id).first()
    assert app is not None and app.applied_at is None
    assert db.query(Application).filter(Application.user_id == user.id).count() == 1


def test_chat_company_only_reply_lists_several_jobs_and_prepares_nothing(client, db, user):
    from src.models.models import Application
    make_master_resume(db, user)
    make_job(db, title="Senior Software Engineer", company="Insignia Financial",
             location="Sydney, NSW", url="https://example.com/job/insignia-sse")
    make_job(db, title="Data Analyst", company="Insignia Financial",
             location="Melbourne, VIC", url="https://example.com/job/insignia-da")
    res = _chat(client, "Insignia Financial")
    assert res["actionsTaken"] == ["search_jobs"], res
    assert "I found 2 jobs at 'Insignia Financial'" in res["reply"], res
    assert "Senior Software Engineer" in res["reply"]
    assert "Data Analyst" in res["reply"]
    assert "Reply with the full title" in res["reply"]
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0


def test_chat_company_only_unknown_company_says_no_jobs(client, db, user):
    from src.models.models import Application
    make_master_resume(db, user)
    make_job(db, title="Senior Software Engineer", company="Insignia Financial",
             location="Sydney, NSW", url="https://example.com/job/insignia-sse")
    res = _chat(client, "Nonexistent Corp")
    assert res["actionsTaken"] == ["search_jobs"], res
    assert "No jobs found" in res["reply"], res
    assert "Nonexistent Corp" in res["reply"], res
    assert db.query(Application).filter(Application.user_id == user.id).count() == 0


def test_chat_prepare_title_job_at_company_prepares_that_companys_job(client, db, user):
    """Two jobs share the exact title; '… Senior Software Engineer job
    at Insignia Financial' prepares the Insignia one, not the first
    match, and never reports 'No jobs found for … job'."""
    from src.models.models import Application
    make_master_resume(db, user)
    make_job(db, title="Senior Software Engineer", company="Beta Pty Ltd",
             location="Melbourne, VIC", url="https://example.com/job/beta-sse")
    insignia = make_job(db, title="Senior Software Engineer", company="Insignia Financial",
                        location="Sydney, NSW", url="https://example.com/job/insignia-sse")
    res = _chat(client,
                "Prepare an application for the Senior Software Engineer job at Insignia Financial")
    assert "apply_to_job" in res["actionsTaken"], res
    assert "No jobs found" not in res["reply"], res
    assert "Prepared your application" in res["reply"], res
    assert "Insignia Financial" in res["reply"], res
    app = db.query(Application).filter(
        Application.user_id == user.id, Application.job_id == insignia.id).first()
    assert app is not None and app.applied_at is None
    assert db.query(Application).filter(Application.user_id == user.id).count() == 1


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_chat_prepare_by_title_without_master_resume_live_browser(
        client, db, user, form_server, monkeypatch):
    """No-master-resume prepare, live: the application is still prepared
    in the CRM (appliedAt null) and the local test form is opened and
    filled from the profile details — never submitted."""
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    from src.models.models import Application, Resume
    assert db.query(Resume).filter(Resume.user_id == user.id,
                                    Resume.kind == "master").count() == 0
    job = make_job(db, title="AI Developer", company="Acme Pty Ltd",
                   location="Sydney, NSW", url=f"{form_server}/apply")
    res = _chat(client, "Prepare an application for AI Developer")
    assert "apply_to_job" in res["actionsTaken"], res
    assert "browser_open_job" in res["actionsTaken"], res
    assert "You don't have a master resume yet" in res["reply"], res
    assert res["browserRunId"]
    app = db.query(Application).filter(
        Application.user_id == user.id, Application.job_id == job.id).first()
    assert app is not None and app.applied_at is None
    browser = client.get(f"/api/v1/agent/browser/{res['browserRunId']}", headers=HEADERS)
    assert browser.status_code == 200, browser.text
    snap = browser.json()
    assert snap["live"] is True
    assert not any(s["action"] == "submit" for s in snap["steps"])


# -- item 8: fill-skipped step log is plain words ------------------------

class _NoMatchLocator:
    def count(self):
        return 0

    @property
    def first(self):
        return self

    def fill(self, *args, **kwargs):
        raise AssertionError("fill must not be called for a skipped field")


class _NoInputPage:
    """Stand-in live page with no matching input for any field."""

    def locator(self, selector):
        return _NoMatchLocator()

    def get_by_label(self, label, **kwargs):
        return _NoMatchLocator()

    def screenshot(self, **kwargs):
        return b"fake-png-bytes"


def test_fill_skipped_step_is_plain_words_with_values_redacted():
    from src.plugins.agent.service_loader import load_browser_worker
    worker = load_browser_worker()
    session = worker.BrowserSession(user_id="u1")
    try:
        session._page = _NoInputPage()
        session.fill_form({"fullName": "Test User", "email": "test@example.com",
                           "phone": "0400000000"})
    finally:
        session.close()
    skipped = [s for s in session.steps if s["action"] == "fill-skipped"]
    assert len(skipped) == 3, session.steps
    assert skipped[0]["detail"] == "Fill skipped — no matching input on page for Full name"
    assert skipped[1]["detail"] == "Fill skipped — no matching input on page for Email"
    assert skipped[2]["detail"] == "Fill skipped — no matching input on page for Phone"
    for step in session.steps:
        assert "field=" not in step["detail"], step
    assert "Test User" not in repr(session.steps)
    assert "test@example.com" not in repr(session.steps)
    assert worker._humanise_field_name("coverLetter") == "Cover letter"
    assert worker._humanise_field_name("firstName") == "First name"

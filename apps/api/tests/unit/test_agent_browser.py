"""Agent chat (real tools, live CRM) + live browser sessions (spec §19–20).

- Chat intents run real tools: find jobs over ingested listings,
  tailor against the master resume, show applications from the CRM,
  prepare an application (never submit).
- Browser sessions: pause / resume / take-over / hand-back are real
  state transitions, audit-logged; illegal transitions are 409.
- NO-SUBMIT: the worker has no submit method, refuses submit controls,
  and a prepared application always has applied_at=None until the user
  presses Submit himself.
- Live-browser tests (test_browser_session_live_*) run only when
  CIOS_BROWSER_CHROMIUM_PATH points at a Chromium binary; they drive
  a real page, fill a test form, screenshot it, and assert the form
  was NOT submitted. (Navigation has no origin restriction since the
  2026-12-01 owner decision, so no test-origin env var is needed.)
"""
from __future__ import annotations

import base64
import os
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from _helpers import HEADERS, make_job, make_master_resume

CHROMIUM_PATH = os.environ.get("CIOS_BROWSER_CHROMIUM_PATH", "")


@pytest.fixture(autouse=True)
def _registered_subscribers():
    """Mirror ``main.startup()``: the ``client`` fixture's TestClient
    is never entered as a context manager, so the startup event (and
    its ``register_all_subscribers`` call) never runs in these tests.
    Without this, no plugin subscriber would fire on HTTP flows —
    including the agent session-close on ``application.submitted``,
    which moved behind the Event Bus (re-audit item 8)."""
    from src.core.event_bus import reset
    from src.core.plugins import get_registry
    from src.core.subscribers import register_all_subscribers

    reset()
    register_all_subscribers(get_registry())
    yield
    reset()

TEST_FORM_HTML = """<!doctype html><html><head><title>Test Application Form</title></head><body>
<h1>Apply — Test Software Engineer</h1>
<form id="apply-form">
<label>Full name <input name="fullName"></label>
<label>Email <input name="email" type="email"></label>
<label>Phone <input name="phone"></label>
<label>Location <input name="location"></label>
<label>Verification code <input id="code-input"></label>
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


UPLOAD_FORM_HTML = """<!doctype html><html><head><title>Test Upload Form</title></head><body>
<h1>Apply — Test Software Engineer</h1>
<form id="apply-form">
<label>Full name <input name="fullName"></label>
<label>Resume <input type="file" name="resume" accept=".pdf,.txt,.docx"></label>
<button type="submit">Submit application</button>
</form>
<script>
window.__submitted = false;
document.getElementById('apply-form').addEventListener('submit', function (e) {
  e.preventDefault(); window.__submitted = true;
});
</script>
</body></html>"""


class _UploadFormHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(UPLOAD_FORM_HTML.encode())

    def log_message(self, *args):
        pass


# -- upload + real submit form -------------------------------------------
# Same shape as the upload form, but the form really POSTs (multipart)
# to /submitted, so a test can prove the resume bytes reach the server
# when the user presses Submit after an upload.
SUBMIT_FORM_HTML = """<!doctype html><html><head><title>Test Application Form</title></head><body>
<h1>Apply — Test Software Engineer</h1>
<form id="apply-form" method="post" action="/submitted" enctype="multipart/form-data">
<label>Full name <input name="fullName"></label>
<label>Email <input name="email" type="email"></label>
<label>Phone <input name="phone"></label>
<label>Location <input name="location"></label>
<label>Resume <input type="file" name="resume" accept=".pdf,.txt,.docx"></label>
<button type="submit">Submit application</button>
</form>
</body></html>"""


class _SubmitFormHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(SUBMIT_FORM_HTML.encode())

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.received.append((self.path, body))
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"received")

    def log_message(self, *args):
        pass


@pytest.fixture()
def submit_form_server():
    server = HTTPServer(("127.0.0.1", 0), _SubmitFormHandler)
    server.received = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", server
    server.shutdown()
    server.server_close()


@pytest.fixture()
def upload_form_server():
    server = HTTPServer(("127.0.0.1", 0), _UploadFormHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _load_worker():
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "..",
                                    "services", "browser-worker", "src"))
    import worker
    return worker


def _take_over(client, run_id):
    r = client.post(f"/api/v1/agent/browser/{run_id}/take-over", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r


def _sentinel_resume_file(tmp_path, sentinel="RESUME-SENTINEL-CONTENT-9f3a7"):
    path = tmp_path / "resume.txt"
    path.write_text(f"Test User\nSkills: python, {sentinel}\nExperience: Software Engineer at Acme\n")
    return path, sentinel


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


def test_chat_find_jobs_uses_live_listings(client, db, user):
    make_job(db, title="Python Developer", company="Acme Pty Ltd")
    make_job(db, title="Python Engineer", company="Beta Pty Ltd")
    make_master_resume(db, user)
    res = _chat(client, "Find Python jobs in Perth")
    assert "search_jobs" in res["actionsTaken"]
    assert "2 job" in res["reply"]
    assert len(res["cards"]) == 2
    assert res["cards"][0]["title"] in ("Python Developer", "Python Engineer")
    # Run + steps persisted for replay.
    run = client.get(f"/api/v1/agent/runs/{res['runId']}", headers=HEADERS)
    assert run.status_code == 200, run.text
    assert run.json()["status"] == "succeeded"
    assert any(s["toolName"] == "search_jobs" for s in run.json()["steps"])


def test_chat_find_jobs_empty_listings(client, db, user):
    res = _chat(client, "Find Go jobs in Sydney")
    assert "No jobs found" in res["reply"]
    assert res["cards"] == []


def test_chat_show_applications_reads_crm(client, db, user):
    job = make_job(db)
    make_master_resume(db, user)
    r = client.post(f"/api/v1/jobs/{job.id}/apply", json={"mode": "review"},
                    headers={**HEADERS, "Idempotency-Key": "chat-apps-1"})
    assert r.status_code == 201, r.text
    res = _chat(client, "Show my applications")
    assert "1 application" in res["reply"]
    assert "pending approval" in res["reply"]
    assert res["cards"][0]["applicationId"] == r.json()["id"]


def test_chat_tailor_resume_creates_stored_tailored_resume(client, db, user):
    job = make_job(db, title="Python Developer")
    make_master_resume(db, user)
    res = _chat(client, "Tailor my resume")
    assert "tailor_resume" in res["actionsTaken"]
    assert "ATS score" in res["reply"]
    tailored_cards = [c for c in res["cards"] if c["kind"] == "tailored-resume"]
    assert len(tailored_cards) == 1
    from src.models.models import Resume
    tailored = db.query(Resume).filter(Resume.user_id == user.id, Resume.kind == "tailored").all()
    assert len(tailored) == 1
    assert tailored[0].job_id == job.id
    assert tailored[0].ats_score is not None


def test_chat_apply_prepares_but_never_submits(client, db, user):
    job = make_job(db)
    make_master_resume(db, user)
    res = _chat(client, f"Apply to job {job.id}")
    assert "apply_to_job" in res["actionsTaken"]
    assert "browser_open_job" in res["actionsTaken"]
    assert res["browserRunId"]
    from src.models.models import Application
    app = db.query(Application).filter(Application.user_id == user.id, Application.job_id == job.id).first()
    assert app is not None
    # ADR-028: BrowserSubAgent records 'waiting-for-user' on Application when a live
    # page (e.g. example.com 404) exposes no fillable fields or hits an auth/CAPTCHA gate.
    assert app.status in ("ready-to-submit", "pending-approval", "waiting-for-user")
    assert app.applied_at is None  # NO-SUBMIT: only the user pressing Submit sets this
    # No origin restriction anymore (owner decision 2026-12-01): the
    # seeded job URL is no longer refused, so the browser opens the
    # page for real where a browser exists (ready-to-submit, live) and
    # waits honestly only where no browser can launch
    # (waiting-for-user, not live). Either way nothing was submitted.
    browser = client.get(f"/api/v1/agent/browser/{res['browserRunId']}", headers=HEADERS)
    assert browser.status_code == 200, browser.text
    snap = browser.json()
    assert snap["status"] in ("ready-to-submit", "waiting-for-user")
    # Milestone-QA HIGH fix: a live browser is not a filled form —
    # example.com loads but has no application form inputs, so the
    # honest status is waiting-for-user while live, never a false
    # ready-to-submit. When waiting, the reply must say so honestly.
    if snap["status"] == "waiting-for-user":
        assert "the form wasn't filled" in res["reply"]
        assert "Ready to submit" not in res["reply"]
        assert "filled the application form" not in res["reply"]
    assert not any("not allowlisted" in (s["detail"] or "") for s in snap["steps"])


def test_chat_requires_auth(client):
    assert client.post("/api/v1/agent/chat", json={"message": "Find jobs"}).status_code == 401


def test_browser_pause_resume_takeover_handback_audit_logged(client, db, user):
    job = make_job(db)
    make_master_resume(db, user)
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    assert run_id

    r = client.post(f"/api/v1/agent/browser/{run_id}/pause", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "paused"
    assert r.json()["paused"] is True
    # Illegal transition: pausing twice is a 409.
    assert client.post(f"/api/v1/agent/browser/{run_id}/pause", headers=HEADERS).status_code == 409

    r = client.post(f"/api/v1/agent/browser/{run_id}/resume", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["paused"] is False

    r = client.post(f"/api/v1/agent/browser/{run_id}/take-over", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "user-control"
    assert r.json()["control"] == "user"
    # User driving while in control of a non-live session records the step.
    r = client.post(f"/api/v1/agent/browser/{run_id}/navigate",
                    json={"url": "https://seek.com.au/job/123"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["currentUrl"] == "https://seek.com.au/job/123"

    r = client.post(f"/api/v1/agent/browser/{run_id}/hand-back", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["control"] == "agent"
    # Handing back twice is a 409.
    assert client.post(f"/api/v1/agent/browser/{run_id}/hand-back", headers=HEADERS).status_code == 409

    audit = client.get("/api/v1/audit-log", headers=HEADERS).json()
    actions = {e["action"] for e in audit["items"]}
    assert {"browser.pause", "browser.resume", "browser.take-over",
            "browser.hand-back", "browser.user_navigate"} <= actions


def test_browser_user_drive_requires_takeover(client, db, user):
    job = make_job(db)
    make_master_resume(db, user)
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    # Agent still controls the browser: user driving is a 409.
    r = client.post(f"/api/v1/agent/browser/{run_id}/navigate",
                    json={"url": "https://seek.com.au/job/123"}, headers=HEADERS)
    assert r.status_code == 409
    # Unknown session is a 404.
    assert client.get("/api/v1/agent/browser/00000000-0000-0000-0000-000000000000",
                      headers=HEADERS).status_code == 404


def test_browser_worker_no_submit_path_and_no_origin_restriction(monkeypatch):
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "..",
                                    "services", "browser-worker", "src"))
    import worker
    # No origin restriction (owner decision 2026-12-01): the worker may
    # navigate to ANY job/employer site — LinkedIn, Greenhouse, any
    # other host. Only a malformed URL is refused, never a host.
    assert not hasattr(worker, "ALLOWED_ORIGINS"), "origin allowlist was removed 2026-12-01"
    run = worker.BrowserRun(user_id="u1")  # dry-run: no browser launched
    assert run.dry_run is True
    for url in ("https://www.linkedin.com/jobs/view/123",
                "https://job-boards.greenhouse.io/gitlab/jobs/8806017002",
                "https://evil.example.com/job/1"):
        run.navigate(url)  # must not raise PermissionError for any host
    assert [a["action"] for a in run.actions].count("navigate") == 3
    with pytest.raises(PermissionError, match="no host"):
        run.navigate("https:///no-host")
    with pytest.raises(PermissionError, match="unsupported scheme"):
        run.navigate("ftp://example.com/job/1")

    session = worker.BrowserSession(user_id="u1")
    try:
        assert not hasattr(session, "submit"), "worker must not have a submit method"
        with pytest.raises(ValueError, match="submit"):
            session.click("button[type=submit]")
        with pytest.raises(ValueError, match="submit"):
            session.click("input[type=submit]")
        # A live session navigating to a formerly-blocked host is not
        # refused on origin grounds: with no launchable browser here it
        # degrades honestly to waiting-for-user (navigate step logged).
        monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", "/nonexistent/cios-chromium")
        snap = session.navigate("https://evil.example.com/job/1")
        assert snap["status"] == "waiting-for-user"
        assert any(s["action"] == "navigate" for s in session.steps)
        with pytest.raises(worker.NeedsUserTakeover):
            session.check_captcha("Please complete the captcha to continue")
        # Pause / take-over / hand-back transitions on the session itself.
        session.pause()
        assert session.status == "paused"
        with pytest.raises(worker.BrowserPaused):
            session.navigate("https://seek.com.au/job/1")
        session.resume()
        session.take_over()
        assert session.status == "user-control"
        session.hand_back()
        assert session.control == "agent"
    finally:
        session.close()


def test_agent_intent_parser_never_plans_a_submit():
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "..",
                                    "services", "agent-worker", "src"))
    import tools
    assert tools.parse_intent("Find Python jobs in Perth")["intent"] == "find_jobs"
    assert tools.parse_intent("Show my applications")["intent"] == "show_applications"
    assert tools.parse_intent("Tailor my resume")["intent"] == "tailor_resume"
    for message in ("Find jobs", "Apply to job", "Tailor my resume", "Show my applications",
                    "What is my skills gap?", "Prepare me for an interview"):
        planned = [c["tool"] for c in tools.plan(message)]
        assert "submit_application" not in planned
        assert "submit" not in " ".join(planned)


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_chat_apply_opens_live_browser_and_stops_before_submit(client, db, user, form_server, monkeypatch):
    """Full path through the API: chat 'Apply to job' → prepared
    application in the CRM + a live browser session that filled the
    test form, screenshotted it, and stopped at ready-to-submit."""
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    job = make_job(db, url=f"{form_server}/apply")
    make_master_resume(db, user)
    res = _chat(client, f"Apply to job {job.id}")
    assert "apply_to_job" in res["actionsTaken"]
    assert "browser_open_job" in res["actionsTaken"]
    assert res["browserRunId"]
    from src.models.models import Application
    app = db.query(Application).filter(Application.user_id == user.id, Application.job_id == job.id).first()
    assert app is not None and app.applied_at is None
    browser = client.get(f"/api/v1/agent/browser/{res['browserRunId']}", headers=HEADERS)
    assert browser.status_code == 200, browser.text
    snap = browser.json()
    assert snap["status"] == "ready-to-submit", snap
    assert snap["live"] is True
    assert snap["latestScreenshot"] is not None
    assert snap["latestScreenshot"].startswith("data:image/png;base64,")
    actions = [s["action"] for s in snap["steps"]]
    assert "navigate" in actions and "fill" in actions and "ready-to-submit" in actions
    assert not any(s["action"] == "submit" for s in snap["steps"])
    assert not any(s["action"] == "click" and "submit" in s["detail"] for s in snap["steps"])
    # The user can now press Submit himself; the agent never did.
    submitted = client.post(f"/api/v1/applications/{app.id}/submit", headers=HEADERS)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "applied"


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_browser_session_live_fills_test_form_and_stops_before_submit(form_server, monkeypatch):
    """Real Chromium, real page, real form fill — against a local test
    form only (no origin restriction since 2026-12-01). Asserts the form was filled,
    screenshotted, marked ready-to-submit, and NOT submitted."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "..",
                                    "services", "browser-worker", "src"))
    import worker
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    session = worker.BrowserSession(user_id="u1", job_title="Test Software Engineer")
    try:
        session.start(f"{form_server}/apply", job_title="Test Software Engineer")
        assert session.live is True, session.live_error
        assert session.status == "opening-job"
        session.fill_form({"fullName": "Test User", "email": "test@example.com",
                           "phone": "0400000000", "location": "Perth, WA"})
        assert session.status == "filling-form"
        # Values really are in the page (not just logged).
        assert session._page.input_value('input[name="fullName"]') == "Test User"
        assert session._page.input_value('input[name="email"]') == "test@example.com"
        session.mark_ready_to_submit()
        assert session.status == "ready-to-submit"
        snap = session.to_dict()
        assert snap["latestScreenshot"] is not None
        assert snap["latestScreenshot"].startswith("data:image/png;base64,")
        png = base64.b64decode(snap["latestScreenshot"].split(",", 1)[1])
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        # The form was NOT submitted: no submit control was ever clicked.
        assert session._page.evaluate("window.__submitted") is False
        assert not any(s["action"] == "click" and "submit" in s["detail"]
                       for s in session.steps)
    finally:
        session.close()


# -- resume upload ------------------------------------------------------
# The worker attaches the resume file (Playwright set_input_files) to a
# file input on the job page. Resume contents and filenames are never
# logged; a missing file input / file / live browser is an honest
# failure (upload-error step + screenshot, waiting-for-user). The
# worker still has no submit path and click() still refuses submits.

def test_upload_resume_missing_file_is_honest_failure(tmp_path):
    worker = _load_worker()
    session = worker.BrowserSession(user_id="u1")
    try:
        assert not hasattr(session, "submit"), "worker must not have a submit method"
        with pytest.raises(FileNotFoundError):
            session.upload_resume(str(tmp_path / "does-not-exist.txt"))
        assert session.status == "waiting-for-user"
        assert any(s["action"] == "upload-error" for s in session.steps)
        assert session._screenshot_count >= 1  # screenshot after the attempt
        assert not any("does-not-exist" in s["detail"] for s in session.steps)
    finally:
        session.close()


def test_upload_resume_without_live_browser_is_honest_failure_and_redacts(tmp_path):
    worker = _load_worker()
    resume_file, sentinel = _sentinel_resume_file(tmp_path)
    session = worker.BrowserSession(user_id="u1")
    try:
        with pytest.raises(worker.BrowserNotLive):
            session.upload_resume(str(resume_file))
        assert session.status == "waiting-for-user"
        assert any(s["action"] == "upload-error" for s in session.steps)
        blob = " ".join(s["detail"] for s in session.steps)
        assert sentinel not in blob
        assert "resume.txt" not in blob  # filename is never logged either
        assert session._screenshot_count >= 1
    finally:
        session.close()


def test_upload_resume_still_refuses_submit_controls():
    worker = _load_worker()
    session = worker.BrowserSession(user_id="u1")
    try:
        assert not hasattr(session, "submit")
        with pytest.raises(ValueError, match="submit"):
            session.click("button[type=submit]")
        with pytest.raises(ValueError, match="submit"):
            session.click("input[type=submit]")
    finally:
        session.close()


def test_browser_upload_resume_requires_a_stored_resume(client, db, user):
    from src.models.models import Resume
    job = make_job(db)
    make_master_resume(db, user)
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    assert run_id
    # The resume the session was opened with is deleted before upload.
    db.query(Resume).filter(Resume.user_id == user.id).delete()
    db.commit()
    _take_over(client, run_id)
    r = client.post(f"/api/v1/agent/browser/{run_id}/upload-resume", json={}, headers=HEADERS)
    assert r.status_code == 404, r.text
    assert "No resume" in r.text


def test_browser_upload_resume_degraded_browser_fails_honestly_and_redacts(client, db, user):
    from src.models.models import Resume
    job = make_job(db)
    sentinel = "RESUME-SENTINEL-CONTENT-9f3a7"
    resume = Resume(id=str(uuid.uuid4()), user_id=user.id, kind="master", version=1,
                    approved=True,
                    content={"name": "Test User", "skills": [sentinel, "python"],
                             "experience": [{"role": "Software Engineer", "company": "Acme"}]})
    db.add(resume)
    db.commit()
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    _take_over(client, run_id)
    r = client.post(f"/api/v1/agent/browser/{run_id}/upload-resume", json={}, headers=HEADERS)
    assert r.status_code == 409, r.text  # no live browser in this environment
    assert sentinel not in r.text
    assert "Test User" not in r.text  # resume contents never leak into the response
    snap = client.get(f"/api/v1/agent/browser/{run_id}", headers=HEADERS).json()
    assert snap["status"] == "waiting-for-user"
    assert any(s["action"] == "upload-error" for s in snap["steps"])
    assert sentinel not in str(snap["steps"])


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_browser_session_live_uploads_resume_and_stops_before_submit(
        upload_form_server, monkeypatch, tmp_path):
    """Real Chromium, local test page only: the resume file is really
    attached to the file input, the step is logged + screenshotted
    with no resume content in the log, and the form is NOT submitted."""
    worker = _load_worker()
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    resume_file, sentinel = _sentinel_resume_file(tmp_path)
    session = worker.BrowserSession(user_id="u1", job_title="Test Software Engineer")
    try:
        session.start(f"{upload_form_server}/apply", job_title="Test Software Engineer")
        assert session.live is True, session.live_error
        session.upload_resume(str(resume_file))
        assert session.status == "filling-form"
        assert session._page.evaluate(
            "document.querySelector('input[type=file]').files.length") == 1
        assert session._page.evaluate(
            "document.querySelector('input[type=file]').files[0].name") == "resume.txt"
        assert any(s["action"] == "upload-resume" for s in session.steps)
        blob = " ".join(s["detail"] for s in session.steps)
        assert sentinel not in blob
        assert "resume.txt" not in blob
        snap = session.to_dict()
        assert snap["latestScreenshot"] is not None
        assert snap["latestScreenshot"].startswith("data:image/png;base64,")
        session.mark_ready_to_submit()
        assert session.status == "ready-to-submit"
        assert session._page.evaluate("window.__submitted") is False
        assert not any(s["action"] == "click" and "submit" in s["detail"]
                       for s in session.steps)
    finally:
        session.close()


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_browser_session_live_upload_missing_file_input_fails_honestly(
        form_server, monkeypatch, tmp_path):
    """The plain test form has no file input: the upload step must fail
    honestly (ValueError, upload-error step + screenshot,
    waiting-for-user) instead of claiming success."""
    worker = _load_worker()
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    resume_file, sentinel = _sentinel_resume_file(tmp_path)
    session = worker.BrowserSession(user_id="u1", job_title="Test Software Engineer")
    try:
        session.start(f"{form_server}/apply", job_title="Test Software Engineer")
        assert session.live is True, session.live_error
        before = session._screenshot_count
        with pytest.raises(ValueError, match="No resume file input"):
            session.upload_resume(str(resume_file))
        assert session.status == "waiting-for-user"
        assert any(s["action"] == "upload-error" for s in session.steps)
        assert session._screenshot_count > before  # screenshot after the attempt
        blob = " ".join(s["detail"] for s in session.steps)
        assert sentinel not in blob
        assert session._page.evaluate("window.__submitted") is False
    finally:
        session.close()


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_upload_resume_via_api_live(client, db, user, upload_form_server, monkeypatch):
    """Full path through the API: chat 'Apply to job' on the local
    upload form → take over → POST upload-resume attaches the stored
    master resume, logs the step, screenshots, and never submits."""
    from src.models.models import Resume
    from src.plugins.agent import browser_store
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    job = make_job(db, url=f"{upload_form_server}/apply")
    sentinel = "RESUME-SENTINEL-CONTENT-9f3a7"
    resume = Resume(id=str(uuid.uuid4()), user_id=user.id, kind="master", version=1,
                    approved=True,
                    content={"name": "Test User", "skills": [sentinel, "python"],
                             "experience": [{"role": "Software Engineer", "company": "Acme"}]})
    db.add(resume)
    db.commit()
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    assert client.get(f"/api/v1/agent/browser/{run_id}", headers=HEADERS).json()["status"] == "ready-to-submit"
    _take_over(client, run_id)
    r = client.post(f"/api/v1/agent/browser/{run_id}/upload-resume", json={}, headers=HEADERS)
    assert r.status_code == 200, r.text
    snap = r.json()
    assert any(s["action"] == "upload-resume" for s in snap["steps"])
    assert snap["latestScreenshot"] is not None
    assert sentinel not in r.text
    assert "Test User" not in r.text
    session = browser_store.get(run_id)
    assert session._page.evaluate(
        "document.querySelector('input[type=file]').files.length") == 1
    assert session._page.evaluate("window.__submitted") is False
    audit = client.get("/api/v1/audit-log", headers=HEADERS).json()
    entries = [e for e in audit["items"] if e["action"] == "browser.user_upload-resume"]
    assert len(entries) == 1
    assert sentinel not in str(entries)
    assert entries[0].get("details", {}).get("resume_id") == resume.id
    # End the session: closes the browser and deletes the materialised
    # resume temp file (no leak from an abandoned session).
    browser_store.close_session(run_id)
    assert browser_store.resume_files(run_id) == []


# -- milestone-QA fixes ----------------------------------------------------
# HIGH: the materialised resume temp file used to be deleted in the
# upload endpoint's finally-block, right after set_input_files — but
# Chromium only reads the file's bytes at submit time, so Submit then
# failed with ERR_FILE_NOT_FOUND and no POST ever reached the server.
# The file must stay alive until the session ends / the user submits.
# MEDIUM: a Playwright launch failure used to leak the raw error (box
# drawing, .cache/ms-playwright path, "playwright install") into the
# user-facing chat reply. The reply must be plain words; the full
# error stays in the server-side step log only.

@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_upload_resume_via_api_then_user_submit_reaches_server(
        client, db, user, submit_form_server, monkeypatch):
    """Regression (HIGH): upload via the API, then the user presses
    Submit in their own browser — the multipart POST must reach the
    local test server carrying the resume bytes. Previously the temp
    file was deleted right after set_input_files, so Submit failed
    with ERR_FILE_NOT_FOUND and no POST ever arrived."""
    from src.models.models import Resume
    from src.plugins.agent import browser_store
    base_url, server = submit_form_server
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    job = make_job(db, url=f"{base_url}/apply")
    sentinel = "RESUME-SENTINEL-CONTENT-9f3a7"
    resume = Resume(id=str(uuid.uuid4()), user_id=user.id, kind="master", version=1,
                    approved=True,
                    content={"name": "Test User", "skills": [sentinel, "python"],
                             "experience": [{"role": "Software Engineer", "company": "Acme"}]})
    db.add(resume)
    db.commit()
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    assert client.get(f"/api/v1/agent/browser/{run_id}", headers=HEADERS).json()["status"] == "ready-to-submit"
    _take_over(client, run_id)
    try:
        r = client.post(f"/api/v1/agent/browser/{run_id}/upload-resume", json={}, headers=HEADERS)
        assert r.status_code == 200, r.text
        assert any(s["action"] == "upload-resume" for s in r.json()["steps"])
        # The materialised temp file must STILL exist after the upload
        # endpoint returns — Chromium reads it at submit time.
        temp_files = browser_store.resume_files(run_id)
        assert len(temp_files) == 1, temp_files
        assert os.path.isfile(temp_files[0])
        # The user presses Submit in their own browser (user clicks may
        # use submit controls; the agent never does).
        r = client.post(f"/api/v1/agent/browser/{run_id}/click",
                        json={"selector": "button[type=submit]"}, headers=HEADERS)
        assert r.status_code == 200, r.text
        for _ in range(100):
            if server.received:
                break
            time.sleep(0.1)
        assert server.received, "no POST reached the local test server after Submit"
        path, body = server.received[0]
        assert path == "/submitted"
        assert sentinel.encode() in body  # resume bytes read at submit time
        assert b"multipart/form-data" in body or b"filename=" in body
        assert sentinel not in r.text  # resume contents never leak into the response
    finally:
        # Closing the session deletes the temp file — no leak.
        r = client.post(f"/api/v1/agent/browser/{run_id}/close", headers=HEADERS)
        assert r.status_code == 200, r.text
    assert not os.path.exists(temp_files[0])
    assert browser_store.get(run_id) is None


def test_browser_close_unknown_session_is_404(client):
    assert client.post("/api/v1/agent/browser/00000000-0000-0000-0000-000000000000/close",
                       headers=HEADERS).status_code == 404


def test_user_submit_closes_browser_session_and_deletes_temp_resume(client, db, user, tmp_path):
    """Submit wiring (spec §20): POST /api/v1/applications/{id}/submit
    closes the browser session for that application's job, so an
    uploaded temp resume file is deleted at submit time instead of
    living until the 24h stale-file sweep. Sessions for other jobs
    are untouched."""
    from types import SimpleNamespace

    from src.plugins.agent import browser_store

    make_master_resume(db, user, approved=True)
    job = make_job(db)
    other_job = make_job(db)
    # Prepare in Review mode (user reviews, then presses Submit himself).
    r = client.post(f"/api/v1/jobs/{job.id}/apply", json={"mode": "review"},
                    headers={**HEADERS, "Idempotency-Key": "submit-close-1"})
    assert r.status_code == 201, r.text
    app_id = r.json()["id"]

    closed: list[str] = []

    def _fake_session(run_id, job_id):
        return SimpleNamespace(
            run_id=run_id, user_id=user.id, job_id=job_id, status="ready-to-submit",
            close=lambda: closed.append(run_id))

    run_id = str(uuid.uuid4())
    browser_store.register(_fake_session(run_id, job.id))
    other_run_id = str(uuid.uuid4())
    browser_store.register(_fake_session(other_run_id, other_job.id))
    try:
        temp_file = tmp_path / "cios-resume-submit-close.txt"
        temp_file.write_text("Test User resume")
        browser_store.register_resume_file(run_id, str(temp_file))
        assert os.path.isfile(temp_file)

        r = client.post(f"/api/v1/applications/{app_id}/submit", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "applied"

        # The submitted job's session is closed and its temp file gone.
        assert browser_store.get(run_id) is None
        assert run_id in closed
        assert not os.path.exists(temp_file)
        assert browser_store.resume_files(run_id) == []
        # A session for another job is untouched.
        assert browser_store.get(other_run_id) is not None
        assert other_run_id not in closed
    finally:
        browser_store.close_session(run_id)
        browser_store.close_session(other_run_id)


def test_close_sessions_for_job_is_noop_without_session():
    """browser_store.close_sessions_for_job with no live session for the
    job returns 0 and never raises — submit must not fail for it."""
    from src.plugins.agent import browser_store

    assert browser_store.close_sessions_for_job("no-such-user", "no-such-job") == 0
    assert browser_store.close_sessions_for_job("no-such-user", None) == 0


# Canned copy of the real Playwright launch error (missing headless-shell
# binary): box-drawing frame, a .cache/ms-playwright path, and a
# "playwright install" instruction. Must never reach a user-facing reply.
CANNED_PLAYWRIGHT_LAUNCH_ERROR = (
    "Chromium could not be launched: Error: BrowserType.launch: Executable doesn't exist at "
    "/home/test/.cache/ms-playwright/chromium_headless_shell-1148/chrome-linux/headless_shell\n"
    "╔════════════════════════════════════════════════════════════╗\n"
    "║ Looks like Playwright was just installed or updated.       ║\n"
    "║ Please run the following command to download new browsers: ║\n"
    "║                                                            ║\n"
    "║     playwright install                                     ║\n"
    "║                                                            ║\n"
    "║ <3 Playwright Team                                         ║\n"
    "╚════════════════════════════════════════════════════════════╝")


class _FailingLaunchSession:
    """Minimal BrowserSession stand-in whose launch always fails with
    the canned Playwright error, the way a missing browser binary does."""

    def __init__(self, *, user_id, run_id=None, job_id=None, job_title="",
                 application_id=None, dry_run=None):
        self.run_id = run_id or str(uuid.uuid4())
        self.user_id = user_id
        self.job_id = job_id
        self.job_title = job_title
        self.application_id = application_id
        self.status = "idle"
        self.control = "agent"
        self.paused = False
        self.current_url = ""
        self.live = False
        self.live_error = CANNED_PLAYWRIGHT_LAUNCH_ERROR
        self.steps = []
        self.waiting_reason = None

    def set_control_reader(self, reader=None):
        """Mirrors the real worker's external control-flag reader."""
        self._control_reader = reader

    def start(self, url, *, job_title=""):
        self.current_url = url
        self.status = "waiting-for-user"
        return {"status": self.status}

    def mark_waiting_for_user(self, reason):
        self.waiting_reason = reason
        self.status = "waiting-for-user"
        self.steps.append({"seq": len(self.steps) + 1, "at": "", "action": "waiting-for-user",
                           "url": self.current_url, "detail": reason, "screenshotId": None})
        return {"status": self.status}

    def close(self):
        pass


def test_chat_browser_launch_failure_reply_is_sanitised(db, user, monkeypatch):
    """Regression (MEDIUM): when the browser can't launch, the
    user-facing reply must be plain words — no stack trace, no
    .cache/ms-playwright path, no 'playwright install' instruction —
    while the full technical error stays in the server-side step log."""
    import types

    from src.plugins.agent import browser_store
    from src.plugins.agent.runner import AgentToolContext
    _job = make_job(db)
    make_master_resume(db, user)
    ctx = AgentToolContext(db, user)
    fake_session = None

    class _FakeBrowserModule(types.SimpleNamespace):
        pass

    def _make_session(**kwargs):
        nonlocal fake_session
        fake_session = _FailingLaunchSession(**kwargs)
        return fake_session

    ctx._browser = types.SimpleNamespace(BrowserSession=_make_session)
    try:
        result = ctx.browser_open_job_tool({}, {})
    finally:
        if fake_session is not None:
            browser_store.remove(fake_session.run_id)
    assert fake_session is not None
    reply = result["reply"]
    assert "browser couldn't start" in reply.lower()
    for banned in (".cache/ms-playwright", "playwright install", "Executable doesn't exist",
                   "chromium_headless_shell", "╔", "║", "╚", "═", "/home/test"):
        assert banned not in reply, f"leaked into reply: {banned!r}"
    # The step log is user-facing too: the waiting-for-user step must
    # carry the plain message, never the raw Playwright error.
    assert fake_session.waiting_reason == "Browser couldn't start — take over to continue."
    assert not any(".cache/ms-playwright" in s["detail"] for s in fake_session.steps)
    assert not any("playwright install" in s["detail"] for s in fake_session.steps)
    # The full technical error is kept for debugging — on the session's
    # live_error attribute (server-side only), not in the step log.
    assert fake_session.live_error == CANNED_PLAYWRIGHT_LAUNCH_ERROR


def test_chat_browser_launch_failure_reply_sanitised_live(
        client, db, user, form_server, monkeypatch):
    """Live launch failure (bogus Chromium path): the chat reply from
    the real runner must stay plain, the session must wait for the
    user honestly, and the full error must be in the step log."""
    from src.plugins.agent import browser_store
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", "/nonexistent/cios-chromium")
    job = make_job(db, url=f"{form_server}/apply")
    make_master_resume(db, user)
    try:
        res = _chat(client, f"Apply to job {job.id}")
        assert "browser couldn't start" in res["reply"].lower(), res["reply"]
        for banned in ("/nonexistent/cios-chromium", "Executable doesn't exist",
                       "playwright install", ".cache/ms-playwright", "╔", "║"):
            assert banned not in res["reply"], f"leaked into reply: {banned!r}"
        browser = client.get(f"/api/v1/agent/browser/{res['browserRunId']}", headers=HEADERS)
        assert browser.status_code == 200, browser.text
        snap = browser.json()
        assert snap["status"] == "waiting-for-user"
        assert snap["live"] is False
        # The served step log is user-facing: plain words only — no
        # bogus path, no box frame, no install instruction anywhere.
        details = [s["detail"] for s in snap["steps"]]
        assert any(d == "Browser couldn't start — take over to continue." for d in details)
        for banned in ("/nonexistent/cios-chromium", "Executable doesn't exist",
                       "playwright install", ".cache/ms-playwright", "╔", "║", "╚", "═"):
            assert not any(banned in d for d in details), f"leaked into step log: {banned!r}"
        # No internal ids in any served step detail either.
        assert not any("run_id=" in d or "screenshot_id=" in d for d in details)
        # Full technical error kept server-side only: on the live
        # session object (live_error), never in the served steps.
        session = browser_store.latest_for_user(user.id)
        assert session is not None and "cios-chromium" in (session.live_error or "")
    finally:
        latest = browser_store.latest_for_user(user.id)
        if latest is not None:
            browser_store.remove(latest.run_id)


# -- milestone-QA fix: step log must not leak raw errors or ids --------
# The Assistant panel ("Recent browser steps") and the full-screen
# Browser Automation step log used to render step.detail verbatim, so
# a failed launch showed the full Playwright error (filesystem path,
# box-drawing frame, "playwright install") and steps showed
# "run_id=<uuid>" / "screenshot_id=<uuid>". Both are redacted before
# they reach the user; the raw detail stays server-side only.

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def test_sanitise_step_detail_redacts_launch_error_and_ids():
    from src.plugins.agent.runner import sanitise_step_detail
    # Exact raw error QA quoted from the live panel.
    assert sanitise_step_detail(CANNED_PLAYWRIGHT_LAUNCH_ERROR) == (
        "Browser couldn't start — take over to continue.")
    assert sanitise_step_detail(
        "Session started — run_id=a7063965-9530-4fdc-9954-272f183036b8") == "Session started"
    assert sanitise_step_detail(
        "Screenshot — screenshot_id=05452742-1111-2222-3333-444455556666") == "Screenshot"
    assert sanitise_step_detail(
        "trace_id=a7063965-9530-4fdc-9954-272f183036b8 failed") == "failed"
    assert sanitise_step_detail(
        "screenshot_id=05452742-1111-2222-3333-444455556666 live=false "
        "(no browser in this environment)") == "live=false (no browser in this environment)"
    # Bare UUIDs anywhere in the text are redacted.
    assert not _UUID_RE.search(sanitise_step_detail(
        "error a7063965-9530-4fdc-9954-272f183036b8 here"))
    # Plain detail passes through unchanged.
    assert sanitise_step_detail("Form filled — stopped before Submit.") == (
        "Form filled — stopped before Submit.")
    assert sanitise_step_detail("") == ""
    assert sanitise_step_detail(None) == ""


def test_sanitise_step_detail_redacts_a_windows_absolute_path():
    """Review finding 3: the POSIX path pattern cannot match C:\\..., and
    the SSE error frame is the first place a raw exception message is
    user-facing."""
    from src.plugins.agent.runner import sanitise_step_detail

    detail = sanitise_step_detail(
        "[Errno 2] No such file or directory: "
        "'C:\\Users\\alice\\AppData\\Local\\CIOS\\artifacts\\resume-7f3a.pdf'")
    assert "AppData" not in detail
    assert "alice" not in detail
    assert "[REDACTED:path]" in detail


def test_browser_steps_served_without_internal_ids(client, db, user):
    """Regression: every step detail served by the browser endpoints
    must be free of UUIDs and run_id=/screenshot_id=/trace_id= — the
    worker writes those into the session, the API must not serve them."""
    from src.plugins.agent import browser_store

    job = make_job(db)
    make_master_resume(db, user)
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    assert run_id
    try:
        snap = client.get(f"/api/v1/agent/browser/{run_id}", headers=HEADERS).json()
        assert snap["steps"], "expected the session-started step at least"
        for step in snap["steps"]:
            detail = step["detail"] or ""
            assert not _UUID_RE.search(detail), f"UUID leaked in step {step['action']!r}: {detail!r}"
            for banned in ("run_id=", "screenshot_id=", "trace_id="):
                assert banned not in detail, f"{banned} leaked in step {step['action']!r}"
        # The session-started step still renders (label "Session started"),
        # but its detail was only "run_id=<uuid>" — now redacted to empty.
        assert any(s["action"] == "session-started" and s["detail"] == ""
                   for s in snap["steps"])
    finally:
        # The chat above registered a live session in the process-global
        # browser store; close it so no later test observes a stale
        # session for this user (this test used to be the leak that made
        # test_browser_latest_is_honest_when_no_live_session fail).
        browser_store.close_session(run_id)


def test_agent_runner_failed_step_error_is_sanitised():
    """Regression (graph.py write time): a tool raising with the raw
    Playwright error / a UUID must land in the step log sanitised."""
    from src.plugins.agent.service_loader import load_agent_worker
    graph, _tools = load_agent_worker()

    def _boom(params, context):
        raise RuntimeError(CANNED_PLAYWRIGHT_LAUNCH_ERROR)

    result = graph.AgentRunner({"search_jobs": _boom}).run("Find jobs", user_id="u1")
    assert result["status"] == "failed"
    error = result["steps"][0]["output_summary"]["error"]
    assert error == "Browser couldn't start — take over to continue."
    assert ".cache/ms-playwright" not in error and "playwright install" not in error

    def _boom_ids(params, context):
        raise RuntimeError("failed for run_id=a7063965-9530-4fdc-9954-272f183036b8")

    result = graph.AgentRunner({"search_jobs": _boom_ids}).run("Find jobs", user_id="u1")
    error = result["steps"][0]["output_summary"]["error"]
    assert not _UUID_RE.search(error) and "run_id=" not in error


def test_agent_runner_failed_step_reply_never_names_the_exception_class():
    """Regression (MEDIUM, re-QA): a failed tool step must render plain
    words in the user-facing reply — no exception class name
    ("HTTPException", "RuntimeError"), no "Error:" prefix, no status
    code, no tool slug. The step log keeps the sanitised technical
    message (no class name either)."""
    from fastapi import HTTPException

    from src.plugins.agent.service_loader import load_agent_worker
    graph, _tools = load_agent_worker()

    def _duplicate(params, context):
        raise HTTPException(status_code=409, detail="Application already exists for this job")

    # The QA repro: applying to a job that already has a prepared
    # application returns 409 DUPLICATE_APPLICATION.
    result = graph.AgentRunner({"apply_to_job": _duplicate}).run(
        f"Apply to job {uuid.uuid4()}", user_id="u1")
    assert result["status"] == "failed"
    assert "already exists" in result["reply"]
    assert "Open it in Applications" in result["reply"]
    for banned in ("HTTPException", "Exception", "Error:", "409", "apply_to_job failed"):
        assert banned not in result["reply"], f"leaked into reply: {banned!r}"
    failed = [s for s in result["steps"] if s["tool_name"] == "apply_to_job"]
    assert len(failed) == 1 and failed[0]["status"] == "failed"
    assert failed[0]["output_summary"]["error"] == "Application already exists for this job"

    def _boom(params, context):
        raise RuntimeError("boom")

    result = graph.AgentRunner({"search_jobs": _boom}).run("Find jobs", user_id="u1")
    assert result["status"] == "failed"
    assert "Agent paused" in result["reply"] and "no application was sent" in result["reply"]
    for banned in ("RuntimeError", "Exception", "Error:", "search_jobs failed"):
        assert banned not in result["reply"], f"leaked into reply: {banned!r}"
    assert result["steps"][0]["output_summary"]["error"] == "boom"


def test_chat_apply_duplicate_points_at_existing_application(client, db, user):
    """Regression (MEDIUM, re-QA, live path): applying twice to the same
    job must not fail with "apply_to_job failed: HTTPException" — the
    second reply points at the existing application in plain words, no
    second application is created, and nothing is sent."""
    from src.models.models import Application
    job = make_job(db, title="E2E Flow Software Engineer 01")
    make_master_resume(db, user)
    first = _chat(client, f"Apply to job {job.id}")
    assert "apply_to_job" in first["actionsTaken"]
    app = db.query(Application).filter(Application.user_id == user.id,
                                       Application.job_id == job.id).first()
    assert app is not None

    second = _chat(client, f"Apply to job {job.id}")
    assert "already exists" in second["reply"]
    assert "Open it in Applications" in second["reply"]
    for banned in ("HTTPException", "Exception", "Error:", "409", "failed:"):
        assert banned not in second["reply"], f"leaked into reply: {banned!r}"
    # The duplicate is handled, not a failed run — and the run still
    # reaches the browser step for the existing application.
    run = client.get(f"/api/v1/agent/runs/{second['runId']}", headers=HEADERS)
    assert run.status_code == 200, run.text
    assert run.json()["status"] == "succeeded"
    assert "browser_open_job" in second["actionsTaken"]
    apps = db.query(Application).filter(Application.user_id == user.id,
                                        Application.job_id == job.id).all()
    assert len(apps) == 1 and apps[0].id == app.id
    assert apps[0].applied_at is None  # NO-SUBMIT: nothing was sent
    assert any(c.get("applicationId") == app.id for c in second["cards"])


def test_browser_launch_failure_reply_has_no_capitalised_the_after_but(db, user, monkeypatch):
    """Regression (LOW, re-QA): the launch-failure reply used to read
    "I prepared the application, but The browser couldn't start here"
    — the sanitised sentence was embedded after "but " with its capital
    intact. Mid-sentence it must read "but the browser couldn't start
    here"."""
    import types

    from src.plugins.agent import browser_store
    from src.plugins.agent.runner import AgentToolContext
    _job = make_job(db)
    make_master_resume(db, user)
    ctx = AgentToolContext(db, user)
    fake_session = None

    def _make_session(**kwargs):
        nonlocal fake_session
        fake_session = _FailingLaunchSession(**kwargs)
        return fake_session

    ctx._browser = types.SimpleNamespace(BrowserSession=_make_session)
    try:
        result = ctx.browser_open_job_tool({}, {})
    finally:
        if fake_session is not None:
            browser_store.remove(fake_session.run_id)
    assert fake_session is not None
    assert "but the browser couldn't start here" in result["reply"]
    assert "but The browser" not in result["reply"]


def test_agent_run_steps_error_sanitised_on_read(client, db, user):
    """Regression (router read time): even a raw error already persisted
    in AgentLog must be sanitised when GET /agent/runs serves it."""
    from src.models.models import AgentLog, AgentRun
    run_id = str(uuid.uuid4())
    db.add(AgentRun(id=run_id, user_id=user.id, trace_id=str(uuid.uuid4()),
                    kind="chat", status="failed", prompt_version="chat-system-v1"))
    db.add(AgentLog(id=str(uuid.uuid4()), run_id=run_id, trace_id=str(uuid.uuid4()),
                    step=1, tool_name="browser_open_job", input_summary={"params": []},
                    output_summary={"error": CANNED_PLAYWRIGHT_LAUNCH_ERROR}))
    db.add(AgentLog(id=str(uuid.uuid4()), run_id=run_id, trace_id=str(uuid.uuid4()),
                    step=2, tool_name="search_jobs", input_summary={"params": []},
                    output_summary={"error": "failed run_id=a7063965-9530-4fdc-9954-272f183036b8"}))
    db.commit()
    r = client.get(f"/api/v1/agent/runs/{run_id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    steps = r.json()["steps"]
    assert steps[0]["outputSummary"]["error"] == "Browser couldn't start — take over to continue."
    assert not _UUID_RE.search(steps[1]["outputSummary"]["error"])
    assert "run_id=" not in steps[1]["outputSummary"]["error"]
    assert ".cache/ms-playwright" not in r.text and "playwright install" not in r.text


# -- milestone-QA fix: "Ready to submit" must be earned -----------------
# HIGH: browser_open_job_tool used to reply "Opened ... and filled the
# application form" whenever the session was live — even when the page
# never loaded (navigation-error: tunnel failure) and every field was
# fill-skipped, so the chat reply, panel status and full-screen header
# all claimed "Ready to submit — Form filled" above a blank viewport.
# Now the reply/status follow the step log: navigation failed OR zero
# fields filled → waiting-for-user + honest copy, never "Ready to
# submit". Only a loaded page with >= 1 filled field may claim it.
# MEDIUM: the raw Page.goto navigation error (exact QA quote below)
# used to render verbatim in the step log, clipped at the panel edge.
# It now collapses to plain words at every sanitiser layer.

# Exact navigation error QA quoted from the full-screen step log.
QA_NAVIGATION_ERROR = (
    "Error: Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at "
    "https://www.linkedin.com/jobs/view/4242424244 Call log: "
    '- navigating to "https://www.linkedin.com/jobs/view/4242424244", '
    'waiting until "domcontentloaded"')
# Same failure as the worker logs it ("<Class>: <exc>").
QA_NAVIGATION_ERROR_WORKER_STYLE = f"TimeoutError: {QA_NAVIGATION_ERROR}"
NAV_ERROR_BANNED = ("Page.goto", "ERR_TUNNEL_CONNECTION_FAILED",
                    "linkedin.com/jobs/view/4242424244", "Call log",
                    "domcontentloaded", "https://www.linkedin.com")

NO_FORM_HTML = """<!doctype html><html><head><title>Test Job Posting</title></head><body>
<h1>Software Engineer — LinkedIn Test Co 3</h1>
<p>We are hiring. Apply by email — there is no form on this page.</p>
</body></html>"""


class _NoFormHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(NO_FORM_HTML.encode())

    def log_message(self, *args):
        pass


@pytest.fixture()
def no_form_server():
    server = HTTPServer(("127.0.0.1", 0), _NoFormHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class _ScriptedBrowserSession:
    """Minimal BrowserSession stand-in that replays a scripted run:
    navigation either succeeds or logs the exact QA navigation error,
    and fill_form either fills every field or skips every field (no
    matching input on page). Mirrors the real worker's step actions
    (navigate / navigation-error / fill / fill-skipped /
    ready-to-submit / waiting-for-user)."""

    def __init__(self, *, user_id, run_id=None, job_id=None, job_title="",
                 application_id=None, dry_run=None, navigation_ok=True,
                 fillable=True):
        self.run_id = run_id or str(uuid.uuid4())
        self.user_id = user_id
        self.job_id = job_id
        self.job_title = job_title
        self.application_id = application_id
        self.status = "idle"
        self.control = "agent"
        self.paused = False
        self.current_url = ""
        self.live = True
        self.live_error = None
        self.steps = []
        self._navigation_ok = navigation_ok
        self._fillable = fillable
        self._control_reader = None

    def set_control_reader(self, reader=None):
        """Mirrors the real worker's external control-flag reader."""
        self._control_reader = reader

    def _log(self, action, url="", detail=""):
        self.steps.append({"seq": len(self.steps) + 1, "at": "", "action": action,
                           "url": url, "detail": detail, "screenshotId": None})

    def start(self, url, *, job_title=""):
        self.current_url = url
        self._log("navigate", url)
        if not self._navigation_ok:
            self._log("navigation-error", url, detail=QA_NAVIGATION_ERROR_WORKER_STYLE)
            self.status = "waiting-for-user"
        else:
            self.status = "opening-job"
        return {"status": self.status}

    def fill_form(self, fields):
        self.status = "filling-form"
        for label in fields:
            if self._fillable and self._navigation_ok:
                self._log("fill", self.current_url,
                          detail=f"selector=input[name=\"{label}\"] value=[REDACTED]")
            else:
                # Mirrors the real worker's plain-words fill-skipped
                # detail (no ``field=`` token, humanised field name).
                label_words = {"fullName": "Full name", "email": "Email",
                               "phone": "Phone", "location": "Location"}.get(
                    label, label)
                self._log("fill-skipped", self.current_url,
                          detail=f"Fill skipped — no matching input on page for {label_words}")
        return {"status": self.status}

    def mark_ready_to_submit(self):
        self.status = "ready-to-submit"
        self._log("ready-to-submit", self.current_url,
                  detail="Form filled — stopped before Submit. Waiting for you to press Submit.")
        return {"status": self.status}

    def mark_waiting_for_user(self, reason):
        self.status = "waiting-for-user"
        self._log("waiting-for-user", self.current_url, detail=reason)
        return {"status": self.status}

    def to_dict(self):
        """Public snapshot in the real worker's shape, for the serving
        boundary (the router reads the session through this)."""
        return {
            "runId": self.run_id, "userId": self.user_id, "jobId": self.job_id,
            "jobTitle": self.job_title, "applicationId": self.application_id,
            "status": self.status, "control": self.control, "paused": self.paused,
            "currentUrl": self.current_url, "live": self.live,
            "liveError": self.live_error, "dryRun": True,
            "steps": list(self.steps),
            "latestScreenshotId": None, "latestScreenshot": None,
            "screenshotCount": 0}

    def close(self):
        pass


def _run_browser_tool_with_scripted_session(db, user, *, navigation_ok, fillable):
    """Run browser_open_job_tool against a scripted live session and
    return (result, session). Caller must remove the session from the
    store (done here in a finally by the caller via the session)."""
    import types

    from src.plugins.agent import browser_store
    from src.plugins.agent.runner import AgentToolContext
    job = make_job(db, title="Software Engineer", company="LinkedIn Test Co 3")
    make_master_resume(db, user)
    ctx = AgentToolContext(db, user)
    holder: dict = {}

    def _make_session(**kwargs):
        session = _ScriptedBrowserSession(navigation_ok=navigation_ok,
                                          fillable=fillable, **kwargs)
        holder["session"] = session
        return session

    ctx._browser = types.SimpleNamespace(BrowserSession=_make_session)
    try:
        result = ctx.browser_open_job_tool({"job_id": job.id}, {})
    finally:
        session = holder.get("session")
        if session is not None:
            browser_store.remove(session.run_id)
    return result, holder.get("session")


def test_browser_open_job_navigation_failure_is_waiting_not_ready(db, user):
    """Regression (HIGH): unreachable page (navigation-error, tunnel
    failure) → Waiting for you + honest copy, never "Ready to submit"
    — the exact QA repro, with the exact QA error text in the log."""
    result, session = _run_browser_tool_with_scripted_session(
        db, user, navigation_ok=False, fillable=False)
    assert session is not None
    assert session.status == "waiting-for-user"
    assert result["summary"]["status"] == "waiting-for-user"
    assert result["summary"]["navigation_succeeded"] is False
    assert result["summary"]["fields_filled"] == 0
    assert "Couldn't open the job page" in result["reply"]
    assert "the form wasn't filled" in result["reply"]
    assert "Your application is prepared" in result["reply"]
    for banned in ("Ready to submit", "filled the application form",
                   "Form filled", "press Submit yourself"):
        assert banned not in result["reply"], f"false claim in reply: {banned!r}"
    actions = [s["action"] for s in session.steps]
    assert "navigation-error" in actions
    assert "ready-to-submit" not in actions
    assert not any(s["action"] == "fill" for s in session.steps)
    # The waiting step itself is plain words, not the raw error.
    waiting = [s for s in session.steps if s["action"] == "waiting-for-user"]
    assert len(waiting) == 1 and "connection failed" in waiting[0]["detail"]
    for banned in NAV_ERROR_BANNED:
        assert banned not in waiting[0]["detail"]


def test_browser_open_job_no_matching_inputs_is_waiting_not_ready(db, user):
    """Regression (HIGH): page loads but no form fields match → same
    honest outcome: Waiting for you, form not filled, never "Ready to
    submit" — even though the browser is live and the page loaded."""
    result, session = _run_browser_tool_with_scripted_session(
        db, user, navigation_ok=True, fillable=False)
    assert session is not None
    assert session.status == "waiting-for-user"
    assert result["summary"]["navigation_succeeded"] is True
    assert result["summary"]["fields_filled"] == 0
    assert "couldn't find any application form fields" in result["reply"]
    assert "the form wasn't filled" in result["reply"]
    assert "Your application is prepared" in result["reply"]
    for banned in ("Ready to submit", "filled the application form", "Form filled"):
        assert banned not in result["reply"], f"false claim in reply: {banned!r}"
    actions = [s["action"] for s in session.steps]
    assert "fill-skipped" in actions
    assert "ready-to-submit" not in actions
    assert not any(s["action"] == "fill" for s in session.steps)


def test_browser_open_job_page_loads_and_fills_is_ready(db, user):
    """Regression (HIGH, positive control): page loads and fields fill
    → Ready to submit, with the filled-form reply — the only case in
    which that claim may appear."""
    result, session = _run_browser_tool_with_scripted_session(
        db, user, navigation_ok=True, fillable=True)
    assert session is not None
    assert session.status == "ready-to-submit"
    assert result["summary"]["navigation_succeeded"] is True
    assert result["summary"]["fields_filled"] > 0
    assert "filled the application form" in result["reply"]
    assert "stopped before Submit" in result["reply"]
    assert "the form wasn't filled" not in result["reply"]
    assert "ready-to-submit" in [s["action"] for s in session.steps]


def test_sanitise_step_detail_collapses_navigation_error():
    """Regression (MEDIUM): the exact QA-quoted Page.goto error
    collapses to plain words at the runner sanitiser — no "Page.goto",
    no error code, no URL, no "Call log"."""
    from src.plugins.agent.runner import sanitise_browser_error, sanitise_step_detail
    for raw in (QA_NAVIGATION_ERROR, QA_NAVIGATION_ERROR_WORKER_STYLE):
        assert sanitise_step_detail(raw) == "Couldn't open the page — connection failed."
        assert sanitise_browser_error(raw) == "Couldn't open the page — connection failed."
        rendered = sanitise_step_detail(raw)
        for banned in NAV_ERROR_BANNED:
            assert banned not in rendered, f"leaked: {banned!r}"
    # Other navigation failures collapse the same way.
    assert sanitise_step_detail(
        "Error: Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.com/job/1 "
        'Call log: - navigating to "https://example.com/job/1"'
    ) == "Couldn't open the page — connection failed."
    # Plain detail still passes through unchanged.
    assert sanitise_step_detail("Form filled — stopped before Submit.") == (
        "Form filled — stopped before Submit.")


def test_graph_sanitise_step_detail_collapses_navigation_error():
    """Regression (MEDIUM): the agent-worker mirror sanitiser collapses
    the same QA navigation error — the failed-step log stays plain."""
    from src.plugins.agent.service_loader import load_agent_worker
    graph, _tools = load_agent_worker()
    assert graph.sanitise_step_detail(QA_NAVIGATION_ERROR_WORKER_STYLE) == (
        "Couldn't open the page — connection failed.")
    for banned in NAV_ERROR_BANNED:
        assert banned not in graph.sanitise_step_detail(QA_NAVIGATION_ERROR_WORKER_STYLE)


def test_browser_steps_served_with_navigation_error_are_sanitised(client, db, user):
    """Regression (MEDIUM, serving boundary): a navigation-error step
    served by the browser endpoint renders the plain message only —
    the raw error (URL, Call log) never leaves the API, while the
    full detail stays on the server-side session object."""
    import types

    from src.plugins.agent import browser_store
    from src.plugins.agent.runner import AgentToolContext
    job = make_job(db, title="Software Engineer", company="LinkedIn Test Co 3")
    make_master_resume(db, user)
    ctx = AgentToolContext(db, user)
    holder: dict = {}

    def _make_session(**kwargs):
        session = _ScriptedBrowserSession(navigation_ok=False, fillable=False, **kwargs)
        holder["session"] = session
        return session

    ctx._browser = types.SimpleNamespace(BrowserSession=_make_session)
    try:
        result = ctx.browser_open_job_tool({"job_id": job.id}, {})
    finally:
        pass  # keep the session registered: the endpoint reads it
    session = holder["session"]
    try:
        snap = client.get(f"/api/v1/agent/browser/{result['browser_run_id']}",
                          headers=HEADERS)
        assert snap.status_code == 200, snap.text
        details = [s["detail"] for s in snap.json()["steps"]]
        nav = [d for d in details if "Couldn't open the page" in d]
        assert nav, details
        for banned in NAV_ERROR_BANNED:
            assert not any(banned in d for d in details), f"leaked into served steps: {banned!r}"
        # Full technical error kept server-side only, on the session.
        raw = [s["detail"] for s in session.steps if s["action"] == "navigation-error"]
        assert raw and "ERR_TUNNEL_CONNECTION_FAILED" in raw[0]
    finally:
        browser_store.remove(session.run_id)


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_chat_apply_unreachable_page_is_waiting_not_ready(client, db, user, monkeypatch):
    """Live (HIGH): real Chromium against a bogus/unreachable URL —
    the chat reply must be the honest waiting copy, the session must
    be waiting-for-user, and no step may claim ready-to-submit."""
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    job = make_job(db, title="Software Engineer", company="LinkedIn Test Co 3",
                   url="https://127.0.0.1:1/jobs/view/4242424244")
    make_master_resume(db, user)
    try:
        res = _chat(client, f"Apply to job {job.id}")
        assert "browser_open_job" in res["actionsTaken"]
        assert "Couldn't open the job page" in res["reply"], res["reply"]
        assert "the form wasn't filled" in res["reply"]
        assert "Ready to submit" not in res["reply"]
        assert "filled the application form" not in res["reply"]
        browser = client.get(f"/api/v1/agent/browser/{res['browserRunId']}", headers=HEADERS)
        assert browser.status_code == 200, browser.text
        snap = browser.json()
        assert snap["status"] == "waiting-for-user", snap["status"]
        assert snap["live"] is True
        actions = [s["action"] for s in snap["steps"]]
        assert "navigation-error" in actions
        assert "ready-to-submit" not in actions
        assert not any(s["action"] == "fill" for s in snap["steps"])
        # Served step log: plain navigation message, never the raw error.
        for banned in ("Page.goto", "ERR_", "Call log", "127.0.0.1:1"):
            assert not any(banned in (s["detail"] or "") for s in snap["steps"]), banned
    finally:
        from src.plugins.agent import browser_store
        latest = browser_store.latest_for_user(user.id)
        if latest is not None:
            browser_store.remove(latest.run_id)


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_chat_apply_page_without_form_fields_is_waiting_not_ready(
        client, db, user, no_form_server, monkeypatch):
    """Live (HIGH): real Chromium, local page that loads fine but has
    no form inputs — every field is fill-skipped, so the outcome must
    be waiting-for-user with the honest no-fields copy, never "Ready
    to submit". Local test page only; nothing is submitted."""
    from src.models.models import Application
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    job = make_job(db, title="Software Engineer", company="LinkedIn Test Co 3",
                   url=f"{no_form_server}/job")
    make_master_resume(db, user)
    try:
        res = _chat(client, f"Apply to job {job.id}")
        assert "browser_open_job" in res["actionsTaken"]
        assert "couldn't find any application form fields" in res["reply"], res["reply"]
        assert "the form wasn't filled" in res["reply"]
        assert "Ready to submit" not in res["reply"]
        browser = client.get(f"/api/v1/agent/browser/{res['browserRunId']}", headers=HEADERS)
        assert browser.status_code == 200, browser.text
        snap = browser.json()
        assert snap["status"] == "waiting-for-user", snap["status"]
        assert snap["live"] is True
        actions = [s["action"] for s in snap["steps"]]
        assert "fill-skipped" in actions
        assert "ready-to-submit" not in actions
        app = db.query(Application).filter(Application.user_id == user.id,
                                           Application.job_id == job.id).first()
        assert app is not None and app.applied_at is None  # NO-SUBMIT
    finally:
        from src.plugins.agent import browser_store
        latest = browser_store.latest_for_user(user.id)
        if latest is not None:
            browser_store.remove(latest.run_id)


# -- Browser Automation live view (owner decision 2026-12-01) ------------
# The live viewport must show the running browser's real screenshot,
# refreshed by every drive action; label-only fields must actually
# fill; and a pause / take-over mid-fill must stop the agent with an
# honest reply, never a failed chat turn. Local test pages only.


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_browser_session_live_fills_label_only_field_and_screenshots_each_fill(
        form_server, monkeypatch):
    """Live: a field with no name attribute (label text only — common
    on real employer forms) fills through the label locator, and every
    fill — agent fill_form, single agent fill, user fill after
    take-over — refreshes the viewport screenshot."""
    worker = _load_worker()
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    session = worker.BrowserSession(user_id="u1", job_title="Test Software Engineer")
    try:
        session.start(f"{form_server}/apply", job_title="Test Software Engineer")
        assert session.live is True, session.live_error
        before = session.to_dict()["latestScreenshotId"]
        session.fill_form({"Verification code": "123456"})
        assert session._page.input_value("#code-input") == "123456"
        assert session.to_dict()["latestScreenshotId"] != before
        assert not any(s["action"] == "fill-error" for s in session.steps)
        before = session.to_dict()["latestScreenshotId"]
        session.fill('input[name="phone"]', "0400000001")
        assert session._page.input_value('input[name="phone"]') == "0400000001"
        assert session.to_dict()["latestScreenshotId"] != before
        session.take_over()
        before = session.to_dict()["latestScreenshotId"]
        session.fill_by_user("#code-input", "999999")
        assert session._page.input_value("#code-input") == "999999"
        assert session.to_dict()["latestScreenshotId"] != before
        session.hand_back()
        assert session.control == "agent"
        assert session._page.evaluate("window.__submitted") is False
    finally:
        session.close()


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_browser_session_live_pause_stops_agent_mid_fill(form_server, monkeypatch):
    """Live: a pause landing mid-form stops the agent before the next
    field — the already-filled field stays filled, the rest are never
    attempted, and fill_form raises BrowserPaused."""
    worker = _load_worker()
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    session = worker.BrowserSession(user_id="u1", job_title="Test Software Engineer")
    try:
        session.start(f"{form_server}/apply", job_title="Test Software Engineer")
        assert session.live is True, session.live_error
        calls = {"n": 0}
        orig_guard = session._require_agent_driving

        def _guard():
            calls["n"] += 1
            if calls["n"] == 3:  # entry check + first field pass, then pause lands
                session.paused = True
                session._set_status("paused")
            orig_guard()

        session._require_agent_driving = _guard
        with pytest.raises(worker.BrowserPaused):
            session.fill_form({"fullName": "Test User", "email": "test@example.com",
                               "phone": "0400000000", "location": "Perth, WA"})
        assert session._page.input_value('input[name="fullName"]') == "Test User"
        assert session._page.input_value('input[name="email"]') == ""
        assert session._page.input_value('input[name="phone"]') == ""
        assert session.status == "paused"
    finally:
        session.close()


def test_chat_browser_pause_mid_fill_replies_honestly_not_500(db, user):
    """The user pauses while the agent is filling: the chat turn must
    reply honestly (paused, form kept as filled so far) instead of
    failing — the runner catches BrowserPaused / BrowserUserControl
    from fill_form. Same path covers take-over mid-fill."""
    import types

    from src.plugins.agent import browser_store
    from src.plugins.agent.runner import AgentToolContext

    class _BrowserPaused(RuntimeError):
        pass

    class _BrowserUserControl(RuntimeError):
        pass

    class _NeedsUserTakeover(RuntimeError):
        pass

    class _PausingSession:
        """Minimal BrowserSession stand-in that pauses mid-fill."""

        def __init__(self, *, user_id, run_id=None, job_id=None, job_title="",
                     application_id=None, dry_run=None):
            self.run_id = run_id or str(uuid.uuid4())
            self.user_id = user_id
            self.job_id = job_id
            self.job_title = job_title
            self.application_id = application_id
            self.status = "idle"
            self.control = "agent"
            self.paused = False
            self.current_url = ""
            self.live = True
            self.live_error = None
            self.steps = []

        def set_control_reader(self, reader=None):
            """Mirrors the real worker's external control-flag reader."""
            self._control_reader = reader

        def start(self, url, *, job_title=""):
            self.current_url = url
            self.status = "opening-job"
            self.steps.append({"seq": 1, "at": "", "action": "navigate",
                               "url": url, "detail": "", "screenshotId": None})
            return {"status": self.status}

        def fill_form(self, fields):
            first = next(iter(fields))
            self.steps.append({"seq": len(self.steps) + 1, "at": "", "action": "fill",
                               "url": self.current_url, "detail": f"selector={first}",
                               "screenshotId": None})
            self.paused = True
            self.status = "paused"
            raise _BrowserPaused(
                "Browser session is paused — resume it before the agent drives it")

        def close(self):
            pass

    _job = make_job(db)
    make_master_resume(db, user)
    ctx = AgentToolContext(db, user)
    fake_session = None

    def _make_session(**kwargs):
        nonlocal fake_session
        fake_session = _PausingSession(**kwargs)
        return fake_session

    ctx._browser = types.SimpleNamespace(
        BrowserSession=_make_session, BrowserPaused=_BrowserPaused,
        BrowserUserControl=_BrowserUserControl, NeedsUserTakeover=_NeedsUserTakeover)
    try:
        result = ctx.browser_open_job_tool({}, {})
    finally:
        if fake_session is not None:
            browser_store.remove(fake_session.run_id)
    assert fake_session is not None
    assert "paused" in result["reply"].lower(), result["reply"]
    assert "resume" in result["reply"].lower(), result["reply"]
    assert result["summary"]["status"] == "paused"
    # The partial fill is kept in the step log; nothing claims ready.
    assert any(s["action"] == "fill" for s in fake_session.steps)
    assert fake_session.status == "paused"


@pytest.mark.skipif(not CHROMIUM_PATH, reason="needs CIOS_BROWSER_CHROMIUM_PATH to a Chromium binary")
def test_browser_user_fill_via_api_refreshes_viewport_live(
        client, db, user, form_server, monkeypatch):
    """Live end-to-end (API): after take-over the user fills a field
    (e.g. a verification code) through POST .../fill — the value lands
    in the real page, the step log gains the user fill, and the
    viewport screenshot refreshes (new screenshot id) so the panel
    shows what the user typed. Then hand-back returns control."""
    from src.plugins.agent import browser_store
    monkeypatch.setenv("CIOS_BROWSER_CHROMIUM_PATH", CHROMIUM_PATH)
    job = make_job(db, url=f"{form_server}/apply")
    make_master_resume(db, user)
    res = _chat(client, f"Apply to job {job.id}")
    run_id = res["browserRunId"]
    snap = client.get(f"/api/v1/agent/browser/{run_id}", headers=HEADERS).json()
    assert snap["status"] == "ready-to-submit", snap
    assert snap["latestScreenshot"] is not None
    _take_over(client, run_id)
    before = client.get(f"/api/v1/agent/browser/{run_id}", headers=HEADERS).json()
    r = client.post(f"/api/v1/agent/browser/{run_id}/fill",
                    json={"selector": "#code-input", "value": "999999"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    snap = r.json()
    assert snap["control"] == "user"
    assert snap["latestScreenshotId"] != before["latestScreenshotId"]
    assert snap["latestScreenshot"] is not None
    assert any(s["action"] == "fill" and "by=user" in (s["detail"] or "")
               for s in snap["steps"])
    session = browser_store.get(run_id)
    assert session._page.input_value("#code-input") == "999999"
    # The viewport really is the live page: poll again and the fresh
    # screenshot is still there with the typed value in the page.
    polled = client.get(f"/api/v1/agent/browser/{run_id}", headers=HEADERS).json()
    assert polled["latestScreenshotId"] == snap["latestScreenshotId"]
    assert session._page.input_value("#code-input") == "999999"
    r = client.post(f"/api/v1/agent/browser/{run_id}/hand-back", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["control"] == "agent"
    assert session._page.evaluate("window.__submitted") is False
    browser_store.close_session(run_id)


# -- Phase 9.1: Browser Viewport multi-tab inspection & switching -----------


class _FakeCdpSession:
    def __init__(self, page) -> None:
        self.page = page
        self.sent: list[tuple[str, dict | None]] = []
        self.detached = False
        self.handlers: dict[str, object] = {}

    def send(self, method: str, params: dict | None = None) -> None:
        self.sent.append((method, params))

    def on(self, event: str, handler) -> None:
        self.handlers[event] = handler

    def detach(self) -> None:
        self.detached = True


class _FakeTabPage:
    def __init__(self, url: str, title: str, context: _FakeTabContext) -> None:
        self.url = url
        self._title = title
        self.context = context
        self._closed = False
        self.front_calls = 0

    def title(self) -> str:
        return self._title

    def is_closed(self) -> bool:
        return self._closed

    def bring_to_front(self) -> None:
        self.front_calls += 1

    def close(self) -> None:
        self._closed = True
        if self in self.context.pages:
            self.context.pages.remove(self)


class _FakeTabContext:
    def __init__(self) -> None:
        self.pages: list[_FakeTabPage] = []
        self.cdp_sessions: list[_FakeCdpSession] = []

    def add_page(self, url: str, title: str) -> _FakeTabPage:
        page = _FakeTabPage(url, title, self)
        self.pages.append(page)
        return page

    def new_cdp_session(self, page: _FakeTabPage) -> _FakeCdpSession:
        cdp = _FakeCdpSession(page)
        self.cdp_sessions.append(cdp)
        return cdp


def _make_multitab_session(user_id: str):
    worker = _load_worker()
    session = worker.BrowserSession(user_id=user_id, job_title="Staff Engineer")
    ctx = _FakeTabContext()
    p0 = ctx.add_page("https://jobs.example.com/posting/1", "Staff Engineer — Posting")
    p1 = ctx.add_page("https://ats.example.com/apply/1", "Apply Popup")
    session._context = ctx
    session._page = p0
    session.current_url = p0.url
    session.live = True
    return session, ctx, p0, p1


def test_browser_worker_multitab_list_switch_close_and_cdp_reattach():
    worker = _load_worker()
    # Recorded / non-live session: empty without URL, single tab with URL.
    recorded = worker.BrowserSession(user_id="u1", job_title="Backend Role")
    try:
        assert recorded.list_tabs() == []
        with pytest.raises(IndexError):
            recorded.switch_tab(0)
        recorded.current_url = "https://jobs.example.com/42"
        assert recorded.list_tabs() == [
            {"index": 0, "title": "Backend Role", "url": "https://jobs.example.com/42", "active": True}
        ]
        with pytest.raises(ValueError, match="Cannot close the last browser tab"):
            recorded.close_tab(0)
    finally:
        recorded.close()

    # Live multi-tab session with active screencast CDP session.
    session, ctx, p0, p1 = _make_multitab_session("u1")
    try:
        cdp0 = ctx.new_cdp_session(p0)
        session._thread_cdp = cdp0
        session._screencast_active = True

        tabs = session.list_tabs()
        assert tabs == [
            {"index": 0, "title": "Staff Engineer — Posting", "url": p0.url, "active": True},
            {"index": 1, "title": "Apply Popup", "url": p1.url, "active": False},
        ]

        # Out-of-range switch fails cleanly.
        with pytest.raises(IndexError):
            session.switch_tab(2)
        with pytest.raises(IndexError):
            session.switch_tab(-1)

        # Switch to tab 1: detaches old CDP, focuses p1, reattaches screencast, updates URL.
        switched = session.switch_tab(1)
        assert session._page is p1
        assert session.current_url == p1.url
        assert p1.front_calls == 1
        assert cdp0.detached is True
        assert ("Page.stopScreencast", None) in cdp0.sent
        assert len(ctx.cdp_sessions) == 2
        cdp1 = ctx.cdp_sessions[1]
        assert cdp1.page is p1
        assert any(method == "Page.startScreencast" for method, _ in cdp1.sent)
        assert [t["active"] for t in switched] == [False, True]

        # Close active tab 1: detaches cdp1, activates p0, reattaches screencast, updates URL.
        remaining = session.close_tab(1)
        assert p1.is_closed() is True
        assert cdp1.detached is True
        assert session._page is p0
        assert session.current_url == p0.url
        assert p0.front_calls == 1
        assert len(ctx.cdp_sessions) == 3
        assert ctx.cdp_sessions[2].page is p0
        assert remaining == [
            {"index": 0, "title": "Staff Engineer — Posting", "url": p0.url, "active": True}
        ]

        # Refuses closing the last remaining tab.
        with pytest.raises(ValueError, match="Cannot close the last browser tab"):
            session.close_tab(0)
    finally:
        session.close()


def test_browser_tabs_api_list_switch_close_audit_broadcast_and_isolation(
    client, db, user, monkeypatch
):
    import importlib

    from src.core.security import create_access_token
    from src.models.models import AuditLog, User
    from src.plugins.agent import browser_store

    agent_router = importlib.import_module("src.plugins.agent.router")
    broadcasts: list[tuple[str, str]] = []
    orig_broadcast = agent_router.broadcast_session

    def _capture_broadcast(run_id: str, session_out):
        broadcasts.append((run_id, session_out.currentUrl))
        orig_broadcast(run_id, session_out)

    monkeypatch.setattr(agent_router, "broadcast_session", _capture_broadcast)

    session, _ctx, p0, p1 = _make_multitab_session(user.id)
    browser_store.register(session)
    try:
        # 1. List tabs
        r_list = client.get(f"/api/v1/agent/browser/{session.run_id}/tabs", headers=HEADERS)
        assert r_list.status_code == 200, r_list.text
        body = r_list.json()
        assert body["runId"] == session.run_id
        assert len(body["tabs"]) == 2
        assert body["tabs"][0] == {
            "index": 0,
            "title": "Staff Engineer — Posting",
            "url": p0.url,
            "active": True,
        }
        assert body["tabs"][1] == {
            "index": 1,
            "title": "Apply Popup",
            "url": p1.url,
            "active": False,
        }

        # 2. Switch active tab -> broadcasts + audit logs browser.tab_switch
        r_switch = client.post(
            f"/api/v1/agent/browser/{session.run_id}/tabs/1/activate", headers=HEADERS
        )
        assert r_switch.status_code == 200, r_switch.text
        assert [t["active"] for t in r_switch.json()["tabs"]] == [False, True]
        assert session.current_url == p1.url
        assert (session.run_id, p1.url) in broadcasts

        # Out-of-range activation returns 400
        r_oob = client.post(
            f"/api/v1/agent/browser/{session.run_id}/tabs/9/activate", headers=HEADERS
        )
        assert r_oob.status_code == 400

        # 3. Cross-user 404 isolation across all 3 endpoints
        other = User(id=str(uuid.uuid4()), email="other-tabs@example.com", name="Other")
        db.add(other)
        db.commit()
        other_headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(other.id))}"}
        assert client.get(
            f"/api/v1/agent/browser/{session.run_id}/tabs", headers=other_headers
        ).status_code == 404
        assert client.post(
            f"/api/v1/agent/browser/{session.run_id}/tabs/0/activate", headers=other_headers
        ).status_code == 404
        assert client.delete(
            f"/api/v1/agent/browser/{session.run_id}/tabs/1", headers=other_headers
        ).status_code == 404
        # Owner's session must be untouched after cross-user attempts
        assert session._page is p1

        # 4. Close secondary tab -> broadcasts + audit logs browser.tab_close
        r_close = client.delete(
            f"/api/v1/agent/browser/{session.run_id}/tabs/1", headers=HEADERS
        )
        assert r_close.status_code == 200, r_close.text
        assert r_close.json()["tabs"] == [
            {
                "index": 0,
                "title": "Staff Engineer — Posting",
                "url": p0.url,
                "active": True,
            }
        ]
        assert session.current_url == p0.url
        assert (session.run_id, p0.url) in broadcasts

        # 5. Refusing to close the last remaining tab -> 409; out-of-range -> 400
        r_last = client.delete(
            f"/api/v1/agent/browser/{session.run_id}/tabs/0", headers=HEADERS
        )
        assert r_last.status_code == 409
        r_close_oob = client.delete(
            f"/api/v1/agent/browser/{session.run_id}/tabs/5", headers=HEADERS
        )
        assert r_close_oob.status_code == 400

        actions = {
            row.action
            for row in db.query(AuditLog).filter(
                AuditLog.user_id == user.id, AuditLog.entity_id == session.run_id
            )
        }
        assert {"browser.tab_switch", "browser.tab_close"} <= actions
    finally:
        browser_store.close_session(session.run_id)


def test_browser_worker_recovers_cdp_screencast_when_active_tab_closes_externally():
    worker = _load_worker()
    session, _ctx, p0, p1 = _make_multitab_session("u-ext-close")
    try:
        cdp0 = session._get_or_create_cdp_on_thread(p0)
        assert session._thread_cdp is cdp0
        assert session._thread_cdp_page is p0
        session._screencast_active = True

        # Active tab p0 closes externally (e.g., site script calls window.close()).
        p0.close()
        assert p0.is_closed() is True

        # Inspecting tabs recovers onto surviving tab p1, detaching dead CDP and restarting screencast.
        tabs = session.list_tabs()
        assert tabs == [
            {"index": 0, "title": "Apply Popup", "url": p1.url, "active": True}
        ]
        assert session._page is p1
        assert session.current_url == p1.url
        assert cdp0.detached is True
        assert session._thread_cdp is not cdp0
        assert session._thread_cdp_page is p1
        assert any(method == "Page.startScreencast" for method, _ in session._thread_cdp.sent)

        # Dead-thread guard: when _page is a _PageProxy and thread is not alive, never touch Playwright cross-thread.
        session._page = worker._PageProxy(session)
        session._browser_thread = None
        session._browser_queue = None
        with pytest.raises(worker.BrowserNotLive):
            session.list_tabs()
        with pytest.raises(worker.BrowserNotLive):
            session.switch_tab(0)
        with pytest.raises(worker.BrowserNotLive):
            session.close_tab(0)
    finally:
        session.close()


def test_worker_chrome_launch_flags_user_agent_and_protocol(tmp_path):
    from src.plugins.agent.services.browser_worker import BrowserWorker, get_browser_worker

    worker = _load_worker()
    expected_flags = {
        "--disable-blink-features=AutomationControlled",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-ipc-flooding-protection",
        "--window-size=1280,800",
    }
    assert expected_flags <= set(worker.CHROME_LAUNCH_FLAGS)

    # Modern Chrome UA with version folder detection, never CIOSBot/1.0.
    fake_bin = tmp_path / "chrome.exe"
    fake_bin.write_bytes(b"")
    (tmp_path / "134.0.6998.89").mkdir()
    ua_detected = worker._chrome_user_agent(str(fake_bin))
    assert "CIOSBot" not in ua_detected
    assert "Chrome/134.0.0.0" in ua_detected
    ua_default = worker._chrome_user_agent(None)
    assert "CIOSBot" not in ua_default and "Chrome/" in ua_default

    # BrowserWorker Protocol includes multi-tab + navigate_by_user methods.
    impl = get_browser_worker()
    assert isinstance(impl, BrowserWorker)
    for meth in ("list_tabs", "switch_tab", "close_tab", "navigate_by_user"):
        assert callable(getattr(impl, meth))


def test_observe_live_state_uses_visible_captcha_detector_not_raw_html(tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_BROWSER_PROFILES_DIR", str(tmp_path / "profiles"))
    worker = _load_worker()
    session = worker.BrowserSession(user_id="u-cap-vis", dry_run=False)
    state = {"visible_captcha": False, "html": '<script src="https://www.google.com/recaptcha/api.js?size=invisible"></script><form><input name="email"></form>'}

    class _EvalPage:
        url = "https://boards.greenhouse.io/acme/jobs/10"

        def content(self):
            raise AssertionError("observe_live_state must not fall back to raw HTML content() when evaluate() works")

        def evaluate(self, script: str):
            assert "size=invisible" in script
            return state["visible_captcha"]

        def screenshot(self, **_kw):
            return b"png"

    session._page = _EvalPage()
    session.live = True
    session.status = "waiting-for-user"
    session.control = "user"

    # Invisible/solved script in raw HTML must NOT trap hand_back() at waiting-for-user.
    snap_clear = session.hand_back()
    assert snap_clear["control"] == "agent"
    assert snap_clear["status"] != "waiting-for-user"

    # Visible non-invisible challenge iframe MUST keep status at waiting-for-user.
    state["visible_captcha"] = True
    session.take_over()
    snap_blocked = session.hand_back()
    assert snap_blocked["status"] == "waiting-for-user"
    assert any(step["action"] == "captcha-still-present" for step in snap_blocked["steps"])


def test_browser_submit_endpoint_gates_rules_verification_and_receipt(client, db, user, monkeypatch):
    from src.models.models import Application, Settings
    from src.plugins.agent import browser_store
    from src.plugins.agent.services import browser_agent

    make_master_resume(db, user)

    def _make_app(app_id: str, *, mode: str = "auto", status: str = "ready-to-submit") -> Application:
        j = make_job(db)
        app = Application(
            id=app_id,
            user_id=user.id,
            job_id=j.id,
            status=status,
            mode=mode,
        )
        db.add(app)
        db.commit()
        return app

    worker = _load_worker()

    # 1. Missing session -> 404
    r_404 = client.post(f"/api/v1/agent/browser/{uuid.uuid4()}/submit", headers=HEADERS)
    assert r_404.status_code == 404

    # 2. Session without linked application -> 404
    orphan = worker.BrowserSession(user_id=user.id, dry_run=True)
    browser_store.register(orphan)
    try:
        assert client.post(f"/api/v1/agent/browser/{orphan.run_id}/submit", headers=HEADERS).status_code == 404
    finally:
        browser_store.close_session(orphan.run_id)

    # 3. Blocked by server-side rule (auto_stopped=True) -> 409 before clicking Submit!
    app_blk = _make_app("app-sub-blk")
    sess_blk = worker.BrowserSession(user_id=user.id, job_id=app_blk.job_id, application_id=app_blk.id, dry_run=True)
    browser_store.register(sess_blk)
    clicks = []

    class _FakeVerify:
        def __init__(self, result):
            self._result = result

        def validated_submit(self, _session):
            clicks.append("submit")
            return dict(self._result)

    settings_row = db.query(Settings).filter(Settings.user_id == user.id).first()
    if settings_row is None:
        settings_row = Settings(id=str(uuid.uuid4()), user_id=user.id, auto_stopped=True)
        db.add(settings_row)
    else:
        settings_row.auto_stopped = True
    db.commit()

    monkeypatch.setattr(
        browser_agent,
        "_load_submission_verify",
        lambda: _FakeVerify({"confirmed": True, "outcome": "applied", "url": "https://example.com/ok"}),
    )
    try:
        r_blk = client.post(f"/api/v1/agent/browser/{sess_blk.run_id}/submit", headers=HEADERS)
        assert r_blk.status_code == 409
        assert clicks == []
    finally:
        browser_store.close_session(sess_blk.run_id)
        settings_row.auto_stopped = False
        db.commit()

    # 4. Unconfirmed receipt (confirmed=False or verified=False) -> 422, status submission-unknown, applied_at stays None
    for bad_receipt in (
        {"confirmed": False, "outcome": "submission-unknown", "reason": "no_employer_confirmation_observed", "url": "https://example.com/thanks"},
        {"confirmed": True, "verified": False, "outcome": "submission-unknown", "reason": "unverified_dom", "url": "https://example.com/thanks"},
    ):
        app_bad = _make_app(f"app-sub-bad-{uuid.uuid4().hex[:6]}")
        sess_bad = worker.BrowserSession(user_id=user.id, job_id=app_bad.job_id, application_id=app_bad.id, dry_run=True)
        browser_store.register(sess_bad)
        monkeypatch.setattr(browser_agent, "_load_submission_verify", lambda br=bad_receipt: _FakeVerify(br))
        try:
            r_bad = client.post(f"/api/v1/agent/browser/{sess_bad.run_id}/submit", headers=HEADERS)
            assert r_bad.status_code == 422, r_bad.text
            payload = r_bad.json()
            assert payload["ok"] is False
            assert payload["status"] == "submission-unknown"
            assert payload["appliedAt"] is None
            assert payload["applicationId"] == app_bad.id
            db.refresh(app_bad)
            assert app_bad.status == "submission-unknown"
            assert app_bad.applied_at is None
        finally:
            browser_store.close_session(sess_bad.run_id)

    # 5. Confirmed & verified receipt -> 200, status applied, appliedAt populated!
    app_ok = _make_app("app-sub-ok")
    sess_ok = worker.BrowserSession(user_id=user.id, job_id=app_ok.job_id, application_id=app_ok.id, dry_run=True)
    browser_store.register(sess_ok)
    good_receipt = {
        "confirmed": True,
        "verified": True,
        "outcome": "applied",
        "url": "https://boards.greenhouse.io/acme/confirmation",
        "reference_number": "GH-555",
        "confirmation_text": "Application received! Ref #GH-555",
        "screenshot_bytes": b"\x89PNG\r\n\x1a\n",
    }
    monkeypatch.setattr(browser_agent, "_load_submission_verify", lambda: _FakeVerify(good_receipt))
    r_ok = client.post(f"/api/v1/agent/browser/{sess_ok.run_id}/submit", headers=HEADERS)
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["ok"] is True
    assert body["status"] == "applied"
    assert body["appliedAt"] is not None
    assert body["applicationId"] == app_ok.id
    assert body["verification"]["reference_number"] == "GH-555"
    db.refresh(app_ok)
    assert app_ok.status == "applied"
    assert app_ok.applied_at is not None

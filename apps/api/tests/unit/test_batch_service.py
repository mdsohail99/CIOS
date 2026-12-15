"""BatchService: consent/cap gates, the one-at-a-time runner, honest item states.

The runner is driven through its two seams — ``_new_db_session`` (the test
engine) and ``_open_browser_session`` (a fake session) — so the real
``BrowserSubAgent``, ``core.apply`` and receipt verification all run; only
Chromium is absent.
"""
from __future__ import annotations

import base64
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from _helpers import TestingSession, make_job, make_master_resume, set_auto_mode
from fastapi import HTTPException
from sqlalchemy import delete

from src.core.state_store import get_state_store
from src.core.storage import reset_artifact_storage
from src.models.models import (
    Application,
    ApplicationBatch,
    ApplicationBatchItem,
    ConfigEntry,
    Profile,
    Resume,
    TailoringArtifact,
    TailoringRun,
    User,
)
from src.plugins.applications.services import batch_service

_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.fixture(autouse=True)
def _clean_batches(db):
    """Batch tables are not part of the shared ``_clean_db`` list."""
    for model in (TailoringArtifact, TailoringRun, ApplicationBatchItem, ApplicationBatch):
        db.execute(delete(model))
    db.commit()
    yield
    for model in (TailoringArtifact, TailoringRun, ApplicationBatchItem, ApplicationBatch):
        db.execute(delete(model))
    db.commit()


@pytest.fixture()
def runner(monkeypatch):
    """run_batch opens its own session — point that at the in-memory test engine."""
    monkeypatch.setattr(batch_service, "_new_db_session", TestingSession)
    return TestingSession


@pytest.fixture()
def artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("CIOS_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    reset_artifact_storage()
    yield
    reset_artifact_storage()


# -- fake browser session (same stand-in test_browser_agent uses) -----------


@dataclass
class _FakeSession:
    user_id: str
    job_id: str | None = None
    application_id: str | None = None
    run_id: str = "run-batch-1"
    current_url: str = "https://boards.greenhouse.io/acme/jobs/1"
    status: str = "running"
    live: bool = True
    paused: bool = False
    control: str = "agent"
    _had_takeover: bool = False
    snapshot_payload: dict[str, Any] = field(default_factory=dict)
    after_submit_payload: dict[str, Any] | None = None
    submitted: bool = False
    submit_clicks: int = 0
    fill_calls: list[list[dict[str, Any]]] = field(default_factory=list)
    logs: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self):
        self._page = _FakePage(self)

    def _require_agent_driving(self):
        assert not self.paused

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
        return {"browserRunId": self.run_id, "currentUrl": self.current_url,
                "status": self.status, "latestScreenshotId": None, "latestScreenshot": None}

    def close(self):
        self.live = False


class _FakeFileInput:
    def __init__(self, session: _FakeSession):
        self._session = session

    def set_input_files(self, path: str):
        _ = path

    def click(self, *, timeout: int = 5000):
        _ = timeout
        self._session.submit_clicks += 1
        self._session.submitted = True


class _FakeLocator:
    def __init__(self, session: _FakeSession):
        self._session = session
        self.first = _FakeFileInput(session)

    def count(self) -> int:
        return 1


class _FakePage:
    def __init__(self, session: _FakeSession):
        self._session = session
        self.url = session.current_url

    def evaluate(self, script: str, arg: Any = None):
        if "ancestorsVisible" in script:
            if self._session.submitted and self._session.after_submit_payload is not None:
                return self._session.after_submit_payload
            return self._session.snapshot_payload
        if isinstance(arg, list):
            self._session.fill_calls.append(arg)
            fields = self._session.snapshot_payload.get("fields") or []
            for item in arg:
                for f in fields:
                    if (item.get("id") and f.get("id") == item.get("id")) or (
                        item.get("name") and f.get("name") == item.get("name")
                    ):
                        f["value"] = item.get("value", "")
            return [{"key": item.get("key"), "ok": True} for item in arg]
        if "hit.click()" in script:
            return False
        return None

    def locator(self, _selector: str):
        return _FakeLocator(self._session)

    def screenshot(self) -> bytes:
        return _PNG_BYTES


def _form_before(url: str) -> dict[str, Any]:
    return {"url": url, "title": "Apply", "body_text": "Powered by Greenhouse application form.",
            "fields": [{"id": "email", "name": "email", "type": "email", "label": "Email",
                        "required": True, "visible": True}],
            "buttons": [{"tag": "button", "type": "submit", "text": "Submit Application",
                         "visible": True}]}


def _confirmed_after(url: str) -> dict[str, Any]:
    return {"url": f"{url}/confirmation", "title": "Submitted",
            "body_text": "Thank you for applying! Application received — Ref #99881.",
            "fields": [], "buttons": []}


def _vague_after() -> dict[str, Any]:
    return {"url": "https://ambig.example.com/careers", "title": "Careers",
            "body_text": "Thank you for your interest in joining us.", "fields": [], "buttons": []}


def _expired_before(url: str) -> dict[str, Any]:
    return {"url": url, "title": "Closed",
            "body_text": "This job posting has expired and is no longer accepting applications.",
            "fields": [], "buttons": []}


def _captcha_before(url: str) -> dict[str, Any]:
    return {"url": url, "title": "Security Check",
            "body_text": "Verify you are human via hCaptcha challenge.",
            "fields": [{"id": "captcha", "type": "text", "label": "Captcha", "visible": True}],
            "buttons": []}


def _fake_open(payloads: dict[str, dict[str, Any]], on_open=None):
    """``payloads`` is keyed by job id: ``{"before": ..., "after": ...}``."""
    opened: list[_FakeSession] = []

    def open_session(db, user, *, job, application_id):
        spec = payloads[job.id]
        session = _FakeSession(user_id=str(user.id), job_id=job.id,
                               application_id=str(application_id), current_url=job.url,
                               snapshot_payload=spec["before"],
                               after_submit_payload=spec.get("after"))
        opened.append(session)
        if on_open is not None:
            on_open(db, session, len(opened))
        return session, None

    open_session.opened = opened  # type: ignore[attr-defined]
    return open_session


# -- helpers ---------------------------------------------------------------


def _configure_llm(db, user) -> None:
    """One enabled local provider, so the tailoring route resolves without a key."""
    db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=str(user.id), plugin_id="provider:ollama",
                       key="security", value={"enabled": True, "defaultModel": "llama3"}))
    db.commit()


def _master_with_email(db, user, *, approved: bool = True):
    resume = make_master_resume(db, user, approved=approved)
    resume.content = {**(resume.content or {}), "email": "ada@example.com"}
    db.commit()
    return resume


def _items(db, batch_id):
    return (db.query(ApplicationBatchItem)
            .filter(ApplicationBatchItem.batch_id == batch_id)
            .order_by(ApplicationBatchItem.created_at.asc(), ApplicationBatchItem.id.asc())
            .all())


def _reload(db, batch_id):
    db.expire_all()
    return db.query(ApplicationBatch).filter(ApplicationBatch.id == batch_id).first()


def _reload_item(db, item_id):
    db.expire_all()
    return db.query(ApplicationBatchItem).filter(ApplicationBatchItem.id == item_id).first()


def _make_profile(db, user, name: str, *, active: bool) -> Profile:
    profile = Profile(id=str(uuid.uuid4()), user_id=str(user.id), name=name,
                      is_active=active)
    db.add(profile)
    db.commit()
    return profile


# -- consent / caps / preflight --------------------------------------------


def test_consent_refusal_creates_no_rows(db, user):
    job = make_job(db)
    for mode in ("auto", "hybrid"):
        with pytest.raises(HTTPException) as exc:
            batch_service.create_batch(db, user=user, mode=mode, job_ids=[job.id],
                                       consent_confirmed=False)
        assert exc.value.status_code == 422
    assert db.query(ApplicationBatch).count() == 0
    assert db.query(ApplicationBatchItem).count() == 0


def test_review_mode_needs_no_consent(db, user):
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    assert batch.mode == "review" and batch.status == "queued"
    assert batch.consent_confirmed is False
    assert [(i.job_id, i.status) for i in _items(db, batch.id)] == [(job.id, "queued")]


def test_auto_stopped_blocks_batch_creation(db, user):
    settings = set_auto_mode(db, user, cap=10)
    settings.auto_stopped = True
    db.commit()
    job = make_job(db)
    with pytest.raises(HTTPException) as exc:
        batch_service.create_batch(db, user=user, mode="auto", job_ids=[job.id],
                                   consent_confirmed=True)
    assert exc.value.status_code == 403
    assert db.query(ApplicationBatch).count() == 0


def test_create_batch_enforces_per_batch_cap(db, user):
    jobs = [make_job(db) for _ in range(3)]
    batch = batch_service.create_batch(db, user=user, mode="review",
                                       job_ids=[j.id for j in jobs], consent_confirmed=False,
                                       max_items=2)
    assert batch.max_items == 2 and batch.total == 2
    assert len(_items(db, batch.id)) == 2


def test_preflight_blocks_missing_email_then_unapproved_master_for_auto(db, user):
    _configure_llm(db, user)
    job = make_job(db)
    # make_master_resume content carries no email → the contact-email check fails.
    make_master_resume(db, user, approved=True)
    missing_email = batch_service.preflight(db, user=user, mode="auto", job_ids=[job.id])
    checks = {c["key"]: c for c in missing_email["checks"]}
    assert checks["contact-email"]["ok"] is False
    assert checks["approved-master-resume"]["ok"] is True
    assert missing_email["ready"] is False

    _master_with_email(db, user, approved=False)
    unapproved_master = batch_service.preflight(db, user=user, mode="auto", job_ids=[job.id])
    checks = {c["key"]: c for c in unapproved_master["checks"]}
    assert checks["contact-email"]["ok"] is True
    assert checks["approved-master-resume"]["ok"] is False
    assert unapproved_master["ready"] is False

    _master_with_email(db, user, approved=True)
    ready = batch_service.preflight(db, user=user, mode="auto", job_ids=[job.id])
    assert ready["ready"] is True, ready
    assert ready["eligible"] == 1 and ready["blocked"] == 0
    assert [c["key"] for c in ready["checks"]] == [
        "contact-email", "approved-master-resume", "ai-provider", f"job:{job.id}"]


def test_preflight_blocks_unknown_job_and_rule_mismatch(db, user):
    _configure_llm(db, user)
    _master_with_email(db, user)
    blocked_job = make_job(db, quality_status="expired")
    result = batch_service.preflight(db, user=user, mode="auto",
                                     job_ids=[blocked_job.id, str(uuid.uuid4())])
    assert result["ready"] is False
    assert result["eligible"] == 0 and result["blocked"] == 2
    details = {c["key"]: c["detail"] for c in result["checks"]}
    assert "quality-expired-posting" in details[f"job:{blocked_job.id}"]
    # Review prepares every existing job; only a missing job blocks.
    review = batch_service.preflight(db, user=user, mode="review", job_ids=[blocked_job.id])
    assert review["eligible"] == 1 and review["blocked"] == 0


def test_cross_user_batch_access_is_404(db, user):
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    other = User(id=str(uuid.uuid4()), email="other-batch@example.com", name="Other")
    db.add(other)
    db.commit()

    with pytest.raises(HTTPException) as exc:
        batch_service.get_batch(db, user=other, batch_id=batch.id)
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        batch_service.control_batch(db, user=other, batch_id=batch.id, action="cancel")
    assert exc.value.status_code == 404
    assert batch_service.list_batches(db, user=other) == []
    # The owner's batch is untouched.
    assert batch_service.get_batch(db, user=user, batch_id=batch.id).status == "queued"


# -- control plane survives profile changes ---------------------------------


def test_batch_without_profile_stays_visible_and_cancellable(db, user):
    """A batch created before any profile exists must not vanish when one appears."""
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    assert batch.profile_id is None

    # GET /api/v1/profiles creates the active profile.
    _make_profile(db, user, "Default", active=True)

    assert [b.id for b in batch_service.list_batches(db, user=user)] == [batch.id]
    assert batch_service.get_batch(db, user=user, batch_id=batch.id).id == batch.id
    paused = batch_service.control_batch(db, user=user, batch_id=batch.id, action="pause")
    assert paused.status == "paused"
    cancelled = batch_service.control_batch(db, user=user, batch_id=batch.id, action="cancel")
    assert cancelled.status == "cancelled"
    assert [i.status for i in _items(db, batch.id)] == ["cancelled"]


def test_batch_stays_visible_and_cancellable_across_profile_switch(db, user):
    """A batch stamped with profile A stays controllable after activating B."""
    profile_a = _make_profile(db, user, "Backend", active=True)
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    assert batch.profile_id == profile_a.id

    profile_a.is_active = False
    _make_profile(db, user, "AI Consultant", active=True)

    assert [b.id for b in batch_service.list_batches(db, user=user)] == [batch.id]
    assert batch_service.get_batch(db, user=user, batch_id=batch.id).id == batch.id
    cancelled = batch_service.control_batch(db, user=user, batch_id=batch.id, action="cancel")
    assert cancelled.status == "cancelled"
    # profile_id is still the stored reporting attribute.
    assert _reload(db, batch.id).profile_id == profile_a.id


# -- unknown job ids -------------------------------------------------------


def test_create_batch_with_unknown_job_is_404_and_persists_nothing(db, user):
    job = make_job(db)
    with pytest.raises(HTTPException) as exc:
        batch_service.create_batch(db, user=user, mode="review",
                                   job_ids=[job.id, str(uuid.uuid4())],
                                   consent_confirmed=False)
    assert exc.value.status_code == 404
    assert db.query(ApplicationBatch).count() == 0
    assert db.query(ApplicationBatchItem).count() == 0


def test_preflight_with_unknown_job_reports_it_without_raising(db, user):
    result = batch_service.preflight(db, user=user, mode="review",
                                     job_ids=[str(uuid.uuid4())])
    assert result["ready"] is False and result["blocked"] == 1
    assert result["checks"][-1]["detail"] == "Job not found"


# -- atomic item claim -----------------------------------------------------


def test_claim_next_takes_each_queued_item_exactly_once(db, user):
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    first = batch_service._claim_next(db, batch)
    assert first is not None and first.id == _items(db, batch.id)[0].id
    assert _reload_item(db, first.id).status == "running"
    # Second attempt: the row is no longer queued, so nothing is handed out twice.
    assert batch_service._claim_next(db, batch) is None


def test_claim_next_skips_an_item_another_runner_already_holds(db, user):
    jobs = [make_job(db) for _ in range(2)]
    batch = batch_service.create_batch(db, user=user, mode="review",
                                       job_ids=[j.id for j in jobs], consent_confirmed=False)
    held = _items(db, batch.id)[0]
    held.status = "running"  # a competing runner got there first
    db.commit()
    claimed = batch_service._claim_next(db, batch)
    assert claimed is not None and claimed.id == _items(db, batch.id)[1].id
    assert batch_service._claim_next(db, batch) is None


def test_claim_next_refuses_a_stale_read_another_runner_already_took(db, user, monkeypatch):
    """A stale SELECT result must not be handed out.

    ``_next_queued`` is forced to return an item another runner already
    flipped to ``running``. The conditional UPDATE reports rowcount 0, so the
    claim moves on instead of returning it. A plain ``item.status = "running"``
    claim would return the stolen item here.
    """
    jobs = [make_job(db) for _ in range(2)]
    batch = batch_service.create_batch(db, user=user, mode="review",
                                       job_ids=[j.id for j in jobs], consent_confirmed=False)
    stale, free = _items(db, batch.id)
    stale.status = "running"  # the other runner committed this first
    db.commit()

    calls = {"n": 0}
    real_next = batch_service._next_queued

    def stale_then_real(session, row):
        calls["n"] += 1
        return stale if calls["n"] == 1 else real_next(session, row)

    monkeypatch.setattr(batch_service, "_next_queued", stale_then_real)
    claimed = batch_service._claim_next(db, batch)
    assert claimed is not None and claimed.id == free.id
    assert _reload_item(db, stale.id).status == "running"


# -- one runner per batch --------------------------------------------------


def test_resume_on_a_live_batch_is_409_not_a_second_runner(db, user, runner):
    """A duplicate dispatch must not start a second runner on the same items."""
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    owner = str(uuid.uuid4())
    assert get_state_store().acquire_lease(f"batch:run:{batch.id}", owner, ttl_seconds=60)
    with pytest.raises(HTTPException) as exc:
        batch_service.control_batch(db, user=user, batch_id=batch.id, action="resume")
    assert exc.value.status_code == 409
    get_state_store().release_lease(f"batch:run:{batch.id}", owner)


def test_run_batch_returns_immediately_when_the_lease_is_held(db, user, runner, monkeypatch):
    """The runner itself refuses to start beside a live one."""
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    owner = str(uuid.uuid4())
    assert get_state_store().acquire_lease(f"batch:run:{batch.id}", owner, ttl_seconds=60)
    called = []
    monkeypatch.setattr(batch_service, "_run_batch", lambda *a, **k: called.append(1))
    batch_service.run_batch(batch.id, user.id)
    assert called == []
    get_state_store().release_lease(f"batch:run:{batch.id}", owner)


def test_run_batch_reclaims_items_orphaned_by_a_crash(db, user, runner, monkeypatch):
    """A lease-free batch with a stuck ``running`` item is retried, not lost.

    Without the reclaim the item stays ``running`` forever: ``_next_queued``
    only selects ``queued``, so the batch finishes one item short and the
    counters under-report.
    """
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)
    item = _items(db, batch.id)[0]
    item.status = "running"  # a runner died right after claiming it
    batch.status = "running"
    db.commit()
    batch_service.run_batch(batch.id, user.id)
    db.expire_all()
    assert _reload_item(db, item.id).status != "running", "orphaned item was never reclaimed"
    assert _reload_item(db, item.id).status == "pending-approval"
    assert db.query(ApplicationBatch).filter(ApplicationBatch.id == batch.id).first().status == "completed"


def test_a_crashed_run_requeues_the_claimed_item(db, user, runner, monkeypatch):
    """A run that dies mid-item must not strand that item in ``running``.

    ``failed`` is terminal, so a stuck ``running`` item can never be cleared:
    resume is 409, a second dispatch is a no-op, and the UI shows "Running"
    forever. The handler must release the claim before failing the batch.
    """
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="review", job_ids=[job.id],
                                       consent_confirmed=False)

    def boom(*args, **kwargs):
        raise RuntimeError("browser step exploded")

    monkeypatch.setattr(batch_service, "_process_item", boom)
    batch_service.run_batch(batch.id, user.id)

    assert _reload(db, batch.id).status == "failed"
    assert _reload_item(db, _items(db, batch.id)[0].id).status == "queued", \
        "the claimed item was left stranded in running"


# -- validation before truncation ------------------------------------------


def test_unknown_job_past_the_cap_is_still_404(db, user):
    """Truncating to maxItems must not hide a bogus id from validation."""
    job = make_job(db)
    with pytest.raises(HTTPException) as exc:
        batch_service.create_batch(db, user=user, mode="review",
                                   job_ids=[job.id, "00000000-0000-0000-0000-000000000000"],
                                   consent_confirmed=False, max_items=1)
    assert exc.value.status_code == 404
    assert db.query(ApplicationBatch).count() == 0


# -- runner ----------------------------------------------------------------


def test_review_run_prepares_every_item_and_never_submits(db, user, runner, monkeypatch):
    _master_with_email(db, user)
    set_auto_mode(db, user, cap=10)
    jobs = [make_job(db) for _ in range(2)]
    batch = batch_service.create_batch(db, user=user, mode="review",
                                       job_ids=[j.id for j in jobs], consent_confirmed=False)
    open_session = _fake_open({})  # review must never need the browser
    monkeypatch.setattr(batch_service, "_open_browser_session", open_session)

    batch_service.run_batch(batch.id, user.id)

    batch = _reload(db, batch.id)
    assert batch.status == "completed"
    items = _items(db, batch.id)
    assert [i.status for i in items] == ["pending-approval", "pending-approval"]
    assert all(i.application_id for i in items)
    assert open_session.opened == []  # type: ignore[attr-defined]
    apps = db.query(Application).filter(Application.user_id == user.id).all()
    assert {a.status for a in apps} == {"pending-approval"}
    assert all(a.applied_at is None for a in apps)
    assert batch.completed == 2 and batch.applied == 0


def test_daily_cap_stops_the_batch_hard(db, user, runner, artifacts, monkeypatch):
    _master_with_email(db, user)
    settings = set_auto_mode(db, user, cap=2)
    jobs = [make_job(db) for _ in range(4)]
    batch = batch_service.create_batch(db, user=user, mode="auto",
                                       job_ids=[j.id for j in jobs], consent_confirmed=True,
                                       max_items=4)
    monkeypatch.setattr(batch_service, "_open_browser_session",
                        _fake_open({j.id: {"before": _captcha_before(j.url)} for j in jobs}))

    batch_service.run_batch(batch.id, user.id)

    batch = _reload(db, batch.id)
    db.refresh(settings)
    statuses = [i.status for i in _items(db, batch.id)]
    assert batch.status == "paused"
    assert statuses.count("waiting-for-user") == 2
    assert statuses.count("queued") == 2
    assert settings.auto_applied_today == 2  # nothing prepared beyond the cap
    assert db.query(Application).filter(Application.user_id == user.id).count() == 2


def test_pause_then_cancel_stops_between_items(db, user, runner, artifacts, monkeypatch):
    _master_with_email(db, user)
    set_auto_mode(db, user, cap=10)
    jobs = [make_job(db) for _ in range(3)]
    batch = batch_service.create_batch(db, user=user, mode="auto",
                                       job_ids=[j.id for j in jobs], consent_confirmed=True,
                                       max_items=3)

    def pause_during_first_item(run_db, _session, opened_count):
        if opened_count == 1:
            assert run_db.query(ApplicationBatch).filter(
                ApplicationBatch.id == batch.id).first().status == "running"
            get_state_store().set(batch_service._control_key(batch.id), "pause")

    open_session = _fake_open({j.id: {"before": _captcha_before(j.url)} for j in jobs},
                              on_open=pause_during_first_item)
    monkeypatch.setattr(batch_service, "_open_browser_session", open_session)

    batch_service.run_batch(batch.id, user.id)

    batch = _reload(db, batch.id)
    statuses = [i.status for i in _items(db, batch.id)]
    assert batch.status == "paused"
    assert len(open_session.opened) == 1  # type: ignore[attr-defined]
    assert statuses.count("waiting-for-user") == 1
    assert statuses.count("queued") == 2

    cancelled = batch_service.control_batch(db, user=user, batch_id=batch.id, action="cancel")
    assert cancelled.status == "cancelled"
    assert [i.status for i in _items(db, batch.id)] == ["waiting-for-user", "cancelled",
                                                        "cancelled"]


def test_item_states_are_honest_and_counters_match(db, user, runner, artifacts, monkeypatch):
    _master_with_email(db, user)
    settings = set_auto_mode(db, user, cap=10)
    applied_job = make_job(db)
    unknown_job = make_job(db)
    expired_job = make_job(db)
    waiting_job = make_job(db)
    payloads = {
        applied_job.id: {"before": _form_before(applied_job.url),
                         "after": _confirmed_after(applied_job.url)},
        unknown_job.id: {"before": _form_before(unknown_job.url),
                         "after": _vague_after()},
        expired_job.id: {"before": _expired_before(expired_job.url)},
        waiting_job.id: {"before": _captcha_before(waiting_job.url)},
    }
    batch = batch_service.create_batch(
        db, user=user, mode="auto",
        job_ids=[applied_job.id, unknown_job.id, expired_job.id, waiting_job.id],
        consent_confirmed=True, max_items=4)
    monkeypatch.setattr(batch_service, "_open_browser_session", _fake_open(payloads))

    batch_service.run_batch(batch.id, user.id)

    batch = _reload(db, batch.id)
    db.refresh(settings)
    assert batch.status == "completed"
    payload = batch_service.serialize_batch(batch, include_items=True)
    by_job = {item["jobId"]: item for item in payload["items"]}
    assert set(payload) == {"id", "mode", "status", "consentConfirmed", "maxItems", "counts",
                            "createdAt", "updatedAt", "items"}
    assert by_job[applied_job.id]["status"] == "applied"
    assert by_job[unknown_job.id]["status"] == "submission-unknown"
    assert by_job[expired_job.id]["status"] == "expired"
    assert by_job[waiting_job.id]["status"] == "waiting-for-user"
    assert payload["counts"] == {"total": 4, "completed": 4, "readyToSubmit": 0, "applied": 1,
                                 "waitingForUser": 1, "expired": 1, "submissionUnknown": 1,
                                 "failed": 0}
    assert all(item["applicationId"] for item in payload["items"])

    # Only the receipted application is applied; the ambiguous one keeps applied_at None.
    apps = {a.job_id: a for a in db.query(Application).filter(Application.user_id == user.id)}
    assert apps[applied_job.id].status == "applied"
    assert apps[applied_job.id].applied_at is not None
    assert apps[applied_job.id].submission_receipt_json["confirmed"] is True
    assert apps[applied_job.id].submission_receipt_json["reference_number"] == "99881"
    assert apps[unknown_job.id].status == "submission-unknown"
    assert apps[unknown_job.id].applied_at is None
    assert apps[expired_job.id].status == "expired"
    # expired refunds its prepared-application slot: 3 of 4 consumed.
    assert settings.auto_applied_today == 3


def test_item_stays_ready_to_submit_when_the_agent_is_paused(
    db, user, runner, artifacts, monkeypatch
):
    """A paused browser leaves an honest ``ready-to-submit`` item — never ``applied``."""
    from src.plugins.agent.service_loader import load_browser_worker

    _master_with_email(db, user)
    set_auto_mode(db, user, cap=10)
    job = make_job(db)
    batch = batch_service.create_batch(db, user=user, mode="auto", job_ids=[job.id],
                                       consent_confirmed=True, max_items=1)
    paused_exc = load_browser_worker().BrowserPaused

    def open_session(_db, run_user, *, job, application_id):
        session = _FakeSession(user_id=str(run_user.id), job_id=job.id,
                               application_id=str(application_id), current_url=job.url,
                               snapshot_payload=_form_before(job.url))

        def paused():
            raise paused_exc("paused")

        session._require_agent_driving = paused  # type: ignore[method-assign]
        return session, None

    monkeypatch.setattr(batch_service, "_open_browser_session", open_session)

    batch_service.run_batch(batch.id, user.id)

    batch = _reload(db, batch.id)
    item = _items(db, batch.id)[0]
    app = db.query(Application).filter(Application.id == item.application_id).first()
    assert batch.status == "completed"
    assert item.status == "ready-to-submit"
    assert app.status == "ready-to-submit" and app.applied_at is None
    assert batch_service.serialize_batch(batch)["counts"] == {
        "total": 1, "completed": 1, "readyToSubmit": 1, "applied": 0, "waitingForUser": 0,
        "expired": 0, "submissionUnknown": 0, "failed": 0}


def test_single_item_failure_does_not_abort_the_batch(db, user, runner, artifacts, monkeypatch):
    _master_with_email(db, user)
    set_auto_mode(db, user, cap=10)
    first = make_job(db)
    second = make_job(db)
    # An application already exists for the first job → apply_to_job raises 409.
    db.add(Application(id=str(uuid.uuid4()), user_id=user.id, job_id=first.id,
                       status="pending-approval", mode="review"))
    db.commit()
    batch = batch_service.create_batch(
        db, user=user, mode="auto", job_ids=[first.id, second.id], consent_confirmed=True,
        max_items=2)
    monkeypatch.setattr(batch_service, "_open_browser_session",
                        _fake_open({second.id: {"before": _captcha_before(second.url)}}))

    batch_service.run_batch(batch.id, user.id)

    batch = _reload(db, batch.id)
    by_job = {i.job_id: i for i in _items(db, batch.id)}
    assert batch.status == "completed"
    assert by_job[first.id].status == "failed"
    assert "already exists" in (by_job[first.id].detail or "")
    assert by_job[second.id].status == "waiting-for-user"
    assert batch.failed == 1 and batch.waiting_for_user == 1


def test_job_problems_passes_user_currency_and_fx_to_check_profile_rules(db, user, monkeypatch):
    from datetime import UTC, datetime

    from src.core import fx as fx_mod
    from src.models.models import Settings

    s = db.query(Settings).filter(Settings.user_id == user.id).first()
    if s is None:
        s = Settings(
            id=str(uuid.uuid4()),
            user_id=user.id,
            mode="auto",
            salary_min=100_000,
            currency="USD",
            locale="en-US",
            allow_auto_apply_undisclosed_salary=True,
        )
        db.add(s)
    else:
        s.salary_min = 100_000
        s.currency = "USD"
        s.locale = "en-US"
        s.allow_auto_apply_undisclosed_salary = True
    db.commit()

    monkeypatch.setattr(
        fx_mod,
        "get_rates",
        lambda base="USD": fx_mod.FxRates(
            base="USD",
            rates={"USD": 1.0, "EUR": 0.5},
            as_of="2026-12-10",
            source="test",
            fetched_at=datetime.now(UTC),
        ),
    )

    eur_high = make_job(
        db,
        title="Backend Engineer",
        salary_currency="EUR",
        salary_min=55_000,
        salary_max=60_000,  # 60,000 EUR -> 120,000 USD >= 100,000 USD floor
        salary_disclosed=True,
    )
    eur_low = make_job(
        db,
        title="Backend Engineer",
        salary_currency="EUR",
        salary_min=35_000,
        salary_max=40_000,  # 40,000 EUR -> 80,000 USD < 100,000 USD floor
        salary_disclosed=True,
    )
    unknown_ccy = make_job(
        db,
        title="Backend Engineer",
        salary_currency=None,
        salary_min=120_000,
        salary_max=150_000,
        salary_disclosed=True,
    )

    assert batch_service._job_problems(db, user, eur_high, s, None, "auto") == []
    assert "salary-below-floor" in batch_service._job_problems(db, user, eur_low, s, None, "auto")
    assert "salary-floor-unverified" in batch_service._job_problems(db, user, unknown_ccy, s, None, "auto")


def test_submit_with_browser_keeps_resumable_sessions_and_passes_dry_run_false(
    db, user, runner, artifacts, monkeypatch
):
    from src.plugins.agent import browser_store

    _master_with_email(db, user)
    set_auto_mode(db, user, cap=10)

    waiting_job = make_job(db)
    applied_job = make_job(db)
    payloads = {
        waiting_job.id: {"before": _captcha_before(waiting_job.url)},
        applied_job.id: {
            "before": _form_before(applied_job.url),
            "after": _confirmed_after(applied_job.url),
        },
    }
    closed_runs: list[str] = []
    monkeypatch.setattr(browser_store, "close_session", lambda rid: closed_runs.append(rid))

    opened = []

    def _open_with_unique_run(_db, run_user, *, job, application_id):
        sess = _FakeSession(
            user_id=str(run_user.id),
            job_id=job.id,
            application_id=str(application_id),
            run_id=f"run-{job.id}",
            current_url=job.url,
            snapshot_payload=payloads[job.id]["before"],
            after_submit_payload=payloads[job.id].get("after"),
        )
        opened.append(sess)
        return sess, None

    monkeypatch.setattr(batch_service, "_open_browser_session", _open_with_unique_run)
    batch = batch_service.create_batch(
        db,
        user=user,
        mode="auto",
        job_ids=[waiting_job.id, applied_job.id],
        consent_confirmed=True,
        max_items=2,
    )
    batch_service.run_batch(batch.id, user.id)

    assert f"run-{waiting_job.id}" not in closed_runs
    assert f"run-{applied_job.id}" in closed_runs

    # Verify real _open_browser_session passes dry_run=False.
    captured_kwargs: dict[str, Any] = {}

    class _SpySession:
        def __init__(self, **kw):
            captured_kwargs.update(kw)
            self.run_id = "spy-run"
            self.user_id = kw["user_id"]
            self.control = "agent"
            self.paused = False

        def set_control_reader(self, _fn):
            pass

        def start(self, *_a, **_kw):
            pass

    monkeypatch.undo()
    monkeypatch.setattr(
        batch_service,
        "load_browser_worker",
        lambda: type("_Mod", (), {"BrowserSession": _SpySession})(),
    )
    monkeypatch.setattr(
        "src.plugins.agent.runner._resolve_resume_artifact_path",
        lambda *_a, **_kw: None,
    )
    batch_service._open_browser_session(db, user, job=waiting_job, application_id="app-1")
    assert captured_kwargs.get("dry_run") is False
    browser_store.close_session("spy-run")


def test_create_batch_idempotency_key_returns_existing_batch(db, user):
    job = make_job(db)
    first = batch_service.create_batch(
        db,
        user=user,
        mode="review",
        job_ids=[job.id],
        consent_confirmed=False,
        idempotency_key="batch-idem-1",
    )
    second = batch_service.create_batch(
        db,
        user=user,
        mode="review",
        job_ids=[job.id],
        consent_confirmed=False,
        idempotency_key="batch-idem-1",
    )
    assert second.id == first.id
    assert db.query(ApplicationBatch).filter(ApplicationBatch.user_id == user.id).count() == 1

    # Different user may reuse the same idempotency key independently.
    other = User(id=str(uuid.uuid4()), email="idem-other@example.com", name="Other")
    db.add(other)
    db.commit()
    other_batch = batch_service.create_batch(
        db,
        user=other,
        mode="review",
        job_ids=[job.id],
        consent_confirmed=False,
        idempotency_key="batch-idem-1",
    )
    assert other_batch.id != first.id
    assert db.query(ApplicationBatch).count() == 2


def test_batch_auto_tailor_fallback_and_tamper_detection(db, user, runner, monkeypatch):
    import hashlib

    _master_with_email(db, user)
    set_auto_mode(db, user, cap=10)
    ok_job = make_job(db, title="Python Developer", description="Build APIs with Python and SQL.")
    tampered_job = make_job(db, title="Tampered Role", description="Python role.")

    # Pre-seed a tampered TailoringArtifact for tampered_job.
    tampered_run = TailoringRun(
        id=str(uuid.uuid4()),
        user_id=user.id,
        job_id=tampered_job.id,
        kind="resume",
        status="ready",
    )
    db.add(tampered_run)
    db.flush()
    db.add(
        TailoringArtifact(
            id=str(uuid.uuid4()),
            run_id=tampered_run.id,
            user_id=user.id,
            job_id=tampered_job.id,
            version=1,
            kind="resume",
            content_json='{"name":"tampered"}',
            sha256=hashlib.sha256(b'{"name":"original"}').hexdigest(),
        )
    )
    db.commit()

    batch = batch_service.create_batch(
        db,
        user=user,
        mode="review",
        job_ids=[ok_job.id, tampered_job.id],
        consent_confirmed=False,
    )
    batch_service.run_batch(batch.id, user.id)

    by_job = {i.job_id: i for i in _items(db, batch.id)}
    assert by_job[ok_job.id].status == "pending-approval"
    tailored = (
        db.query(Resume)
        .filter(Resume.user_id == user.id, Resume.job_id == ok_job.id, Resume.kind == "tailored")
        .first()
    )
    assert tailored is not None
    assert tailored.content.get("tailored_for") == "Python Developer"
    ok_art = (
        db.query(TailoringArtifact)
        .filter(TailoringArtifact.user_id == user.id, TailoringArtifact.job_id == ok_job.id)
        .first()
    )
    assert ok_art is not None
    assert ok_art.sha256 == hashlib.sha256(ok_art.content_json.encode("utf-8")).hexdigest()

    assert by_job[tampered_job.id].status == "failed"
    assert "checksum" in (by_job[tampered_job.id].detail or "").lower()


def test_batch_item_actions_and_scoping(client, db, user):
    from _helpers import HEADERS

    job = make_job(db)
    batch = batch_service.create_batch(
        db,
        user=user,
        mode="review",
        job_ids=[job.id],
        consent_confirmed=False,
    )
    item = _items(db, batch.id)[0]

    bad_action = client.post(
        f"/api/v1/applications/batches/{batch.id}/items/{item.id}/explode",
        headers=HEADERS,
    )
    assert bad_action.status_code == 400

    approved = client.post(
        f"/api/v1/applications/batches/{batch.id}/items/{item.id}/approve",
        headers=HEADERS,
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "ready-to-submit"

    skipped = client.post(
        f"/api/v1/applications/batches/{batch.id}/items/{item.id}/skip",
        headers=HEADERS,
    )
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["status"] == "cancelled"

    retried = client.post(
        f"/api/v1/applications/batches/{batch.id}/items/{item.id}/retry",
        headers=HEADERS,
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "queued"

    missing_item = client.post(
        f"/api/v1/applications/batches/{batch.id}/items/{uuid.uuid4()}/skip",
        headers=HEADERS,
    )
    assert missing_item.status_code == 404

    other = User(id=str(uuid.uuid4()), email=f"other-bi-{uuid.uuid4()}@example.com")
    db.add(other)
    db.commit()
    other_batch = batch_service.create_batch(
        db,
        user=other,
        mode="review",
        job_ids=[job.id],
        consent_confirmed=False,
    )
    other_item = _items(db, other_batch.id)[0]
    cross = client.post(
        f"/api/v1/applications/batches/{other_batch.id}/items/{other_item.id}/skip",
        headers=HEADERS,
    )
    assert cross.status_code == 404

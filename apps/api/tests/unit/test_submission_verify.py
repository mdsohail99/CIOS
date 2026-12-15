"""Unit tests for conservative submission readiness & receipt verification."""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

import pytest

from src.plugins.agent.service_loader import load_browser_worker, load_service_module


def _load_verify_modules():
    fd = load_service_module(
        "cios_form_decoder", "services/browser-worker/src/form_decoder.py"
    )
    sv = load_service_module(
        "cios_submission_verify", "services/browser-worker/src/submission_verify.py"
    )
    return fd, sv


_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@dataclass
class _FakeLocator:
    page: _FakePage
    selector: str
    found: bool = True

    @property
    def first(self) -> _FakeLocator:
        return self

    def count(self) -> int:
        return 1 if self.found else 0

    def click(self, *, timeout: int = 5000) -> None:
        _ = timeout
        self.page.session.click_count += 1
        self.page.session.clicked_selectors.append(self.selector)
        self.page.session.submitted = True


class _FakePage:
    def __init__(self, session: _FakeSubmitSession):
        self.session = session

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector, found=self.session.submit_button_present)

    def evaluate(self, script: str, _arg: Any = None) -> dict[str, Any]:
        if "ancestorsVisible" in script:
            return self.session.after_payload if self.session.submitted else self.session.before_payload
        return {}

    def screenshot(self) -> bytes:
        return _PNG_BYTES


@dataclass
class _FakeSubmitSession:
    before_payload: dict[str, Any]
    after_payload: dict[str, Any]
    current_url: str = "https://boards.greenhouse.io/acme/jobs/123"
    paused: bool = False
    control: str = "agent"
    submit_button_present: bool = True
    submitted: bool = False
    click_count: int = 0
    clicked_selectors: list[str] = field(default_factory=list)
    raise_on_drive: Exception | None = None

    def __post_init__(self) -> None:
        self._page = _FakePage(self)

    def _require_agent_driving(self) -> None:
        if self.raise_on_drive is not None:
            raise self.raise_on_drive
        mod = load_browser_worker()
        if self.paused:
            raise mod.BrowserPaused("paused")
        if self.control != "agent":
            raise mod.BrowserUserControl("user took over")

    def _run_on_browser_thread(self, fn: Any) -> Any:
        return fn(self._page)


def test_incomplete_fields_detects_missing_required_and_cross_origin_frames():
    fd, sv = _load_verify_modules()
    snap = fd.PageSnapshot(
        url="https://jobs.lever.co/acme/1",
        fields=[
            {"label": "Full Name", "type": "text", "required": True, "value": "", "visible": True},
            {"label": "Resume", "type": "file", "required": True, "files": [], "visible": True},
            {"label": "Privacy Consent", "type": "checkbox", "required": True, "checked": False, "visible": True},
            {"label": "Work Rights", "name": "wr", "type": "radio", "required": True, "checked": False, "visible": True},
            {"label": "Portfolio", "type": "url", "invalid": True, "validation_message": "Invalid URL", "visible": True},
        ],
        cross_origin_frames=1,
    )
    problems = sv.incomplete_fields(snap)
    labels = {p["label"] for p in problems}
    assert "Full Name" in labels
    assert "Resume" in labels
    assert "Privacy Consent" in labels
    assert "Work Rights" in labels
    assert "Portfolio" in labels
    assert "Embedded form" in labels

    # Complete required fields (including sibling radio checked) + zero frames -> clean.
    complete_snap = fd.PageSnapshot(
        url="https://jobs.lever.co/acme/1",
        fields=[
            {"label": "Full Name", "type": "text", "required": True, "value": "Ada", "visible": True},
            {"label": "Resume", "type": "file", "required": True, "files": ["cv.pdf"], "visible": True},
            {"label": "Privacy Consent", "type": "checkbox", "required": True, "checked": True, "visible": True},
            {"label": "Yes", "name": "wr", "type": "radio", "required": True, "checked": False, "visible": True},
            {"label": "No", "name": "wr", "type": "radio", "required": True, "checked": True, "visible": True},
        ],
        cross_origin_frames=0,
    )
    assert sv.incomplete_fields(complete_snap) == []


@pytest.mark.parametrize(
    "bad_receipt",
    [None, {}, {"confirmed": False}, {"confirmed": 1}, {"confirmed": "yes"}, {"confirmed": "true"}],
)
def test_confirmed_receipt_rejects_truthy_non_bools(bad_receipt):
    _fd, sv = _load_verify_modules()
    assert sv.confirmed_receipt(bad_receipt) is False
    assert sv.confirmed_receipt({"confirmed": True}) is True


def test_acceptance_receipt_positive_ref_ambiguous_and_rejection_cases():
    fd, sv = _load_verify_modules()
    before = fd.PageSnapshot(
        url="https://boards.greenhouse.io/acme/jobs/1",
        body_text="Review your application before submitting.",
        fields=[{"label": "Email", "type": "email", "required": True, "value": "a@b.com", "visible": True}],
    )

    after_ok = fd.PageSnapshot(
        url="https://boards.greenhouse.io/acme/jobs/1/confirmation",
        body_text="Thank you for applying! Your application has been submitted. Ref #GH-90210.",
        fields=[],
    )
    ok_receipt = sv.acceptance_receipt(before, after_ok)
    assert sv.confirmed_receipt(ok_receipt) is True
    assert ok_receipt is not None
    assert ok_receipt["outcome"] == "applied"
    assert ok_receipt["reference_number"] == "GH-90210"

    after_ref_colon = fd.PageSnapshot(
        url="https://jobs.lever.co/acme/submitted",
        body_text="We have received your application. Reference: ABC-123.",
        fields=[],
    )
    colon_receipt = sv.acceptance_receipt(before, after_ref_colon)
    assert sv.confirmed_receipt(colon_receipt) is True
    assert colon_receipt is not None
    assert colon_receipt["reference_number"] == "ABC-123"

    # Refuses ambiguous strings & process prose
    for ambiguous_text in (
        "Your application is complete.",
        "An application received after the deadline will not be reviewed.",
        "Thank you for your interest in Acme.",
        "Your application was sent.",
    ):
        ambig = fd.PageSnapshot(
            url="https://boards.greenhouse.io/acme/jobs/1/thanks",
            body_text=ambiguous_text,
            fields=[],
        )
        assert sv.acceptance_receipt(before, ambig) is None

    # Unchanged static DOM (even with affirmative text already present) must return None.
    same_after = fd.PageSnapshot(
        url=after_ok.url,
        body_text=after_ok.body_text,
        fields=[],
    )
    assert sv.acceptance_receipt(after_ok, same_after) is None

    # Explicit validation/submission error copy returns rejected=True, confirmed=False.
    err_snap = fd.PageSnapshot(
        url=before.url,
        body_text="Submission failed: please correct the highlighted fields.",
        fields=[],
    )
    err_receipt = sv.acceptance_receipt(before, err_snap)
    assert err_receipt is not None
    assert err_receipt["confirmed"] is False
    assert err_receipt["rejected"] is True
    assert err_receipt["outcome"] == "submission-unknown"


def test_validated_submit_confirmed_vs_ambiguous_vs_blocked():
    _fd, sv = _load_verify_modules()
    assert sv._validated_submit is sv.validated_submit

    ready_before = {
        "url": "https://boards.greenhouse.io/acme/jobs/9",
        "title": "Review",
        "body_text": "Review your application and press Submit.",
        "fields": [{"label": "Email", "type": "email", "required": True, "value": "ada@example.com", "visible": True}],
        "buttons": [{"tag": "button", "type": "submit", "text": "Submit Application", "visible": True}],
    }

    # 1. Affirmative employer receipt -> confirmed=True, outcome="applied", Ref # & PNG bytes.
    ok_session = _FakeSubmitSession(
        before_payload=ready_before,
        after_payload={
            "url": "https://boards.greenhouse.io/acme/jobs/9/confirmation",
            "title": "Submitted",
            "body_text": "Application received! Confirmation #CONF-4455.",
            "fields": [],
            "buttons": [],
        },
    )
    ok_res = sv.validated_submit(ok_session, wait_seconds=0.1, poll_interval=0.01)
    assert ok_session.click_count == 1
    assert sv.confirmed_receipt(ok_res) is True
    assert ok_res["outcome"] == "applied"
    assert ok_res["reference_number"] == "CONF-4455"
    assert ok_res["screenshot_bytes"] == _PNG_BYTES

    # 2. Silent redirect / ambiguous DOM timeout -> confirmed=False, outcome="submission-unknown".
    ambig_session = _FakeSubmitSession(
        before_payload=ready_before,
        after_payload={
            "url": "https://acme.example.com/careers",
            "title": "Careers",
            "body_text": "Thank you for your interest in joining Acme.",
            "fields": [],
            "buttons": [],
        },
    )
    ambig_res = sv.validated_submit(ambig_session, wait_seconds=0.05, poll_interval=0.01)
    assert ambig_session.click_count == 1
    assert sv.confirmed_receipt(ambig_res) is False
    assert ambig_res["outcome"] == "submission-unknown"
    assert ambig_res["screenshot_bytes"] == _PNG_BYTES

    # 3. Missing required field -> refuses BEFORE clicking Submit.
    missing_session = _FakeSubmitSession(
        before_payload={
            **ready_before,
            "fields": [{"label": "Phone", "type": "text", "required": True, "value": "", "visible": True}],
        },
        after_payload={},
    )
    missing_res = sv.validated_submit(missing_session, wait_seconds=0.05)
    assert missing_session.click_count == 0
    assert missing_res["confirmed"] is False
    assert missing_res["outcome"] == "waiting-for-user"
    assert missing_res["reason"] == "incomplete_required_fields"

    # 4. User takeover / paused -> refuses BEFORE clicking Submit.
    for state_kwargs in ({"control": "user"}, {"paused": True}):
        blocked = _FakeSubmitSession(
            before_payload=ready_before,
            after_payload={},
            **state_kwargs,
        )
        blocked_res = sv.validated_submit(blocked, wait_seconds=0.05)
        assert blocked.click_count == 0
        assert blocked_res["confirmed"] is False
        assert blocked_res["outcome"] == "waiting-for-user"
        assert blocked_res["reason"] == "browser_not_agent_driven"


def test_acceptance_receipt_handles_collapsed_single_line_confirmation_text():
    fd, sv = _load_verify_modules()
    before = fd.PageSnapshot(
        url="https://careers.northstar.example/job-auto-ok",
        body_text="Northstar Labs Review your application Submit Application",
        fields=[{"label": "Email", "type": "email", "required": True, "value": "ada@example.com", "visible": True}],
    )
    after_collapsed = fd.PageSnapshot(
        url="https://careers.northstar.example/job-auto-ok",
        body_text=(
            "Northstar Labs \u2014 Application received \u2014 Ref #12345 "
            "Your candidate packet has been logged for review."
        ),
        fields=[],
    )
    receipt = sv.acceptance_receipt(before, after_collapsed)
    assert sv.confirmed_receipt(receipt) is True
    assert receipt is not None
    assert receipt["reference_number"] == "12345"

    # Guard rejects process sentences ("an/the/each/any/every/letter+space application received/submitted...")
    for blocked_text in (
        "Northstar Labs Portal Please note an application received after the deadline will wait.",
        "Northstar Labs Portal Status check: the application received yesterday is still queued.",
        "Northstar Labs Confirmation Application received prose without separator.",
        "Each application received will be reviewed by our hiring committee.",
        "Any application submitted without a resume is incomplete.",
        "Every application received after Friday is deferred to next quarter.",
        "No application submitted here is shared with third parties.",
    ):
        ambig = fd.PageSnapshot(
            url="https://careers.northstar.example/job-auto-ok",
            body_text=blocked_text,
            fields=[],
        )
        assert sv.acceptance_receipt(before, ambig) is None, blocked_text

    # Standalone confirmation headline preceded by punctuation still matches.
    for ok_text in (
        "Application received!",
        "Status: Application submitted.",
        "Done. Application received — Ref #X99.",
    ):
        snap_ok = fd.PageSnapshot(
            url="https://careers.northstar.example/job-auto-ok",
            body_text=ok_text,
            fields=[],
        )
        res = sv.acceptance_receipt(before, snap_ok)
        assert sv.confirmed_receipt(res) is True, ok_text


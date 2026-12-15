"""Decoupled golden V2 contract tests loaded strictly from JSON fixtures.

All fixtures live under ``apps/api/tests/fixtures/v2_golden/`` so CI runs
without access to any external legacy repository.
"""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from src.plugins.agent.service_loader import load_service_module
from src.plugins.agent.services import playbook
from src.plugins.jobs.services import job_quality, strategy
from src.plugins.resume.services import doc_export, document_quality, master_builder
from src.services import calendar, gmail_sync, matching
from src.services.email_sync.base import RawEmail
from src.services.email_sync.parser import EmailParser

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "v2_golden"
REPO_ROOT = Path(__file__).resolve().parents[4]
SEARCH_ROOT = REPO_ROOT / "services" / "search"


def _load_fixture(filename: str) -> dict[str, Any]:
    path = FIXTURES_DIR / filename
    return json.loads(path.read_text(encoding="utf-8"))


def _load_browser_modules() -> tuple[Any, Any, Any]:
    fd = load_service_module(
        "cios_form_decoder", "services/browser-worker/src/form_decoder.py"
    )
    sv = load_service_module(
        "cios_submission_verify", "services/browser-worker/src/submission_verify.py"
    )
    af = load_service_module(
        "cios_ats_fingerprint", "services/browser-worker/src/ats_fingerprint.py"
    )
    return fd, sv, af


def _load_search_plugins() -> tuple[Any, Any]:
    search_str = str(SEARCH_ROOT)
    if search_str not in sys.path:
        sys.path.insert(0, search_str)
    from cios_search.plugins.bayt import plugin as bayt_plugin
    from cios_search.plugins.direct import plugin as direct_plugin

    return direct_plugin, bayt_plugin


TAILORING = _load_fixture("tailoring_contracts.json")
RECEIPTS = _load_fixture("submission_receipt_contracts.json")
SEARCH_STRATEGY = _load_fixture("search_and_strategy_contracts.json")
EMAIL_ICS = _load_fixture("email_and_ics_contracts.json")
BROWSER_ATS = _load_fixture("browser_and_ats_contracts.json")


# ---------------------------------------------------------------------------
# 1. Tailoring, Master Builder & Doc Export contracts
# ---------------------------------------------------------------------------


def test_tailoring_constants_and_budgets_match_golden() -> None:
    assert document_quality.EVIDENCE_SCORE_SCALE == TAILORING["evidence_score_scale"]
    assert document_quality.STRUCTURE_GRACE == TAILORING["structure_grace"]
    assert document_quality.LENGTH_GRACE == TAILORING["length_grace"]
    assert document_quality.RESUME_MIN_WORDS == TAILORING["resume_min_words"]
    assert document_quality.RESUME_MAX_WORDS == TAILORING["resume_max_words"]
    assert document_quality.COVER_MIN_WORDS == TAILORING["cover_min_words"]
    assert document_quality.COVER_MAX_WORDS == TAILORING["cover_max_words"]

    assert set(TAILORING["v2_forbidden_openers"]).issubset(
        set(document_quality.FORBIDDEN_OPENERS)
    )
    assert document_quality.FORBIDDEN_OPENERS == TAILORING["forbidden_openers"]
    assert document_quality.FORBIDDEN_BUZZWORDS == TAILORING["forbidden_buzzwords"]
    assert document_quality.RESUME_FORBIDDEN_PHRASES == TAILORING["resume_forbidden_phrases"]
    assert document_quality.ABSOLUTE_CLAIM_WATCHWORDS == TAILORING["absolute_claim_watchwords"]

    # Master builder inherits the exact same forbidden lists.
    assert master_builder._BANNED_FILLER_PHRASES == tuple(TAILORING["forbidden_buzzwords"])
    assert master_builder._BANNED_COVER_OPENERS == tuple(TAILORING["forbidden_openers"])


@pytest.mark.parametrize("case", TAILORING["evidence_score_cases"])
def test_evidence_score_normalization_golden(case: dict[str, Any]) -> None:
    result = document_quality.normalize_evidence_score(case["raw"], scale=case["scale"])
    assert result == case["expected"]


@pytest.mark.parametrize("placeholder", TAILORING["unfilled_placeholders"]["resume"])
def test_resume_rejects_unfilled_placeholders(placeholder: str) -> None:
    text = f"{TAILORING['master_resume']}\nApplied for {placeholder}.\n"
    report = document_quality.assess_document(
        document_type="resume",
        candidate_text=text,
        master_text=TAILORING["master_resume"],
    )
    codes = {i.code for i in report.hard_issues}
    assert "UNFILLED_PLACEHOLDER" in codes
    assert report.publishable is False


@pytest.mark.parametrize("placeholder", TAILORING["unfilled_placeholders"]["cover"])
def test_cover_rejects_unfilled_placeholders(placeholder: str) -> None:
    text = f"{TAILORING['master_cover']}\nRegarding {placeholder}.\n"
    report = document_quality.assess_document(
        document_type="cover",
        candidate_text=text,
        master_text=TAILORING["master_cover"],
        target_company="Bright Vision Technologies",
        target_role="Senior Backend Developer",
    )
    codes = {i.code for i in report.hard_issues}
    assert "UNFILLED_PLACEHOLDER" in codes
    assert report.publishable is False


def test_malformed_midline_heading_and_export_parity_golden() -> None:
    bad_report = document_quality.assess_document(
        document_type="resume",
        candidate_text=TAILORING["malformed_heading_sample"],
    )
    assert "MALFORMED_HEADING" in {i.code for i in bad_report.hard_issues}
    assert bad_report.publishable is False

    clean_report = document_quality.assess_document(
        document_type="resume",
        candidate_text=TAILORING["master_resume"],
        master_text=TAILORING["master_resume"],
        exported_text=TAILORING["docx_style_text"],
        evidence_score=10.0,
    )
    assert clean_report.export_parity is True
    assert clean_report.evidence_coverage_percent == 10.0
    assert clean_report.publishable is True


def test_doc_export_dimensions_match_golden() -> None:
    spec = SEARCH_STRATEGY["doc_export"]
    assert doc_export.FONT == spec["font"]
    assert doc_export.PAGE_W == spec["page_w_mm"]
    assert doc_export.PAGE_H == spec["page_h_mm"]
    assert doc_export.MARGIN_LR == spec["margin_lr_mm"]
    assert doc_export.MARGIN_TB == spec["margin_tb_mm"]
    assert round(doc_export.CONTENT_W, 1) == spec["content_w_mm"]


# ---------------------------------------------------------------------------
# 2. Submission Receipt Matcher contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("copy", RECEIPTS["accept_cases"])
def test_submission_receipt_accepts_confirmed_copy(copy: str) -> None:
    fd, sv, _ = _load_browser_modules()
    before = fd.PageSnapshot(url="https://jobs.example/apply", title="Apply", body_text=RECEIPTS["before_body"])
    after = fd.PageSnapshot(url="https://jobs.example/apply", title="Apply", body_text=copy)
    receipt = sv.acceptance_receipt(before, after)
    assert receipt is not None, copy
    assert receipt["confirmed"] is True, copy


@pytest.mark.parametrize("copy", RECEIPTS["refuse_cases"])
def test_submission_receipt_refuses_ambiguous_or_prose_traps(copy: str) -> None:
    fd, sv, _ = _load_browser_modules()
    before = fd.PageSnapshot(url="https://jobs.example/apply", title="Apply", body_text=RECEIPTS["before_body"])
    after = fd.PageSnapshot(url="https://jobs.example/apply", title="Apply", body_text=copy)
    assert sv.acceptance_receipt(before, after) is None, copy


def test_submission_receipt_rejection_and_unchanged_page() -> None:
    fd, sv, _ = _load_browser_modules()
    before = fd.PageSnapshot(url="https://jobs.example/apply", title="Apply", body_text=RECEIPTS["before_body"])
    rejected_after = fd.PageSnapshot(
        url="https://jobs.example/apply", title="Apply", body_text=RECEIPTS["rejection_copy"]
    )
    receipt = sv.acceptance_receipt(before, rejected_after)
    assert receipt is not None
    assert receipt["confirmed"] is False
    assert receipt.get("rejected") is True
    assert RECEIPTS["unchanged_page_is_never_receipt"] is True
    assert sv.acceptance_receipt(before, before) is None


# ---------------------------------------------------------------------------
# 3. Matching, Strategy, Job Quality & Search Plugins (Direct/Workday, Bayt)
# ---------------------------------------------------------------------------


def test_matching_5part_weights_and_strategy_thresholds_match_golden() -> None:
    weights = dict(matching._COMPONENT_WEIGHTS)
    assert weights == SEARCH_STRATEGY["matching_weights"]
    assert sum(weights.values()) == 100

    strat = SEARCH_STRATEGY["strategy"]
    assert strategy.APPLY_NOW_THRESHOLD == strat["apply_now_threshold"]
    assert strategy.HOLD_THRESHOLD == strat["hold_threshold"]
    assert strategy.MIN_EVIDENCE_COVERAGE == strat["min_evidence_coverage"]
    assert strategy.MAX_HOLD_DAYS == strat["max_hold_days"]

    # High match held below evidence floor (45%).
    held = strategy.compute_apply_strategy(85.0, evidence_coverage=strat["min_evidence_coverage"] - 1.0)
    assert held["label"] == "hold"


@pytest.mark.parametrize("case", SEARCH_STRATEGY["workday_url_cases"])
def test_workday_url_parsing_golden(case: dict[str, Any]) -> None:
    direct_plugin, _ = _load_search_plugins()
    assert direct_plugin.parse_workday_url(case["url"]) == case["expected"]


@pytest.mark.parametrize("case", SEARCH_STRATEGY["workday_posting_cases"])
def test_workday_posting_site_prefix_golden(case: dict[str, Any]) -> None:
    direct_plugin, _ = _load_search_plugins()
    job = direct_plugin.parse_workday_posting(
        case["raw"],
        company=case["company"],
        tenant=case["tenant"],
        site=case["site"],
        host=case["host"],
    )
    assert job["url"] == case["expected_url"]


@pytest.mark.parametrize("case", SEARCH_STRATEGY["bayt_url_cases"])
def test_bayt_search_url_keywords_param_golden(case: dict[str, Any]) -> None:
    _, bayt_plugin = _load_search_plugins()
    assert bayt_plugin.build_search_url(case["query"], case["location"]) == case["expected_url"]


@pytest.mark.parametrize("desc", SEARCH_STRATEGY["sponsorship_cases"]["positive_blocked"])
def test_job_quality_sponsorship_positive_blocked(desc: str) -> None:
    res = job_quality.classify_sponsorship({"description": desc}, {"requires_sponsorship": True})
    assert "visa-mismatch" in res, desc
    # Conservative unknown profile must also block.
    res_unknown = job_quality.classify_sponsorship({"description": desc}, None)
    assert "visa-mismatch" in res_unknown, desc
    # Explicit waiver disables blocker.
    res_waived = job_quality.classify_sponsorship({"description": desc}, {"requires_sponsorship": False})
    assert res_waived == {}, desc


@pytest.mark.parametrize("desc", SEARCH_STRATEGY["sponsorship_cases"]["negative_allowed"])
def test_job_quality_sponsorship_negative_allowed(desc: str) -> None:
    res = job_quality.classify_sponsorship({"description": desc}, {"requires_sponsorship": True})
    assert res == {}, desc


# ---------------------------------------------------------------------------
# 4. Email Classification & RFC 5545 ICS Parsing contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sample",
    [
        pytest.param(
            s,
            id=s["id"],
            marks=(
                pytest.mark.xfail(strict=True, reason=s["known_mismatch"])
                if not s.get("strict", True)
                else ()
            ),
        )
        for s in EMAIL_ICS["email_samples"]
    ],
)
def test_email_classification_golden(sample: dict[str, Any]) -> None:
    kind, _conf = gmail_sync.classify_email(
        sample["subject"], sample["sender"], sample["body"]
    )
    assert kind == sample["expected_kind"]

    parsed = EmailParser().parse(
        RawEmail(
            provider="gmail",
            external_id=sample["id"],
            sender=sample["sender"],
            subject=sample["subject"],
            body_text=sample["body"],
            received_at=datetime(2026, 7, 20, 12, 0, tzinfo=UTC),
        )
    )
    assert parsed.kind == sample["expected_kind"]


@pytest.mark.parametrize("sample", EMAIL_ICS["ics_samples"], ids=lambda s: s["name"])
def test_ics_parsing_golden(sample: dict[str, Any]) -> None:
    events = calendar.parse_ics_events(sample["ics"])
    assert len(events) == 1
    ev = events[0]
    exp = sample["expected"]
    assert ev["uid"] == exp["uid"]
    assert ev["summary"] == exp["summary"]
    assert ev["tzid"] == exp["tzid"]
    assert ev["all_day"] is exp["all_day"]
    assert ev["floating"] is exp["floating"]
    assert ev["starts_at"] is not None
    assert ev["ends_at"] is not None
    assert ev["starts_at"].isoformat().startswith(exp["starts_at_iso_prefix"])
    assert ev["ends_at"].isoformat().startswith(exp["ends_at_iso_prefix"])
    assert ev["meeting_link"] == exp["meeting_link"]
    if "duration_seconds" in exp:
        assert ev["duration_seconds"] == exp["duration_seconds"]


# ---------------------------------------------------------------------------
# 5. ATS Fingerprint, Form Decoder & Playbook PII Refusal contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", BROWSER_ATS["ats_cases"])
def test_ats_fingerprint_matrix_golden(case: dict[str, Any]) -> None:
    _, _, af = _load_browser_modules()
    assert af.identify_ats(case["url"], case["html"]) == case["expected"]


@pytest.mark.parametrize("case", BROWSER_ATS["normalize_yesno_cases"])
def test_normalize_yesno_for_options_golden(case: dict[str, Any]) -> None:
    fd, _, _ = _load_browser_modules()
    assert fd.normalize_yesno_for_options(case["value"], case["options"]) == case["expected"]


@pytest.mark.parametrize("case", BROWSER_ATS["file_input_selector_cases"])
def test_build_file_input_selector_golden(case: dict[str, Any]) -> None:
    fd, _, _ = _load_browser_modules()
    selector, frame_index = fd.build_file_input_selector(case["field"])
    assert selector == case["expected_selector"]
    assert frame_index == case["expected_frame"]


@pytest.mark.parametrize("case", BROWSER_ATS["playbook_pii_refusal_cases"])
def test_playbook_refuses_pii_and_unsafe_rules_golden(case: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        playbook._assert_safe_playbook_rule(
            ats_family="greenhouse",
            rule_key=case["rule_key"],
            rule_payload=case["payload"],
        )

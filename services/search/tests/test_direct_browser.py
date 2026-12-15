"""Unit tests for the read-only headless SPA reader (``plugins/direct/browser.py``)."""
from __future__ import annotations

import builtins
from pathlib import Path

import httpx
import pytest

from cios_search.plugins.direct import browser as browser_mod
from cios_search.plugins.direct.browser import (
    MAX_JOBS_CAP,
    MAX_TIMEOUT_MS,
    ax_nodes_to_anchors,
    detect_block_reason,
    extract_listing,
    fetch_agentic_portal_jobs,
    normalize_listing,
)
from cios_search.plugins.direct.plugin import DirectPlugin


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://careers.example.com/jobs",
        "http://127.0.0.1/careers",
        "http://localhost/careers",
        "https://10.0.0.5/jobs",
        "https://192.168.1.10/jobs",
        "http://169.254.169.254/latest/meta-data/",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://[::1]/careers",
    ],
)
def test_ssrf_rejects_private_loopback_metadata_and_non_http_schemes(url: str) -> None:
    called = False

    def _fetcher(_url: str, _timeout: int) -> dict:
        nonlocal called
        called = True
        return {"url": _url, "anchors": []}

    jobs, reason = fetch_agentic_portal_jobs(url, query="engineer", page_fetcher=_fetcher)
    assert jobs == []
    assert reason is not None and reason.startswith("ssrf_blocked:")
    assert called is False


def test_ssrf_rejects_private_redirect_final_url() -> None:
    jobs, reason = fetch_agentic_portal_jobs(
        "https://careers.example.com/",
        page_fetcher=lambda _url, _t: {
            "url": "http://127.0.0.1:8080/internal",
            "anchors": [{"href": "/jobs/123", "label": "Backend Engineer"}],
        },
    )
    assert jobs == []
    assert reason is not None and reason.startswith("ssrf_blocked:")


def test_anchor_extraction_filters_chrome_non_jobs_and_deduplicates() -> None:
    anchors = [
        {"href": "/jobs/101-senior-python-engineer", "label": "Senior Python Engineer",
         "location": "London, UK", "card_text": "Senior Python Engineer London, UK"},
        # Duplicate with fragment should collapse.
        {"href": "/jobs/101-senior-python-engineer#apply", "label": "Senior Python Engineer"},
        # Chrome/nav/footer entries must be dropped.
        {"href": "/jobs/102-staff-engineer", "label": "Staff Engineer", "section": "nav"},
        {"href": "/jobs/103-data-engineer", "label": "Data Engineer", "in_chrome": True},
        {"href": "/about", "label": "About Our Engineering Team"},
        {"href": "/privacy-policy", "label": "Privacy Policy"},
        {"href": "/jobs/", "label": "All Jobs"},
        {"href": "/jobs/saved-jobs", "label": "Saved Jobs"},
        {"href": "/jobs/104", "label": "Apply Now"},
        {"href": "/jobs/105", "label": "12"},
        # Private anchor target must be dropped by SSRF guard.
        {"href": "http://127.0.0.1/jobs/106-secret", "label": "Secret Engineer"},
        # Valid Google-style /about/careers/.../jobs/results/... URL must be kept.
        {"href": "https://www.google.com/about/careers/applications/jobs/results/999-swe",
         "label": "Software Engineer III"},
    ]
    res = normalize_listing(anchors, "https://careers.example.com/careers")
    assert [j["url"] for j in res["jobs"]] == [
        "https://careers.example.com/jobs/101-senior-python-engineer",
        "https://www.google.com/about/careers/applications/jobs/results/999-swe",
    ]
    assert res["jobs"][0]["location"] == "London, UK"


def test_ax_nodes_to_anchors_drops_landmarks_and_reads_card_text() -> None:
    nodes = [
        {"nodeId": "1", "role": {"value": "navigation"}},
        {
            "nodeId": "2",
            "parentId": "1",
            "role": {"value": "link"},
            "name": {"value": "Software Engineer Nav Link"},
            "properties": [{"name": "url", "value": {"value": "https://careers.example.com/jobs/1"}}],
        },
        {"nodeId": "3", "role": {"value": "listitem"}},
        {
            "nodeId": "4",
            "parentId": "3",
            "role": {"value": "link"},
            "name": {"value": "Backend Engineer"},
            "properties": [{"name": "url", "value": {"value": "https://careers.example.com/jobs/2"}}],
        },
        {"nodeId": "5", "parentId": "3", "role": {"value": "StaticText"}, "name": {"value": "Posted 2 days ago"}},
    ]
    anchors = ax_nodes_to_anchors(nodes)
    assert len(anchors) == 1
    assert anchors[0]["label"] == "Backend Engineer"
    assert anchors[0]["href"] == "https://careers.example.com/jobs/2"
    assert "Posted 2 days ago" in anchors[0]["card_text"]


def test_query_filtering_and_caps() -> None:
    seen_timeout: list[int] = []

    def _fetcher(url: str, timeout_ms: int) -> dict:
        seen_timeout.append(timeout_ms)
        return {
            "url": url,
            "anchors": [
                {"href": f"/jobs/{i}-python-engineer", "label": f"Python Engineer {i}"}
                for i in range(250)
            ] + [{"href": "/jobs/chef-1", "label": "Executive Chef"}],
        }

    jobs, reason = fetch_agentic_portal_jobs(
        "https://careers.example.com/",
        query="python engineer",
        company="ExampleCo",
        max_jobs=999,
        timeout_ms=99_000,
        page_fetcher=_fetcher,
    )
    assert reason is None
    assert seen_timeout == [MAX_TIMEOUT_MS]
    assert len(jobs) == MAX_JOBS_CAP
    assert all("Chef" not in j["title"] for j in jobs)
    assert jobs[0]["source"] == "direct"
    assert jobs[0]["company"] == "ExampleCo"
    assert jobs[0]["posted_at"] == ""
    assert jobs[0]["location"] == ""


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"status": 403, "title": "Just a moment...", "html": "cf-challenge"}, "cloudflare_blocked"),
        ({"status": 200, "title": "Attention Required", "html": "Verify you are human"}, "cloudflare_blocked"),
        ({"status": 429, "title": "Too Many Requests", "html": ""}, "http_429"),
        ({"status": 403, "title": "Forbidden", "html": "access denied"}, "http_403"),
        ({"status": 200, "title": "Check", "html": "<div class='g-recaptcha'></div>"}, "captcha_blocked"),
        ({"status": 200, "title": "Careers", "html": "<div class='hcaptcha'></div>"}, "captcha_blocked"),
        ({"url": "https://careers.example.com/login", "status": 200, "title": "Careers", "html": ""}, "login_required"),
        ({"status": 200, "title": "Sign in", "html": "<form>password</form>"}, "login_required"),
    ],
)
def test_challenge_captcha_and_login_walls_fail_closed(payload: dict, expected: str) -> None:
    def _fetcher(url: str, _t: int) -> dict:
        return {
            "url": url,
            "anchors": [{"href": "/jobs/1", "label": "Software Engineer"}],
            **payload,
        }

    jobs, reason = fetch_agentic_portal_jobs("https://careers.example.com/", page_fetcher=_fetcher)
    assert jobs == []
    assert reason == expected


def test_detect_block_reason_does_not_false_positive_on_normal_page() -> None:
    assert (
        detect_block_reason(
            status=200,
            title="Careers at ExampleCo",
            html_or_text="<nav><a>Sign in</a></nav><main><a>Senior Software Engineer</a></main>",
            final_url="https://careers.example.com/jobs",
        )
        is None
    )


def test_missing_playwright_degrades_gracefully(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def _blocked_import(name: str, *args, **kwargs):
        if name.startswith("playwright"):
            raise ImportError("No module named 'playwright'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)
    jobs, reason = fetch_agentic_portal_jobs("https://careers.example.com/", query="engineer")
    assert jobs == []
    assert reason == "playwright_unavailable"


def test_kill_switch_env_var_disables_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CIOS_DIRECT_BROWSER_ENABLED", "0")
    called = False

    def _fetcher(url: str, _t: int) -> dict:
        nonlocal called
        called = True
        return {"url": url, "anchors": [{"href": "/jobs/1", "label": "Software Engineer"}]}

    res = extract_listing("https://careers.example.com/", page_fetcher=_fetcher)
    assert res["jobs"] == []
    assert res["block_reason"] == "browser_disabled"
    assert called is False


def test_direct_plugin_routes_static_and_discovered_agentic_portals(tmp_path: Path) -> None:
    seen_urls: list[str] = []

    def _stub_fetcher(url: str, _t: int) -> dict:
        seen_urls.append(url)
        return {
            "url": url,
            "title": "Careers",
            "html": "<html><body>Open roles</body></html>",
            "anchors": [
                {
                    "href": "/careers/job/197039355",
                    "label": "Senior Software Engineer",
                    "location": "Redmond, WA",
                },
                {
                    "href": "/about",
                    "label": "About Us",
                },
            ],
        }

    # 1. Static adapter with strategy == "agentic" (microsoft in adapters.yaml)
    plugin = DirectPlugin(page_fetcher=_stub_fetcher)
    ms_jobs = plugin.discover_jobs("software", company="microsoft")
    assert seen_urls == ["https://apply.careers.microsoft.com/careers"]
    assert len(ms_jobs) == 1
    assert ms_jobs[0]["source"] == "direct"
    assert ms_jobs[0]["company"] == "Microsoft"
    assert ms_jobs[0]["title"] == "Senior Software Engineer"
    assert ms_jobs[0]["location"] == "Redmond, WA"
    assert plugin.last_block_reason is None

    # 2. Auto-discovered portal with strategy == "agentic"
    def _http_handler(req: httpx.Request) -> httpx.Response:
        if "careers.spaco.com" in str(req.url):
            return httpx.Response(
                200,
                text="<html><title>Careers</title><body>Open positions available</body></html>",
            )
        return httpx.Response(404)

    seen_urls.clear()
    plugin_disc = DirectPlugin(
        transport=httpx.MockTransport(_http_handler),
        page_fetcher=_stub_fetcher,
    )
    spa_jobs = plugin_disc.discover_jobs(
        "software",
        company="SpaCo",
        cache_path=tmp_path / "portals.json",
    )
    assert len(spa_jobs) == 1
    assert spa_jobs[0]["company"] == "SpaCo"
    assert spa_jobs[0]["source"] == "direct"
    assert plugin_disc.last_block_reason is None


def test_direct_plugin_propagates_agentic_block_reason() -> None:
    def _blocked_fetcher(url: str, _t: int) -> dict:
        return {"url": url, "status": 403, "title": "Just a moment...", "html": "cf-challenge"}

    plugin = DirectPlugin(page_fetcher=_blocked_fetcher)
    jobs = plugin.discover_jobs("engineer", company="microsoft")
    assert jobs == []
    assert plugin.last_block_reason == "cloudflare_blocked"


def test_direct_plugin_rejects_ssrf_adapter_portal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "cios_search.plugins.direct.plugin.get_adapter",
        lambda _c: {
            "name": "EvilCo",
            "canonical": "evilco",
            "strategy": "agentic",
            "portal": "http://169.254.169.254/latest/meta-data/",
        },
    )
    called = False

    def _fetcher(url: str, _t: int) -> dict:
        nonlocal called
        called = True
        return {"url": url, "anchors": []}

    plugin = DirectPlugin(page_fetcher=_fetcher)
    assert plugin.discover_jobs("engineer", company="evilco") == []
    assert called is False
    # Verify browser guard also produces explicit ssrf_blocked reason directly.
    assert browser_mod.extract_listing("http://169.254.169.254/latest/meta-data/")["block_reason"].startswith(
        "ssrf_blocked:"
    )

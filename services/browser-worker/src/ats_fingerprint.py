"""ATS fingerprinting: identifies the real ATS hosting an application page.

Ported from CIOS V2 (`core/ats_fingerprint.py`) and extended for CIOS V3.
Used strictly as a speed/playbook hint and for tagging screening input requests;
never restricts navigation to any allowlist (ADR-010).
"""
from __future__ import annotations

from urllib.parse import urlparse

_ATS_HOST_SUFFIXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "greenhouse",
        (
            "boards.greenhouse.io",
            "job-boards.greenhouse.io",
            "boards.eu.greenhouse.io",
            "job-boards.eu.greenhouse.io",
            "greenhouse.io",
        ),
    ),
    ("lever", ("jobs.lever.co", "jobs.eu.lever.co", "lever.co")),
    ("workday", ("myworkdayjobs.com", "myworkdaysite.com", "workday.com")),
    ("ashby", ("jobs.ashbyhq.com", "ashbyhq.com")),
    ("smartrecruiters", ("jobs.smartrecruiters.com", "smartrecruiters.com")),
    ("icims", ("icims.com",)),
    ("taleo", ("taleo.net",)),
    ("linkedin-easy-apply", ("linkedin.com",)),
    ("seek", ("seek.com.au", "seek.co.nz", "seek.com")),
    ("indeed", ("indeed.com", "indeed.co.uk", "indeed.ca", "indeed.com.au", "indeed.de", "indeed.fr")),
    ("bamboohr", ("bamboohr.com",)),
)

_ATS_HTML_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "greenhouse",
        ("powered by greenhouse", "boards.greenhouse.io", "grnhse_app", "greenhouse-job-board"),
    ),
    ("lever", ("powered by lever", "jobs.lever.co", "lever-application")),
    (
        "workday",
        ("powered by workday", "myworkdayjobs.com", 'data-automation-id="workday"', "workday-application"),
    ),
    ("ashby", ("powered by ashby", "jobs.ashbyhq.com", "ashby-job-posting")),
    ("smartrecruiters", ("powered by smartrecruiters", "jobs.smartrecruiters.com")),
    ("icims", ("powered by icims", "icims_content_iframe", "icims.com")),
    ("taleo", ("powered by taleo", "oracle taleo", "taleo.net")),
    ("linkedin-easy-apply", ("linkedin easy apply", "jobs-apply-button", "easy apply")),
    ("seek", ("seek.com.au", "seek.co.nz", "seek quick apply")),
    ("indeed", ("smartapply.indeed.com", "indeed apply", "indeed-apply")),
    ("bamboohr", ("powered by bamboohr", "bamboohr.com")),
)


def _extract_host(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        return (urlparse(raw).hostname or "").lower()
    except ValueError:
        return ""


def _host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def identify_ats(url: str, html: str = "") -> str:
    """Identify the ATS family from URL host first, then bounded HTML/DOM markers.

    Returns one of: ``greenhouse``, ``lever``, ``workday``, ``ashby``,
    ``smartrecruiters``, ``icims``, ``taleo``, ``linkedin-easy-apply``,
    ``seek``, ``indeed``, ``bamboohr``, or ``generic``.
    """
    host = _extract_host(url)
    if host:
        for family, suffixes in _ATS_HOST_SUFFIXES:
            if any(_host_matches(host, suffix) for suffix in suffixes):
                return family
        # Catch regional Indeed domains (e.g. au.indeed.com, de.indeed.com, in.indeed.com)
        if ".indeed." in host or host.startswith("indeed."):
            return "indeed"

    low_html = (html or "")[:16000].lower()
    if low_html:
        for family, markers in _ATS_HTML_MARKERS:
            if any(marker in low_html for marker in markers):
                return family

    return "generic"

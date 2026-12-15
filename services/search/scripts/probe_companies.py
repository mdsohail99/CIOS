#!/usr/bin/env python3
"""Probe the ATS boards listed in a companies.yaml file.

Usage:
    python probe_companies.py [path/to/companies.yaml]

With no argument it defaults to the registry at
``services/search/cios_search/plugins/companies.yaml``.

For every board slug listed (Greenhouse / Ashby / Lever /
SmartRecruiters) it issues one GET against the public board endpoint
(httpx, 10s timeout, ``CIOSBot/1.0`` user-agent) and prints LIVE or
DEAD per board. A board is LIVE only when the endpoint returns HTTP
200 with parseable JSON containing the expected jobs list (the list
may legitimately be empty — that prints as live with 0 postings).
Anything else — non-200, timeout, transport error, unexpected shape —
is DEAD.

Exit code: 0 when every listed board is live, 1 when any listed board
is dead, 2 on usage / file / dependency errors.

This script is read-only: it NEVER modifies companies.yaml (another
agent owns that file); it only reports.

Candidate seed list (docstring only — these are examples of the kind
of entries the registry holds, not a file this script reads):
    - Canva: greenhouse=canva, lever=canva
    - Atlassian: greenhouse=atlassian
    - Xero: greenhouse=xero
    - SEEK: smartrecruiters=SEEK (mixed case is significant)
    - Datadog: greenhouse=datadog
    - Airbnb: greenhouse=airbnb
    - Rio Tinto: smartrecruiters=RioTinto (mixed case is significant)
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx

try:
    import yaml
except ImportError:  # pragma: no cover - environment without PyYAML
    yaml = None  # type: ignore[assignment]

# Shared client factory (sandbox egress proxy + CA bundle). Imported at
# module level so tests can monkeypatch ``probe.make_client``.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from cios_search.plugins.sdk.http import make_client
except ImportError:  # pragma: no cover - standalone without the SDK
    make_client = None  # type: ignore[assignment]

HEADERS = {"User-Agent": "CIOSBot/1.0", "Accept": "application/json"}
TIMEOUT_SECONDS = 10.0
_DELAY_SECONDS = 0.25  # politeness delay between probes

# kind -> (url template, expected top-level jobs key)
BOARD_SPECS = {
    "greenhouse": (
        "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", "jobs"),
    "ashby": (
        "https://api.ashbyhq.com/posting-api/job-board/{slug}", "jobs"),
    "lever": (
        "https://api.lever.co/v0/postings/{slug}?mode=json", None),  # list
    "smartrecruiters": (
        "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
        "content"),
}

DEFAULT_PATH = (Path(__file__).resolve().parents[1]
                / "cios_search" / "plugins" / "companies.yaml")


def board_url(kind: str, slug: str) -> str:
    """Public board URL for one registry entry (slug used verbatim)."""
    template, _ = BOARD_SPECS[kind]
    return template.format(slug=slug)


def board_urls(entry: dict) -> list[tuple[str, str, str, str]]:
    """All boards for one registry entry -> [(kind, name, slug, url)]."""
    name = str(entry.get("name") or "")
    out = []
    for kind in BOARD_SPECS:
        slug = entry.get(kind)
        if slug:
            slug = str(slug)
            out.append((kind, name, slug, board_url(kind, slug)))
    return out


def load_entries(path: Path) -> list[dict]:
    """Load registry entries from a companies.yaml file.

    Accepts either a top-level list or ``{"companies": [...]}``.
    Raises on a missing file or unparseable YAML.
    """
    if yaml is None:
        raise RuntimeError("PyYAML is required (pip install pyyaml)")
    data = yaml.safe_load(path.read_text()) or {}
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        entries = data.get("companies", [])
    else:
        entries = []
    return [e for e in entries if isinstance(e, dict) and e.get("name")]


def probe_board(client: httpx.Client, kind: str, name: str, slug: str,
                url: str | None = None) -> tuple[bool, str]:
    """Probe one board. Returns (live, detail). Never raises."""
    url = url or board_url(kind, slug)
    _, jobs_key = BOARD_SPECS[kind]
    try:
        resp = client.get(url)
    except httpx.TimeoutException:
        return False, "timeout"
    except httpx.HTTPError as exc:
        return False, f"request error: {exc}"
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}"
    try:
        data = resp.json()
    except ValueError:
        return False, "non-JSON response"
    if jobs_key is None:
        # Lever returns a bare JSON list of postings.
        if not isinstance(data, list):
            return False, "unexpected response shape (expected a JSON list)"
        return True, f"{len(data)} postings"
    if not isinstance(data, dict) or jobs_key not in data:
        return False, f"unexpected response shape (no '{jobs_key}' key)"
    jobs = data[jobs_key]
    if not isinstance(jobs, list):
        return False, f"unexpected response shape ('{jobs_key}' is not a list)"
    if not jobs:
        return True, "0 postings (board reachable, no current postings)"
    return True, f"{len(jobs)} postings"


def probe_file(path: Path) -> int:
    """Probe every board in the file. Returns process exit code."""
    try:
        entries = load_entries(path)
    except FileNotFoundError:
        print(f"error: companies file not found: {path}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — unreadable / unparseable YAML (incl. missing PyYAML)
        print(f"error: cannot read {path}: {exc}", file=sys.stderr)
        return 2
    boards = [b for entry in entries for b in board_urls(entry)]
    if not boards:
        print(f"no boards listed in {path}")
        return 0
    dead = 0
    factory = make_client or httpx.Client
    with factory(headers=dict(HEADERS), timeout=TIMEOUT_SECONDS,
                 follow_redirects=True) as client:
        for kind, name, slug, url in boards:
            live, detail = probe_board(client, kind, name, slug, url)
            status = "LIVE" if live else "DEAD"
            if not live:
                dead += 1
            print(f"{status}  {kind:16s} {name} ({slug}) — {detail}")
            time.sleep(_DELAY_SECONDS)
    print(f"{len(boards) - dead}/{len(boards)} boards live")
    return 1 if dead else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) > 1:
        print("usage: probe_companies.py [path/to/companies.yaml]",
              file=sys.stderr)
        return 2
    path = Path(argv[0]) if argv else DEFAULT_PATH
    return probe_file(path)


if __name__ == "__main__":
    raise SystemExit(main())

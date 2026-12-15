"""Probe ATS boards in companies.yaml and report live/dead ones.

Usage (from the repo root):
    python services/search/scripts/update_companies.py [--write]

With --write, entries whose every board is dead are removed from
companies.yaml and `verified: true` is set on entries with at least one
live board. Without --write it only reports (exit non-zero if any
listed board is dead). This is the script that keeps the company
registry clean — a board is live only when it actually returns jobs.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[2]
sys.path.insert(0, str(_REPO / "services" / "search"))

from cios_search.plugins.sdk.company_registry import boards_for_company, load_companies
from cios_search.plugins.sdk.router import ats_response_has_jobs

COMPANIES_YAML = _REPO / "services" / "search" / "cios_search" / "plugins" / "companies.yaml"
USER_AGENT = "CIOSBot/1.0"

_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
}


def probe_board(ats: str, slug: str, client: httpx.Client) -> tuple[bool, str]:
    url = _URLS[ats].format(slug=slug)
    try:
        resp = client.get(url, timeout=15)
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}"
    try:
        payload = resp.json()
    except ValueError:
        return False, "non-JSON response"
    if ats_response_has_jobs(ats, payload):
        return True, "live"
    return False, "no postings returned"


def probe_all(companies: list[dict]) -> dict:
    results: dict = {}
    from cios_search.plugins.sdk.http import make_client
    with make_client(timeout=15, follow_redirects=True) as client:
        for entry in companies:
            boards = boards_for_company(entry)
            entry_results = {}
            for ats, slug in boards.items():
                live, reason = probe_board(ats, slug, client)
                entry_results[ats] = {"slug": slug, "live": live, "reason": reason}
            results[entry.get("name", "?")] = entry_results
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe ATS boards in companies.yaml")
    parser.add_argument("--write", action="store_true",
                        help="Remove all-dead entries and mark live ones verified")
    parser.add_argument("--companies", default=str(COMPANIES_YAML))
    args = parser.parse_args(argv)
    companies = load_companies(args.companies)
    results = probe_all(companies)
    dead = sum(1 for r in results.values() for b in r.values() if not b["live"])
    print(json.dumps(results, indent=2))
    print(f"{len(companies)} companies probed, {dead} dead boards")
    if args.write:
        import yaml
        kept = []
        for entry in companies:
            boards = results.get(entry.get("name", ""), {})
            live_boards = {a for a, b in boards.items() if b["live"]}
            if boards and not live_boards:
                print(f"removing dead entry: {entry.get('name')}")
                continue
            entry["verified"] = bool(live_boards)
            kept.append(entry)
        Path(args.companies).write_text(
            yaml.safe_dump({"companies": kept}, sort_keys=False,
                           allow_unicode=True))
        print(f"wrote {len(kept)} companies to {args.companies}")
    return 1 if dead else 0


if __name__ == "__main__":
    raise SystemExit(main())

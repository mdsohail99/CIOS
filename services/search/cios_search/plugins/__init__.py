"""CIOS job-source plugin package.

One directory per source under ``plugins/<name>/plugin.py``, each exposing
``PLUGIN = <JobSourcePlugin subclass>``. The SDK (``plugins/sdk/``) holds
the shared contract, normalisation, routing and resilience helpers so a
plugin stays a thin, stateless adapter over one source's public API.

See docs/scraping/sources.md for the legal status of every source.
LinkedIn is ENABLED at the owner's explicit decision on 2026-11-30
(owner-accepted ToS risk for guest-only collection); guest
endpoints only, no login, no CAPTCHA bypass. Adzuna runs via the official
Adzuna API once the user configures their App ID and App Key in the vault.
Bayt stays disabled by default for headless runs (requires headed browser).
"""
from __future__ import annotations

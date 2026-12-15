"""Shared SDK for CIOS job-source plugins.

Modules:
- ``models`` — canonical JobListing / JobDetail dataclasses.
- ``base`` — the JobSourcePlugin SPI every plugin implements.
- ``dates`` — strict posted-date normalisation (unparseable -> "").
- ``detail`` — shared fetch_job_detail (HTML patterns + JSON-LD).
- ``geo`` — free-text location -> region routing.
- ``intent`` — search-intent normalisation.
- ``health`` — per-plugin circuit breakers.
- ``company_registry`` — companies.yaml loader + slug matching.
- ``registry`` — PluginRegistry auto-discovery.
- ``router`` — PluginRouter (geo routing + company ATS probe).
"""
from __future__ import annotations

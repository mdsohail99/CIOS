"""JobAggregator — concurrent plugins, progressive streaming, shared pipeline.

Plugins run concurrently (threads; the plugins are sync httpx) under a
per-plugin timeout, and results stream through the pipeline stages as
they arrive — fast plugins flow through filtering -> detail -> scoring
without waiting for slow ones:

    strict_filter -> field_enrich -> freshness -> dedup -> rules
    -> fetch_detail -> desc_dedup -> open_filter -> score -> (DB by caller)

Honesty rules: a blocked plugin reports ``blocked`` with its
_last_block_reason and never retries around a block; a company search
with no reachable board reports ``portal_unknown``; 0 ingested jobs is
a valid, honest result.
"""
from __future__ import annotations

import importlib
import math
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from queue import Empty, Queue

from cios_search.dedup import Deduplicator
from cios_search.freshness import (
    DEFAULT_MAX_POST_AGE_DAYS,
    assess_freshness,
    assess_open_detail,
)
from cios_search.job_fields import enrich_job_fields
from cios_search.parsers import content_hash
from cios_search.plugins.sdk.dates import normalize_posted_at
from cios_search.plugins.sdk.detail import fetch_job_detail
from cios_search.plugins.sdk.geo import location_matches as _geo_location_matches
from cios_search.plugins.sdk.health import BreakerRegistry
from cios_search.plugins.sdk.intent import build_intent
from cios_search.plugins.sdk.router import PluginRouter
from cios_search.scoring import scam_signals_for

FRESHNESS_DAYS = DEFAULT_MAX_POST_AGE_DAYS
DEFAULT_PER_PLUGIN_TIMEOUT = 45.0
DRY_RUN_PER_PLUGIN_TIMEOUT = 12.0
DRY_RUN_MAX_ATS_COMPANIES = 2
DETAIL_WORKERS = 5

_DISABLED_SOURCE_REASONS: dict[str, str] = {
    "adzuna": "Connect your Adzuna App ID and App Key below to enable.",
    "bayt": "Uses a saved local browser profile. Click 'Open Bayt in browser' to verify or sign in once.",
}


def _norm_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


_DEDUP_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "but", "if", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "as", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will", "would",
    "should", "could", "can", "may", "might", "must", "this", "that", "these",
    "those", "it", "its", "they", "them", "their", "we", "our", "us", "you",
    "your", "who", "which", "what", "where", "when", "how", "all", "any",
    "both", "each", "more", "most", "other", "some", "such", "no", "not",
    "only", "own", "same", "so", "than", "too", "very", "about", "into",
    "through", "during", "before", "after", "above", "below", "between",
    "under", "over", "out", "up", "down", "off", "again", "further", "then",
    "once", "here", "there", "why", "per", "etc", "eg", "ie", "also",
    "within", "across", "including", "well", "via", "using",
})
_COMPANY_LEGAL_SUFFIXES = frozenset({
    "pty", "ltd", "inc", "llc", "corp", "corporation", "group", "limited",
    "gmbh", "plc", "pvt", "co", "company", "ag", "bv", "nv", "llp", "lp",
})
_LEVEL_MAP = {
    "intern": "intern", "internship": "intern", "coop": "intern",
    "graduate": "graduate", "grad": "graduate", "entry": "graduate", "fresher": "graduate",
    "junior": "junior", "jr": "junior", "associate": "associate", "assoc": "associate",
    "senior": "senior", "sr": "senior", "lead": "lead", "staff": "staff",
    "principal": "principal", "manager": "manager", "mgr": "manager",
    "director": "executive", "head": "executive", "vp": "executive",
    "chief": "executive", "cto": "executive", "cio": "executive",
}
_GENERIC_TITLE_WORDS = frozenset({
    "engineer", "engineering", "developer", "programmer", "consultant",
    "specialist", "analyst", "architect", "scientist", "designer",
    "coordinator", "officer", "technician", "role", "position", "job",
    "team", "remote", "hybrid", "onsite", "australia", "perth", "sydney",
    "melbourne", "uk", "us", "nsw", "wa", "i", "ii", "iii", "iv",
})


def _normalize_company_for_dedup(company: str) -> str:
    tokens = re.findall(r"[a-z0-9]+", (company or "").lower())
    if not tokens:
        return ""
    stripped = [t for t in tokens if t not in _COMPANY_LEGAL_SUFFIXES]
    return " ".join(stripped if stripped else tokens)


def _title_signature(title: str) -> tuple[frozenset[str], frozenset[str]]:
    text = (title or "").lower()
    text = text.replace("c++", " cpp ").replace("c#", " csharp ").replace(".net", " dotnet ")
    text = re.sub(r"\bfull[\s-]?stack\b", " full stack ", text)
    tokens = re.findall(r"[a-z0-9]+", text)
    levels: set[str] = set()
    core: set[str] = set()
    for tok in tokens:
        if tok in _LEVEL_MAP:
            levels.add(_LEVEL_MAP[tok])
        elif tok not in _GENERIC_TITLE_WORDS and tok not in _DEDUP_STOPWORDS and len(tok) >= 2:
            core.add(tok)
    return frozenset(levels), frozenset(core)


def _titles_compatible(
    sig_a: tuple[frozenset[str], frozenset[str]],
    sig_b: tuple[frozenset[str], frozenset[str]],
) -> bool:
    levels_a, core_a = sig_a
    levels_b, core_b = sig_b
    if levels_a != levels_b:
        return False
    if not core_a and not core_b:
        return True
    if not core_a or not core_b:
        return False
    union = core_a | core_b
    inter = core_a & core_b
    return (len(inter) / len(union)) >= 0.6


def _cosine(vec_a: Counter, norm_a: float, vec_b: Counter, norm_b: float) -> float:
    if not norm_a or not norm_b:
        return 0.0
    top = sum(vec_a[w] * vec_b[w] for w in vec_a.keys() & vec_b.keys())
    return top / (norm_a * norm_b)


class DescriptionDeduper:
    """V2 company- and role-aware near-duplicate description detector (cosine + 4-word shingles)."""

    PLACEHOLDER_DESCRIPTION = re.compile(
        r"^see\s+(?:the\s+)?(?:linkedin\s+|bayt\s+|upstream\s+)?job\s+posting\s+for\s+details\.?$",
        re.IGNORECASE,
    )
    MIN_COMPARABLE_WORDS = 4
    MIN_SHINGLE_TOKENS = 25

    def __init__(self, threshold: float = 0.80) -> None:
        self.threshold = threshold
        self._kept: list[tuple[str, tuple[frozenset[str], frozenset[str]], str, Counter, float, Counter, float, frozenset[tuple[str, str, str, str]]]] = []

    def accept(self, job: dict) -> bool:
        desc = (job.get("description") or "").strip()
        raw_words = re.findall(r"\w+", desc.lower())
        if not desc or self.PLACEHOLDER_DESCRIPTION.match(desc) or len(raw_words) < self.MIN_COMPARABLE_WORDS:
            return True
        norm_desc = " ".join(raw_words)
        content_words = [w for w in raw_words if w not in _DEDUP_STOPWORDS]
        if len(content_words) < self.MIN_COMPARABLE_WORDS:
            content_words = raw_words
        raw_vec = Counter(raw_words)
        raw_norm = math.sqrt(sum(v * v for v in raw_vec.values()))
        content_vec = Counter(content_words)
        content_norm = math.sqrt(sum(v * v for v in content_vec.values()))
        shingles4: frozenset[tuple[str, str, str, str]] = (
            frozenset(zip(content_words, content_words[1:], content_words[2:], content_words[3:]))
            if len(content_words) >= self.MIN_SHINGLE_TOKENS
            else frozenset()
        )
        company = _normalize_company_for_dedup(job.get("company") or job.get("company_name") or "")
        title_sig = _title_signature(job.get("title") or "")

        for ex_co, ex_sig, ex_norm_desc, ex_raw_v, ex_raw_n, ex_cnt_v, ex_cnt_n, ex_sh4 in self._kept:
            exact = norm_desc == ex_norm_desc
            has_sh = bool(shingles4 and ex_sh4)
            sh4_cont = sh4_jacc = 0.0
            if has_sh:
                inter = len(shingles4 & ex_sh4)
                if inter:
                    sh4_cont = inter / min(len(shingles4), len(ex_sh4))
                    sh4_jacc = inter / len(shingles4 | ex_sh4)
            cos_c = _cosine(content_vec, content_norm, ex_cnt_v, ex_cnt_n)
            if not company or not ex_co:
                is_dup = exact or (sh4_cont >= 0.70 or cos_c > self.threshold if has_sh else cos_c > self.threshold or _cosine(raw_vec, raw_norm, ex_raw_v, ex_raw_n) > self.threshold)
            elif company != ex_co:
                if not _titles_compatible(title_sig, ex_sig):
                    is_dup = False
                elif has_sh:
                    is_dup = sh4_cont >= 0.70 and (sh4_jacc >= 0.50 or cos_c >= 0.85)
                else:
                    is_dup = exact or cos_c >= 0.90
            else:
                if exact:
                    is_dup = True
                elif not _titles_compatible(title_sig, ex_sig):
                    is_dup = False
                elif has_sh:
                    is_dup = sh4_cont >= 0.65 or (sh4_jacc >= 0.45 and cos_c >= self.threshold) or (cos_c >= 0.85 and sh4_cont >= 0.40)
                else:
                    is_dup = cos_c > self.threshold or _cosine(raw_vec, raw_norm, ex_raw_v, ex_raw_n) > self.threshold
            if is_dup:
                return False

        self._kept.append((company, title_sig, norm_desc, raw_vec, raw_norm, content_vec, content_norm, shingles4))
        return True


class JobAggregator:
    def __init__(self, registry, router: PluginRouter | None = None,
                 breakers: BreakerRegistry | None = None,
                 per_plugin_timeout: float = DEFAULT_PER_PLUGIN_TIMEOUT) -> None:
        self.registry = registry
        self.router = router or PluginRouter(registry=registry)
        self.breakers = breakers or BreakerRegistry()
        self.per_plugin_timeout = per_plugin_timeout

    # -- pipeline stages (each pure over a list, except fetch_detail) --
    def strict_filter(self, jobs: list[dict], intent) -> list[dict]:
        """Title must contain the query words; location must match unless
        the search or the listing is remote.

        Remote listings always pass a location query: a search for jobs
        in a city admits jobs in that city AND genuinely remote jobs. The honesty
        rule is labelling, not exclusion: a remote job is stored with
        ``remote=True`` and its real location string
        ("Remote, United States", "France, Remote; ...") and must
        never be presented as a job in the searched city — see the Jobs
        list, which shows the remote flag and the real location.
        """
        out = []
        for job in jobs:
            if intent.query_words and not intent.title_matches(job.get("title", "")):
                continue
            if intent.location and not intent.remote:
                raw_loc = str(job.get("location") or "")
                if not _geo_location_matches(raw_loc, intent.location, allow_remote=True):
                    # Preserve substring city check for synthetic/unindexed locations
                    loc = _norm_text(raw_loc)
                    city = _norm_text(intent.location.split(",")[0])
                    if city and city not in loc and "remote" not in loc:
                        continue
            out.append(job)
        return out

    def field_enrich(self, jobs: list[dict]) -> list[dict]:
        for job in jobs:
            job.setdefault("industry", None)
            job["title"] = (job.get("title") or "").strip()
            job["company"] = (job.get("company") or "").strip()
            job["posted_at"] = normalize_posted_at(job.get("posted_at", ""))
            enrich_job_fields(job)
            # Canonical pay_period enum (docs/data/schema.md):
            # hour|day|week|month|year. Some plugins emit "annual"/
            # "monthly" — normalise here, the single choke point.
            period = job.get("pay_period")
            if period == "annual":
                job["pay_period"] = "year"
            elif period == "monthly":
                job["pay_period"] = "month"
            elif period not in (None, "hour", "day", "week", "month", "year"):
                job["pay_period"] = None
            if not job.get("content_hash"):
                job["content_hash"] = content_hash(
                    job["title"], job["company"], job.get("location", ""),
                    job.get("description", ""))
        return jobs

    def freshness(self, jobs: list[dict],
                  now: datetime | None = None) -> tuple[list[dict], int]:
        """Drop postings older than 30 days. An unparseable/empty posted
        date ("") never passes the gate — it is dropped, not guessed."""
        now = now or datetime.now(UTC)
        kept, dropped = [], 0
        for job in jobs:
            ok, v_status, v_reason, posted_at = assess_freshness(
                job, now=now, max_age_days=FRESHNESS_DAYS
            )
            if not ok:
                dropped += 1
                continue
            job["posted_at"] = posted_at
            job["validity_status"] = v_status
            job["validity_reason"] = v_reason
            kept.append(job)
        return kept, dropped

    def dedup(self, jobs: list[dict]) -> list[dict]:
        seen: dict[tuple, dict] = {}
        for job in jobs:
            key = (job["source"], str(job["external_id"]), job["content_hash"])
            seen.setdefault(key, job)
        return Deduplicator().dedup(list(seen.values()))

    def fetch_details(self, jobs: list[dict]) -> list[dict]:
        """5-way concurrent detail fetch; skipped when the listing
        already carries a summary >= 40 chars."""
        def _one(job: dict) -> dict:
            if job.get("detail_fetched") or len(job.get("description") or "") >= 40:
                return job
            detail = fetch_job_detail(job)
            if detail and detail.get("description"):
                job["description"] = detail["description"]
            return job

        with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
            return list(pool.map(_one, jobs))

    def desc_dedup(self, jobs: list[dict]) -> list[dict]:
        deduper = DescriptionDeduper(threshold=0.80)
        return [job for job in jobs if deduper.accept(job)]

    def open_filter(self, jobs: list[dict], now: datetime | None = None) -> list[dict]:
        kept: list[dict] = []
        for job in jobs:
            if not (job.get("title") and job.get("company")):
                continue
            ok, v_status, v_reason = assess_open_detail(job, now=now)
            if not ok:
                continue
            job["validity_status"] = v_status
            job["validity_reason"] = v_reason
            kept.append(job)
        return kept

    def score(self, jobs: list[dict]) -> list[dict]:
        for job in jobs:
            signals, score = scam_signals_for(
                job.get("title", ""), job.get("company", ""),
                job.get("description", ""), job.get("location", ""),
                job.get("salary_max"))
            job["scam_signals"] = signals
            job["scam_score"] = score
        return jobs

    # -- orchestration --
    def _load_headed_plugin(self, name: str):
        """Load a headed-capable plugin instance for an explicit headed run."""
        pkg = getattr(self.registry, "package_name", "cios_search.plugins")
        try:
            module = importlib.import_module(f"{pkg}.{name}.plugin")
            cls = module.PLUGIN
            plugin = cls()
        except Exception:  # noqa: BLE001 — broken optional plugin degrades cleanly
            return None
        if not getattr(plugin, "SUPPORTS_HEADED", False):
            return None
        return plugin

    def _run_plugin(self, name: str, plugin, intent, companies: list[dict],
                    queue: Queue, *, allow_headed: bool = False,
                    dry_run: bool = False,
                    adzuna_credentials: dict[str, str | None] | None = None) -> None:
        breaker = self.breakers.get(name)
        if not breaker.allow():
            queue.put((name, [], "circuit_open", None))
            return
        try:
            kwargs: dict = {}
            if name in ("greenhouse", "ashby", "lever", "smartrecruiters"):
                if dry_run and not intent.company:
                    matched = [c for c in companies if c.get(name)][:DRY_RUN_MAX_ATS_COMPANIES]
                    kwargs["companies"] = matched or companies[:DRY_RUN_MAX_ATS_COMPANIES]
                else:
                    kwargs["companies"] = companies
            if name == "linkedin" and dry_run:
                kwargs["max_pages"] = 1
            if name == "adzuna":
                if adzuna_credentials:
                    if adzuna_credentials.get("app_id"):
                        kwargs["app_id"] = adzuna_credentials["app_id"]
                    if adzuna_credentials.get("api_key"):
                        kwargs["api_key"] = adzuna_credentials["api_key"]
                    if adzuna_credentials.get("country"):
                        kwargs["country"] = adzuna_credentials["country"]
                if dry_run:
                    kwargs["results_per_page"] = 5
                    kwargs["max_pages"] = 1
            if allow_headed:
                kwargs["allow_headed"] = True
            probe_company = "Amazon" if (dry_run and name == "direct" and not intent.company) else intent.company
            jobs = plugin.discover_jobs(intent.query, intent.location,
                                        probe_company, **kwargs)
            plugin_err = getattr(plugin, "last_error", None) if name == "adzuna" else None
            if name == "adzuna" and not jobs and isinstance(plugin_err, str) and plugin_err:
                if "not configured" in plugin_err.lower():
                    queue.put((name, [], plugin_err, "disabled"))
                else:
                    queue.put((name, [], plugin_err, None))
                return
            block_reason = getattr(plugin, "last_block_reason", None)
            if block_reason:
                breaker.record_failure(str(block_reason))
            else:
                breaker.record_success()
            queue.put((name, jobs or [], None, None))
        except Exception as exc:  # noqa: BLE001 — plugin failure: record, never crash run
            breaker.record_failure(type(exc).__name__)
            queue.put((name, [], type(exc).__name__, None))

    def run(self, query: str, location: str = "", company: str = "",
            work_mode: str = "", plugin_names: list[str] | None = None,
            now: datetime | None = None, remote_only: bool = False,
            headed_sources: list[str] | None = None,
            dry_run: bool = False,
            adzuna_credentials: dict[str, str | None] | None = None) -> dict:
        """Run the enabled plugins and stream results through the pipeline.

        Returns {"jobs": [...], "per_plugin": {...}, "portal_status": str,
        "stats": {...}}. ``jobs`` are pipeline-cleaned dicts ready for
        upsert (the caller writes them to the DB).
        """
        started = time.monotonic()
        effective_mode = "remote" if (remote_only and not work_mode) else work_mode
        intent = build_intent(query, location, company, effective_mode)
        route = self.router.resolve(query, location, company, effective_mode)
        available = self.registry.all()
        headed_set = {
            str(s).strip().lower()
            for s in (headed_sources or [])
            if isinstance(s, str) and s.strip()
        }
        if headed_sources is None and not dry_run:
            # Automatically launch Bayt's headed browser whenever Bayt is needed
            # (Middle East searches or explicit bayt source selection) and a
            # desktop GUI display is available.
            from cios_search.plugins.bayt.plugin import has_display_environment
            from cios_search.plugins.sdk.registry import load_regions_config

            if has_display_environment():
                if plugin_names is not None:
                    if "bayt" in plugin_names and "bayt" not in available:
                        headed_set.add("bayt")
                else:
                    regions = load_regions_config().get("regions", {})
                    regional = set(regions.get("global", [])) | set(regions.get(route.intent.region, []))
                    if "bayt" in regional and "bayt" not in available:
                        headed_set.add("bayt")
        for h_name in sorted(headed_set):
            if h_name not in available:
                loaded = self._load_headed_plugin(h_name)
                if loaded is not None:
                    available[h_name] = loaded
        if plugin_names is None:
            wanted = [n for n in route.plugin_names if n in available]
            for h_name in sorted(headed_set):
                if h_name in available and h_name not in wanted:
                    wanted.append(h_name)
        else:
            wanted = [n for n in plugin_names if n in available]
        stats: dict = {"discovered": 0, "after_filter": 0, "stale_dropped": 0,
                       "deduped": 0, "scored": 0}
        per_plugin: dict = {}
        if plugin_names is not None:
            for req in plugin_names:
                if req and req not in available:
                    per_plugin[req] = {
                        "status": "disabled",
                        "fetched": 0,
                        "error": _DISABLED_SOURCE_REASONS.get(req, f"Source {req} is not enabled."),
                        "blocked": None,
                        "breaker": None,
                    }
        companies = self.router.companies
        queue: Queue = Queue()
        # LinkedIn detached stream: when location is empty, its global
        # geoId sweep runs market-by-market outside the batch timeout.
        # In dry_run mode, LinkedIn runs a single fast 1-page probe inside
        # the normal pool instead of sweeping all 6 global markets.
        linkedin = available.get("linkedin") if (not location and not dry_run) else None
        linkedin_wanted = linkedin is not None and "linkedin" in wanted
        if linkedin_wanted:
            wanted = [n for n in wanted if n != "linkedin"]
        timeout_budget = min(self.per_plugin_timeout, DRY_RUN_PER_PLUGIN_TIMEOUT) if dry_run else self.per_plugin_timeout
        pool = ThreadPoolExecutor(max_workers=max(1, len(wanted)))
        timed_out = False
        try:
            futures = [pool.submit(self._run_plugin, name, available[name],
                                   intent, companies, queue,
                                   allow_headed=(name in headed_set),
                                   dry_run=dry_run,
                                   adzuna_credentials=adzuna_credentials)
                       for name in wanted]
            deadline = started + timeout_budget
            pending = len(futures)
            collected: list[dict] = []
            while pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    for name in wanted:
                        if name not in per_plugin:
                            per_plugin[name] = {
                                "fetched": 0,
                                "error": f"Timed out after {int(timeout_budget)}s",
                                "blocked": getattr(available[name], "last_block_reason", None),
                                "breaker": self.breakers.get(name).state,
                            }
                    break
                try:
                    name, jobs, error, status_override = queue.get(timeout=min(remaining, 5.0))
                except Empty:
                    continue
                pending -= 1
                entry = {
                    "fetched": len(jobs), "error": error,
                    "blocked": available[name].last_block_reason,
                    "breaker": self.breakers.get(name).state,
                }
                if status_override:
                    entry["status"] = status_override
                per_plugin[name] = entry
                stats["discovered"] += len(jobs)
                collected.extend(jobs)
            for f in futures:
                if not f.done():
                    f.cancel()
        finally:
            pool.shutdown(wait=not timed_out, cancel_futures=True)
        # Detached LinkedIn sweep (location-less searches only, and
        # only when LinkedIn was wanted — see above).
        if linkedin_wanted:
            swept = self._stream_linkedin(linkedin, intent, per_plugin, stats)
            collected.extend(swept)
        jobs = self.strict_filter(collected, intent)
        jobs = self.field_enrich(jobs)
        if remote_only:
            jobs = [
                j for j in jobs
                if bool(j.get("remote"))
                or j.get("work_mode") == "remote"
                or "remote" in _norm_text(j.get("location", ""))
            ]
        jobs, stale = self.freshness(jobs, now=now)
        stats["stale_dropped"] = stale
        jobs = self.dedup(jobs)
        stats["after_filter"] = len(jobs)
        if not dry_run:
            jobs = self.fetch_details(jobs)
        jobs = self.desc_dedup(jobs)
        jobs = self.open_filter(jobs, now=now)
        jobs = self.score(jobs)
        stats["scored"] = len(jobs)
        return {"jobs": jobs, "per_plugin": per_plugin,
                "portal_status": route.portal_status,
                "probe_notes": route.probe_notes,
                "stats": stats, "elapsed_seconds": round(time.monotonic() - started, 2)}

    def _stream_linkedin(self, plugin, intent, per_plugin: dict,
                         stats: dict) -> list[dict]:
        """Drive the LinkedIn global geoId sweep market-by-market.

        Each market's chunk is collected independently; a per-market
        failure skips that market, never the whole run.

        NOTE: ``discover_jobs_global_sweep`` returns a FLAT list of
        job dicts — it must be extended directly, never iterated as
        per-market chunks (iterating a flat list yields job dicts,
        and ``extend`` on a dict adds its KEYS as strings, which
        crashes ``strict_filter`` downstream). The per-market
        streaming form is ``stream_global_sweep``, which yields
        ``(market, geo_id, jobs)`` tuples."""
        collected: list[dict] = []
        stream = getattr(plugin, "stream_global_sweep", None)
        if stream is not None:
            markets = []
            try:
                sweep_iter = (
                    stream(intent.query, company=intent.company)
                    if intent.company
                    else stream(intent.query)
                )
                for _market, _geo_id, market_jobs in sweep_iter:
                    markets.append(len(market_jobs))
                    collected.extend(market_jobs)
            except Exception as exc:  # noqa: BLE001 — per-plugin failure is recorded, never crashes the run
                per_plugin["linkedin"] = {"fetched": len(collected),
                                          "error": type(exc).__name__,
                                          "blocked": plugin.last_block_reason,
                                          "markets": markets}
                stats["discovered"] += len(collected)
                return collected
            per_plugin["linkedin"] = {"fetched": len(collected), "error": None,
                                      "blocked": plugin.last_block_reason,
                                      "markets": markets}
            stats["discovered"] += len(collected)
            return collected
        sweep = getattr(plugin, "discover_jobs_global_sweep", None)
        if sweep is None:
            # Fallback: plain discover with empty location.
            try:
                jobs = plugin.discover_jobs(intent.query, "", intent.company)
                collected.extend(jobs or [])
                per_plugin["linkedin"] = {"fetched": len(collected), "error": None,
                                          "blocked": plugin.last_block_reason,
                                          "markets": ["default"]}
            except Exception as exc:  # noqa: BLE001 — per-plugin failure is recorded, never crashes the run
                per_plugin["linkedin"] = {"fetched": 0, "error": type(exc).__name__,
                                          "blocked": plugin.last_block_reason,
                                          "markets": []}
            stats["discovered"] += len(collected)
            return collected
        # Flat-list form: a plain list of job dicts.
        try:
            jobs = (
                sweep(intent.query, company=intent.company)
                if intent.company
                else sweep(intent.query)
            )
            collected.extend(jobs or [])
        except Exception as exc:  # noqa: BLE001 — per-plugin failure is recorded, never crashes the run
            per_plugin["linkedin"] = {"fetched": len(collected),
                                      "error": type(exc).__name__,
                                      "blocked": plugin.last_block_reason,
                                      "markets": []}
            stats["discovered"] += len(collected)
            return collected
        per_plugin["linkedin"] = {"fetched": len(collected), "error": None,
                                  "blocked": plugin.last_block_reason,
                                  "markets": ["flat"]}
        stats["discovered"] += len(collected)
        return collected

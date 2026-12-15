"""Job search ingestion runner: enabled sources -> jobs table.

Runs every enabled source (plugin aggregator or legacy registry), dedupes on
canonical identity ``(source, external_id, content_hash)``, merges cross-source
duplicates into ``duplicate_of_job_id``, scores scam signals, and writes jobs
to the DB via the API models (``apps/api/src/models/models.py`` — same Job
model the API serves). Every listing records ``source`` + ``fetched_at``.

Refresh target: every 6h (``REFRESH_INTERVAL_HOURS`` in registry.py).
In-process API calls (:func:`run_discover_for_api`) persist merged per-source
status into ``state_store.set("search:source_status", ...)`` when a
``StateStore`` is provided. CLI runs write per-source status to
``services/search/status.json`` (or ``--status-file``) when not ``--dry-run``.

Usage (from the repo root):
    python -m cios_search.ingest --plugins [--query "software developer"]
        [--location "Sydney, NSW"] [--database-url sqlite:////tmp/cios-ingest.db]
    python services/search/cios_search/ingest.py --plugins ...

Writes go to the app database (<repo>/apps/api/cios.db) by default —
the same database the API reads — so ingested jobs appear in the app.
Override only with --database-url / CIOS_DATABASE_URL.

Sources that are not enabled are reported as ``disabled`` and never
fetched — no HTTP request is made to them. No fake/seed jobs are ever
written: a run with no live source ingests 0 jobs and says so.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parents[2]  # <repo>/services/search/cios_search -> <repo>
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))

from cios_search import client as search_client
from cios_search import scoring
from cios_search.parsers import BlockedError, ParserError
from cios_search.plugins.sdk.health import BreakerRegistry
from cios_search.registry import (
    REFRESH_INTERVAL_HOURS,
    SOURCES,
    SourceBlocked,
    SourceNotEnabled,
)

DEFAULT_QUERY = "software developer"
# No default location: location is a user input, nothing more. An empty
# location means "anywhere" (global plugins only, no regional filter).
DEFAULT_LOCATION = ""
DEFAULT_STATUS_FILE = _REPO / "services" / "search" / "status.json"
SEARCH_STATUS_KEY = "search:source_status"
# Single source of truth: the app database the API reads
# (apps/api/src/core/config.py defaults to sqlite:///./cios.db, i.e.
# <repo>/apps/api/cios.db when the API runs from apps/api/).
# Override per-run only with --database-url or CIOS_DATABASE_URL.
DEFAULT_DB_FILE = _REPO / "apps" / "api" / "cios.db"
# Shared across in-process API discovery calls so tripped circuit breakers persist.
_SHARED_BREAKERS = BreakerRegistry()

# Column lengths from apps/api/src/models/models.py (Job).
_MAX = {"title": 500, "company": 300, "location": 300, "industry": 100}


def _load_api_models(database_url: str | None):
    """Import the API's SQLAlchemy models under a synthetic package name
    for standalone CLI/test runs.

    Loads ``apps/api/src`` as ``cios_api_src`` so standalone CLI runs never
    depend on ``apps/api`` being on ``sys.path``. Returns
    ``(SessionLocal, Job, init_db)`` with a fresh engine bound to
    ``database_url`` on every call.
    """
    if database_url:
        os.environ["CIOS_DATABASE_URL"] = database_url
    api_src = _REPO / "apps" / "api" / "src"
    import types
    from importlib.machinery import ModuleSpec

    def _pkg(name: str, path: Path) -> types.ModuleType:
        if name in sys.modules:
            return sys.modules[name]
        spec = ModuleSpec(name, loader=None, is_package=True)
        spec.submodule_search_locations = [str(path)]
        module = types.ModuleType(name)
        module.__spec__ = spec  # type: ignore[attr-defined]
        module.__path__ = [str(path)]  # type: ignore[attr-defined]
        sys.modules[name] = module
        return module

    _pkg("cios_api_src", api_src)
    _pkg("cios_api_src.core", api_src / "core")
    _pkg("cios_api_src.models", api_src / "models")
    database = importlib.import_module("cios_api_src.core.database")
    models = importlib.import_module("cios_api_src.models.models")

    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker

    url = database_url or os.environ.get("CIOS_DATABASE_URL", "sqlite:///./cios.db")
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    def init_db() -> None:
        database.Base.metadata.create_all(bind=engine)

    return session_local, models.Job, init_db


def _normalise_identity(title: str, company: str) -> tuple[str, str]:
    def _clean(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()
    return _clean(title), _clean(company)


def _truncate(value: str | None, field: str) -> str:
    return (value or "")[: _MAX[field]]


_INGEST_SKILL_ALIASES: dict[str, str] = {
    "js": "javascript", "ts": "typescript", "py": "python", "python3": "python",
    "reactjs": "react", "react.js": "react", "nextjs": "next.js", "vuejs": "vue",
    "node": "nodejs", "node.js": "nodejs", "k8s": "kubernetes", "aws": "amazon web services",
    "gcp": "google cloud platform", "azure": "microsoft azure", "postgres": "postgresql",
    "pg": "postgresql", "mongo": "mongodb", "ci/cd": "continuous integration",
    "cicd": "continuous integration", "tf": "terraform", "golang": "go", "cpp": "c++",
    "csharp": "c#", "tailwind": "tailwind css", "tailwindcss": "tailwind css",
    "sklearn": "scikit-learn", "ml": "machine learning", "dl": "deep learning",
    "llm": "large language models", "llms": "large language models", "rest api": "rest",
}

_INGEST_SKILL_POOL: tuple[str, ...] = tuple(dict.fromkeys([
    *_INGEST_SKILL_ALIASES.values(), *_INGEST_SKILL_ALIASES.keys(),
    "python", "javascript", "typescript", "react", "vue", "angular", "nodejs",
    "java", "go", "rust", "c++", "c#", "ruby", "php", "swift", "kotlin",
    "sql", "postgresql", "mysql", "mongodb", "redis", "kafka", "graphql", "rest",
    "fastapi", "django", "flask", "spring", "docker", "kubernetes", "terraform",
    "linux", "git", "github actions", "playwright", "cypress", "pytest",
    "pytorch", "tensorflow", "scikit-learn", "pandas", "spark", "dbt", "snowflake", "airflow",
]))


def _extract_job_skills(job: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in ("skills", "tags"):
        raw = job.get(key)
        if isinstance(raw, list):
            for item in raw:
                s = str(item or "").strip().lower()
                if s and len(s) <= 80:
                    canon = _INGEST_SKILL_ALIASES.get(s, s)
                    if canon not in found:
                        found.append(canon)
    haystack = f"{job.get('title', '')} {job.get('description', '')}".lower()
    if haystack.strip():
        for tok in _INGEST_SKILL_POOL:
            if re.search(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", haystack):
                canon = _INGEST_SKILL_ALIASES.get(tok, tok)
                if canon not in found:
                    found.append(canon)
    return found[:30]


def _sync_skills_and_market(db: Any, Job: Any, touched_jobs: list[tuple[Any, list[str]]], fetched_at: datetime) -> None:
    models_mod = sys.modules.get(getattr(Job, "__module__", ""))
    Skill = getattr(models_mod, "Skill", None) if models_mod else None
    JobSkill = getattr(models_mod, "JobSkill", None) if models_mod else None
    MarketSkill = getattr(models_mod, "MarketSkill", None) if models_mod else None
    if Skill is None or JobSkill is None or not touched_jobs:
        return
    all_names = sorted({s for _, names in touched_jobs for s in names if s})
    if not all_names:
        return
    existing_skills = {
        row.name: row for row in db.query(Skill).filter(Skill.name.in_(all_names)).all()
    }
    for name in all_names:
        if name not in existing_skills:
            sk = Skill(name=name)
            db.add(sk)
            existing_skills[name] = sk
    db.flush()
    for job_row, names in touched_jobs:
        seen_ids: set[str] = set()
        for name in names:
            sk = existing_skills.get(name)
            if sk is None or sk.id in seen_ids:
                continue
            seen_ids.add(sk.id)
            db.add(JobSkill(job_id=job_row.id, skill_id=sk.id, required=True, importance=3))
    db.flush()
    if MarketSkill is None:
        return
    from sqlalchemy import func

    total_active = int(db.query(func.count(Job.id)).filter(Job.is_active.is_(True)).scalar() or 0)
    if total_active <= 0:
        return
    skill_counts = (
        db.query(JobSkill.skill_id, func.count(func.distinct(JobSkill.job_id)))
        .join(Job, Job.id == JobSkill.job_id)
        .filter(Job.is_active.is_(True))
        .group_by(JobSkill.skill_id)
        .all()
    )
    existing_ms = {
        ms.skill_id: ms
        for ms in db.query(MarketSkill).filter(MarketSkill.location == "global").all()
    }
    for skill_id, count_val in skill_counts:
        cnt = int(count_val or 0)
        demand = max(1, min(100, round(cnt * 100 / total_active)))
        ms = existing_ms.get(skill_id)
        if ms is not None:
            ms.postings_count = cnt
            ms.demand_score = demand
            ms.observed_at = fetched_at
        else:
            db.add(
                MarketSkill(
                    skill_id=skill_id,
                    location="global",
                    demand_score=demand,
                    postings_count=cnt,
                    observed_at=fetched_at,
                )
            )


def _empty_counts() -> dict[str, int]:
    return {"ingested_new": 0, "updated": 0, "skipped": 0, "merged_duplicates": 0}


_INGEST_STOPWORDS: dict[str, frozenset[str]] = {
    "de": frozenset({
        "wir", "suchen", "einen", "eine", "einem", "einer", "und", "mit", "für",
        "fuer", "der", "die", "das", "sind", "ist", "sie", "ihre", "unser",
        "unsere", "erfahrung", "kenntnisse", "bei", "von", "zum", "zur",
        "softwareentwickler", "entwickler",
    }),
    "fr": frozenset({
        "nous", "recherchons", "pour", "rejoindre", "notre", "équipe", "equipe",
        "avec", "dans", "vous", "votre", "une", "des", "les", "est", "sont",
        "qui", "sur", "par", "aux", "du", "et", "ou", "expérience", "experience",
        "expérimenté", "experimente", "ingénieur", "ingenieur", "logiciel",
    }),
    "es": frozenset({
        "buscamos", "para", "con", "nuestro", "nuestra", "equipo", "experiencia",
        "los", "las", "una", "del", "por", "sobre", "trabajar", "como",
        "requisitos", "también", "tambien", "más", "mas", "son", "ingeniero",
    }),
    "pt": frozenset({
        "procuramos", "para", "com", "nosso", "nossa", "equipe", "experiência",
        "experiencia", "dos", "das", "uma", "por", "vaga", "trabalho", "você",
        "voce", "não", "nao", "são", "sao", "desenvolvedor", "engenheiro",
    }),
    "it": frozenset({
        "cerchiamo", "per", "con", "nostro", "nostra", "esperienza", "della",
        "dei", "nel", "nella", "gli", "una", "lavoro", "sviluppatore",
        "competenze", "requisiti", "anche", "più", "piu", "che", "sono",
    }),
    "nl": frozenset({
        "wij", "zoeken", "voor", "met", "ons", "onze", "ervaring", "een", "het",
        "van", "bij", "als", "ook", "niet", "naar", "over", "werk", "werken",
        "jij", "jouw", "zijn", "ontwikkelaar",
    }),
    "en": frozenset({
        "the", "and", "with", "for", "you", "your", "our", "we", "are", "to",
        "of", "from", "will", "have", "has", "this", "that", "looking", "team",
        "work", "skills", "required", "join", "seeking", "engineer", "developer",
    }),
}

_INGEST_DIACRITICS: dict[str, str] = {
    "de": "äöüß",
    "fr": "éèêëàâçùûîïôœ",
    "es": "ñáéíóúü¿¡",
    "pt": "ãõçáéíóúâêô",
    "it": "àèéìòù",
}


def _detect_language_iso639(title: str, description: str) -> str:
    """Pure-Python deterministic ISO 639-1 language detector for job ingest."""
    raw = f"{title or ''} {description or ''}".strip()
    if not raw:
        return "en"
    counts = {"ja": 0, "ko": 0, "zh": 0, "ar": 0, "hi": 0, "ru": 0, "alpha": 0}
    for ch in raw:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF:
            counts["ja"] += 1
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F:
            counts["ko"] += 1
        elif 0x4E00 <= code <= 0x9FFF:
            counts["zh"] += 1
        elif 0x0600 <= code <= 0x06FF or 0x0750 <= code <= 0x077F or 0x08A0 <= code <= 0x08FF:
            counts["ar"] += 1
        elif 0x0900 <= code <= 0x097F:
            counts["hi"] += 1
        elif 0x0400 <= code <= 0x04FF:
            counts["ru"] += 1
        if ch.isalpha():
            counts["alpha"] += 1
    if counts["ja"] >= 2:
        return "ja"
    for lang in ("ko", "zh", "ar", "hi", "ru"):
        if counts[lang] >= 3 and (counts["alpha"] == 0 or counts[lang] / counts["alpha"] >= 0.15):
            return lang
    lowered = raw.lower()
    tokens = re.findall(r"[^\W\d_]+", lowered, re.UNICODE)
    if not tokens:
        return "en"
    scores: dict[str, float] = {lang: 0.0 for lang in _INGEST_STOPWORDS}
    for tok in tokens:
        for lang, words in _INGEST_STOPWORDS.items():
            if tok in words:
                scores[lang] += 2.0
    for lang, chars in _INGEST_DIACRITICS.items():
        for ch in chars:
            hits = lowered.count(ch)
            if hits:
                weight = 3.0 if (lang == "de" and ch == "ß") or (lang == "es" and ch in "ñ¿¡") or (lang == "pt" and ch in "ãõ") else 1.0
                scores[lang] += min(hits, 6) * weight
    best_lang = "en"
    best_score = scores["en"]
    for lang, val in scores.items():
        if val > best_score:
            best_score = val
            best_lang = lang
    return best_lang if best_score > 0 else "en"


def upsert_jobs(
    db,
    Job,
    jobs: list[dict],
    fetched_at: datetime,
    *,
    per_source: dict[str, dict[str, int]] | None = None,
) -> dict[str, int]:
    """Write parsed listings. Returns counts.

    - Same (source, external_id, content_hash): already ingested — refresh
      ``fetched_at`` only.
    - Same (source, external_id), new content_hash: old row inactive, new row.
    - Same normalised (title, company) from another source: new row with
      ``duplicate_of_job_id`` pointing at the canonical job, inactive, and
      the ``duplicate-posting`` scam signal.
    """
    counts = _empty_counts()
    canonical: dict[tuple[str, str], tuple[str, str]] = {}
    touched_job_skills: list[tuple[Any, list[str]]] = []
    for row in db.query(Job).filter(Job.is_active.is_(True)).all():
        canonical.setdefault(_normalise_identity(row.title, row.company), (row.id, row.source))

    def _bump(source_name: str, bucket: str) -> None:
        counts[bucket] += 1
        if per_source is not None:
            per_source.setdefault(source_name, _empty_counts())[bucket] += 1

    for job in jobs:
        source_name = str(job["source"])
        existing = db.query(Job).filter(
            Job.source == source_name, Job.external_id == str(job["external_id"])).all()
        same_hash = [r for r in existing if r.content_hash == job["content_hash"]]
        if same_hash:
            same_hash[0].fetched_at = fetched_at
            _bump(source_name, "skipped")
            continue
        is_dup = False
        canonical_id = None
        key = _normalise_identity(job["title"], job["company"])
        entry = canonical.get(key)
        # Cross-source duplicate only: the same posting seen from ANOTHER
        # source. The same source re-appearing here is a content change,
        # handled by the `existing` branch below, not a merge.
        if entry is not None and entry[1] != source_name:
            canonical_id = entry[0]
            is_dup = True
        quality = scoring.assess_job_quality(
            job, is_duplicate=is_dup, now=fetched_at
        )
        signals = [s for s in quality["signals"] if s in scoring.CANONICAL_QUALITY_SIGNAL_SET]
        score = int(quality["score"])
        salary_min = job.get("salary_min")
        salary_max = job.get("salary_max")
        expires_at_raw = job.get("expires_at")
        expires_at_dt: datetime | None = None
        if isinstance(expires_at_raw, datetime):
            expires_at_dt = expires_at_raw
        elif isinstance(expires_at_raw, str) and expires_at_raw.strip():
            try:
                expires_at_dt = datetime.fromisoformat(expires_at_raw)
            except ValueError:
                expires_at_dt = None
        row = Job(source=source_name, external_id=str(job["external_id"]),
                  content_hash=job["content_hash"],
                  title=_truncate(job["title"], "title"),
                  company=_truncate(job["company"], "company"),
                  location=_truncate(job.get("location", ""), "location"),
                  remote=bool(job.get("remote", False)),
                  job_type=job.get("job_type"),
                  industry=_truncate(job.get("industry"), "industry") or None,
                  # Currency honesty: store only the currency stated by the
                  # listing/parser; unstated currency stays NULL (never guessed).
                  salary_currency=job.get("salary_currency") or None,
                  salary_min=float(salary_min) if salary_min is not None else None,
                  salary_max=float(salary_max) if salary_max is not None else None,
                  pay_period=job.get("pay_period"),
                  salary_disclosed=salary_min is not None or salary_max is not None,
                  description=job.get("description", "") or "",
                  posted_at=job.get("posted_at"), url=job.get("url", "") or "",
                  scam_signals=signals, scam_score=score,
                  duplicate_of_job_id=canonical_id if is_dup else None,
                  is_active=not is_dup, fetched_at=fetched_at)
        if hasattr(Job, "language"):
            row.language = job.get("language") or _detect_language_iso639(
                job.get("title", ""), job.get("description", "")
            )
        if hasattr(Job, "quality_status"):
            row.quality_status = quality["quality_status"]
        if hasattr(Job, "expires_at") and expires_at_dt is not None:
            row.expires_at = expires_at_dt
        if existing:
            for old in existing:
                old.is_active = False
            _bump(source_name, "updated")
        elif is_dup:
            _bump(source_name, "merged_duplicates")
        else:
            _bump(source_name, "ingested_new")
        db.add(row)
        db.flush()
        if not is_dup:
            # First live row for this (title, company) becomes the canonical
            # job later duplicates merge into; a content-change refresh
            # replaces the canonical row with the new version.
            canonical[key] = (row.id, row.source)
            extracted_skills = _extract_job_skills(job)
            if extracted_skills:
                touched_job_skills.append((row, extracted_skills))
    _sync_skills_and_market(db, Job, touched_job_skills, fetched_at)
    db.commit()
    return counts


def _normalise_posted_at(jobs: list[dict]) -> None:
    """Convert ISO ``posted_at`` strings emitted by plugins into datetimes."""
    for job in jobs:
        posted = job.get("posted_at")
        if isinstance(posted, str) and posted:
            try:
                job["posted_at"] = datetime.fromisoformat(posted)
            except ValueError:
                job["posted_at"] = None
        elif not posted:
            job["posted_at"] = None


def _load_status(path: Path | None) -> dict:
    if path is not None and path.exists():
        try:
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}
    return {}


def _write_status(path: Path, status: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(status, indent=2, sort_keys=True, default=str))


def _load_state_status(state_store: Any) -> dict[str, Any]:
    if state_store is None:
        return {}
    existing = state_store.get(SEARCH_STATUS_KEY)
    return dict(existing) if isinstance(existing, dict) else {}


def _build_plugin_status_entry(
    name: str,
    info: dict[str, Any],
    *,
    started: datetime,
    finished: datetime,
    counts: dict[str, int],
    portal_status: str | None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prev = previous if isinstance(previous, dict) else {}
    if info.get("status") == "disabled":
        status_str = "disabled"
    else:
        status_str = (
            "blocked"
            if info.get("blocked")
            else ("error" if info.get("error") else "ok")
        )
    finished_iso = finished.isoformat()
    last_success = finished_iso if status_str == "ok" else prev.get("last_success")
    last_success_at = finished_iso if status_str == "ok" else prev.get("last_success_at")
    next_run_due = (
        (finished + timedelta(hours=REFRESH_INTERVAL_HOURS)).isoformat()
        if status_str == "ok"
        else prev.get("next_run_due")
    )
    return {
        "source": name,
        "status": status_str,
        "fetched": int(info.get("fetched", 0)),
        "last_run": finished_iso,
        "last_success": last_success,
        "last_success_at": last_success_at,
        "started_at": started.isoformat(),
        "finished_at": finished_iso,
        "ingested_new": int(counts.get("ingested_new", 0)),
        "updated": int(counts.get("updated", 0)),
        "skipped": int(counts.get("skipped", 0)),
        "merged_duplicates": int(counts.get("merged_duplicates", 0)),
        "error": info.get("error"),
        "blocked": info.get("blocked"),
        "breaker": info.get("breaker"),
        "portal_status": portal_status,
        "refresh_interval_hours": REFRESH_INTERVAL_HOURS,
        "next_run_due": next_run_due,
    }


def run_discover_for_api(
    db,
    Job,
    *,
    query: str = DEFAULT_QUERY,
    location: str = DEFAULT_LOCATION,
    company: str = "",
    source: str | None = None,
    sources: list[str] | None = None,
    plugin_names: list[str] | None = None,
    remote_only: bool = False,
    headed_sources: list[str] | None = None,
    state_store: Any = None,
    dry_run: bool = False,
    registry=None,
    breakers: BreakerRegistry | None = None,
    adzuna_credentials: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Run in-process job discovery against an existing SQLAlchemy session.

    Executes the ``cios_search`` plugin aggregator, upserts listings directly
    into ``db`` (when ``not dry_run``), records per-source status into
    ``state_store`` under ``"search:source_status"`` when provided, and never
    touches ``status.json`` on disk.
    """
    from cios_search.aggregator import JobAggregator
    from cios_search.plugins.sdk.registry import PluginRegistry

    now = datetime.now(UTC)
    if registry is None:
        registry = PluginRegistry()
        registry.discover()
    aggregator = JobAggregator(
        registry,
        breakers=breakers if breakers is not None else _SHARED_BREAKERS,
    )
    if sources is not None:
        selected_plugins: list[str] | None = [s for s in sources if s]
    elif source:
        selected_plugins = [source]
    else:
        selected_plugins = plugin_names

    totals = _empty_counts()
    sources_out: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    try:
        result = aggregator.run(
            query,
            location,
            company,
            plugin_names=selected_plugins,
            remote_only=remote_only,
            headed_sources=headed_sources,
            dry_run=dry_run,
            adzuna_credentials=adzuna_credentials,
        )
    except Exception as exc:  # noqa: BLE001 — aggregator failure is reported, never crashes API
        err = f"Aggregator failed: {type(exc).__name__}: {exc}"
        return {
            "ran_at": now.isoformat(),
            "query": query,
            "location": location,
            "company": company,
            "dry_run": dry_run,
            "totals": totals,
            "sources": sources_out,
            "errors": [err],
            "error": err,
            "portal_status": None,
            "probe_notes": [],
            "stats": {},
        }

    jobs = result["jobs"]
    _normalise_posted_at(jobs)
    per_source_counts: dict[str, dict[str, int]] = {}
    if dry_run:
        deduped = search_client.dedupe_jobs(jobs)
        totals["ingested_new"] = len(deduped)
        for job in deduped:
            src_name = str(job.get("source") or "")
            if src_name:
                per_source_counts.setdefault(src_name, _empty_counts())["ingested_new"] += 1
    elif db is not None and Job is not None:
        totals = upsert_jobs(db, Job, jobs, datetime.now(UTC), per_source=per_source_counts)

    merged_status = _load_state_status(state_store)
    finished = datetime.now(UTC)
    for name, info in result["per_plugin"].items():
        if not isinstance(info, dict):
            msg = "; ".join(str(x) for x in info) if isinstance(info, list) else str(info)
            errors.append(f"{name}: {msg}")
            continue
        entry = _build_plugin_status_entry(
            name,
            info,
            started=now,
            finished=finished,
            counts=per_source_counts.get(name, _empty_counts()),
            portal_status=result.get("portal_status"),
            previous=merged_status.get(name),
        )
        sources_out[name] = entry
        merged_status[name] = entry
        if (
            isinstance(info.get("error"), str)
            and info["error"].strip()
            and (info.get("status") != "disabled" or selected_plugins is not None)
        ):
            errors.append(f"{name}: {info['error'].strip()}")

    if state_store is not None and not dry_run:
        state_store.set(SEARCH_STATUS_KEY, merged_status)

    return {
        "ran_at": now.isoformat(),
        "query": query,
        "location": location,
        "company": company,
        "dry_run": dry_run,
        "totals": totals,
        "sources": sources_out,
        "errors": errors,
        "portal_status": result.get("portal_status"),
        "probe_notes": result.get("probe_notes", []),
        "stats": result.get("stats", {}),
    }


def run_ingest(sources: list[str] | None = None, query: str = DEFAULT_QUERY,
               location: str = DEFAULT_LOCATION, max_pages: int = 1,
               results_per_page: int = 20, database_url: str | None = None,
               dry_run: bool = False,
               status_file: Path | None = DEFAULT_STATUS_FILE,
               state_store: Any = None) -> dict:
    """Run one legacy-fetcher ingestion pass. Returns a JSON-serialisable summary.

    Never raises for a per-source failure: the failure is recorded in the
    source's status entry and the summary, and other sources still run.
    """
    now = datetime.now(UTC)
    wanted = sources or [name for name, cfg in SOURCES.items() if cfg["enabled"]]
    status = _load_state_status(state_store) if state_store is not None else _load_status(status_file)
    SessionLocal: Any = None
    Job: Any = None
    if not dry_run:
        try:
            SessionLocal, Job, init_db = _load_api_models(database_url)
            init_db()
        except Exception as exc:  # noqa: BLE001 — DB unavailable: report, write nothing
            return {
                "ran_at": now.isoformat(), "query": query, "location": location,
                "dry_run": dry_run, "sources": {},
                "totals": _empty_counts(),
                "error": f"Database unavailable, nothing written: {exc}",
            }
    summary: dict = {"ran_at": now.isoformat(), "query": query, "location": location,
                     "dry_run": dry_run, "sources": {},
                     "totals": _empty_counts()}
    db = SessionLocal() if SessionLocal is not None else None
    try:
        for source in wanted:
            started = datetime.now(UTC)
            entry: dict = {"source": source, "status": "unknown", "fetched": 0,
                           "ingested_new": 0, "updated": 0, "skipped": 0,
                           "merged_duplicates": 0, "error": None,
                           "started_at": started.isoformat(),
                           "refresh_interval_hours": REFRESH_INTERVAL_HOURS}
            cfg = SOURCES.get(source)
            if cfg is None:
                entry.update(status="error", error=f"Unknown source: {source}")
            elif not cfg["enabled"]:
                entry.update(status="disabled",
                             error=f"Source {source} is {cfg['status']} — not enabled "
                                   "pending ToS review (docs/scraping/sources.md)")
            else:
                try:
                    fetcher: Any = search_client.FETCHERS[source]
                    kwargs: dict = {"query": query, "location": location,
                                    "max_pages": max_pages}
                    if source == "adzuna":
                        # fetch_adzuna takes `where`, not `location`:
                        # the country is derived from that location.
                        kwargs = {"query": query, "where": location,
                                  "max_pages": max_pages,
                                  "results_per_page": results_per_page}
                    jobs = fetcher(**kwargs)
                    entry["fetched"] = len(jobs)
                    fetched_at = datetime.now(UTC)
                    if dry_run:
                        entry["ingested_new"] = len(search_client.dedupe_jobs(jobs))
                        entry["status"] = "ok"
                    else:
                        assert db is not None and Job is not None
                        counts = upsert_jobs(db, Job, jobs, fetched_at)
                        entry.update(counts)
                        entry["status"] = "ok"
                        entry["last_success"] = fetched_at.isoformat()
                        entry["last_success_at"] = fetched_at.isoformat()
                        for key in ("ingested_new", "updated", "skipped", "merged_duplicates"):
                            summary["totals"][key] += counts[key]
                except (SourceNotEnabled, SourceBlocked, BlockedError, ParserError) as exc:
                    entry.update(status="blocked" if isinstance(exc, (SourceBlocked, BlockedError))
                                 else "error", error=str(exc))
                except Exception as exc:  # noqa: BLE001 — parser/network failure: record, continue
                    entry.update(status="error", error=f"{type(exc).__name__}: {exc}")
            finished = datetime.now(UTC)
            entry["last_run"] = finished.isoformat()
            entry["finished_at"] = finished.isoformat()
            if entry.get("last_success_at"):
                last = datetime.fromisoformat(entry["last_success_at"])
                entry["next_run_due"] = (
                    last + timedelta(hours=REFRESH_INTERVAL_HOURS)).isoformat()
            summary["sources"][source] = entry
            status[source] = entry
    finally:
        if db is not None:
            db.close()
    if not dry_run:
        if state_store is not None:
            state_store.set(SEARCH_STATUS_KEY, status)
        elif status_file is not None:
            _write_status(status_file, status)
    return summary


def run_plugin_ingest(query: str = DEFAULT_QUERY, location: str = DEFAULT_LOCATION,
                      company: str = "", database_url: str | None = None,
                      dry_run: bool = False,
                      status_file: Path | None = DEFAULT_STATUS_FILE,
                      plugin_names: list[str] | None = None,
                      registry=None,
                      state_store: Any = None,
                      adzuna_credentials: dict[str, str | None] | None = None) -> dict:
    """Run the plugin system (PluginRegistry + JobAggregator) for one
    query/location and upsert the pipeline-cleaned jobs.

    Per-plugin status entries record fetched counts, the honest block
    reason (``blocked``), the circuit-breaker state, and the router's
    ``portal_status`` (``portal_unknown`` when a company search found
    no reachable board). Never writes fake/seed jobs: 0 ingested is a
    valid, honest result.
    """
    now = datetime.now(UTC)
    SessionLocal: Any = None
    Job: Any = None
    if not dry_run:
        try:
            SessionLocal, Job, init_db = _load_api_models(database_url)
            init_db()
        except Exception as exc:  # noqa: BLE001 — DB unavailable: report, write nothing
            return {
                "ran_at": now.isoformat(), "query": query,
                "location": location, "company": company,
                "dry_run": dry_run, "sources": {},
                "totals": _empty_counts(),
                "error": f"Database unavailable, nothing written: {exc}",
            }

    db = SessionLocal() if SessionLocal is not None else None
    try:
        summary = run_discover_for_api(
            db,
            Job,
            query=query,
            location=location,
            company=company,
            plugin_names=plugin_names,
            state_store=state_store,
            dry_run=dry_run,
            registry=registry,
            adzuna_credentials=adzuna_credentials,
        )
    finally:
        if db is not None:
            db.close()

    if state_store is None and status_file is not None and not dry_run and "error" not in summary:
        status = _load_status(status_file)
        for name, entry in summary["sources"].items():
            if name != "_totals":
                status[name] = entry
        _write_status(status_file, status)

    summary["sources"]["_totals"] = dict(summary["totals"])
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CIOS job search ingestion runner")
    parser.add_argument("--source", action="append", dest="sources",
                        help="Source to run (repeatable; default: all enabled sources)")
    parser.add_argument("--query", default=DEFAULT_QUERY)
    parser.add_argument("--location", default=DEFAULT_LOCATION)
    parser.add_argument("--max-pages", type=int, default=1)
    parser.add_argument("--results-per-page", type=int, default=20)
    parser.add_argument("--database-url", default=None,
                        help="SQLAlchemy URL; default CIOS_DATABASE_URL or "
                             "sqlite:///<repo>/apps/api/cios.db (the app DB "
                             "the API reads — the single source of truth)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch, parse, dedupe and score, but write nothing")
    parser.add_argument("--status-file", default=str(DEFAULT_STATUS_FILE))
    parser.add_argument("--plugins", action="store_true",
                        help="Run the plugin system (PluginRegistry + "
                             "JobAggregator) instead of the legacy fetchers")
    parser.add_argument("--company", default="",
                        help="Company-scoped plugin search (board slug/name)")
    parser.add_argument("--plugin", action="append", dest="plugin_names",
                        help="Plugin to run (repeatable; default: all enabled "
                             "plugins for the region)")
    args = parser.parse_args(argv)
    database_url = args.database_url or os.environ.get("CIOS_DATABASE_URL") or \
        f"sqlite:///{DEFAULT_DB_FILE}"
    if args.plugins:
        summary = run_plugin_ingest(
            query=args.query, location=args.location, company=args.company,
            database_url=database_url, dry_run=args.dry_run,
            status_file=Path(args.status_file), plugin_names=args.plugin_names)
        print(json.dumps(summary, indent=2, default=str))
        return 0
    summary = run_ingest(sources=args.sources, query=args.query, location=args.location,
                         max_pages=args.max_pages, results_per_page=args.results_per_page,
                         database_url=database_url, dry_run=args.dry_run,
                         status_file=Path(args.status_file))
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

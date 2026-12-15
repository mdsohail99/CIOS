"""Matching: skills taxonomy aliases, rapidfuzz fuzzy matching, ISO 639-1
language detection, and V2 5-part job scoring engine.

Deterministic for fixed inputs. Zero ML/torch/sentence-transformers
dependencies. Cross-currency salary comparison strictly uses core.fx or an
injected fx_converter — never assumes 1:1.
"""
from __future__ import annotations

import inspect
import math
import re
from collections.abc import Callable
from typing import Any

from rapidfuzz import fuzz

from ..core import fx as core_fx
from ..core.fx import FxUnavailable, convert, get_rates

_ORIG_GET_RATES = get_rates

# ---------------------------------------------------------------------------
# Skills taxonomy & fuzzy helpers (backwards-compatible exports)
# ---------------------------------------------------------------------------

ALIASES: dict[str, str] = {
    "js": "javascript",
    "ts": "typescript",
    "py": "python",
    "py3": "python",
    "python3": "python",
    "reactjs": "react",
    "react.js": "react",
    "nextjs": "next.js",
    "next": "next.js",
    "vuejs": "vue",
    "vue.js": "vue",
    "node": "nodejs",
    "node.js": "nodejs",
    "expressjs": "express",
    "express.js": "express",
    "nestjs": "nestjs",
    "nest.js": "nestjs",
    "k8s": "kubernetes",
    "k3s": "kubernetes",
    "eks": "kubernetes",
    "gke": "kubernetes",
    "aks": "kubernetes",
    "aws": "amazon web services",
    "gcp": "google cloud platform",
    "azure": "microsoft azure",
    "postgres": "postgresql",
    "postgre": "postgresql",
    "psql": "postgresql",
    "pg": "postgresql",
    "mongo": "mongodb",
    "ci/cd": "continuous integration",
    "cicd": "continuous integration",
    "gh actions": "github actions",
    "gha": "github actions",
    "tf": "terraform",
    "golang": "go",
    "cpp": "c++",
    "csharp": "c#",
    "tailwind": "tailwind css",
    "tailwindcss": "tailwind css",
    "sklearn": "scikit-learn",
    "scikit learn": "scikit-learn",
    "drf": "django rest framework",
    "django-rest-framework": "django rest framework",
    "docker-compose": "docker",
    "ml": "machine learning",
    "dl": "deep learning",
    "llm": "large language models",
    "llms": "large language models",
    "rest api": "rest",
    "restful": "rest",
    "sql server": "mssql",
}

_CORE_TECH_SKILLS: tuple[str, ...] = (
    "python", "javascript", "typescript", "react", "vue", "angular", "nodejs",
    "java", "go", "rust", "c++", "c#", "ruby", "php", "swift", "kotlin",
    "sql", "postgresql", "mysql", "mongodb", "redis", "kafka", "graphql", "rest",
    "fastapi", "django", "flask", "spring", "docker", "kubernetes", "terraform",
    "amazon web services", "google cloud platform", "microsoft azure",
    "linux", "git", "github actions", "continuous integration",
    "playwright", "cypress", "pytest", "machine learning", "deep learning",
    "pytorch", "tensorflow", "scikit-learn", "pandas", "spark", "dbt", "snowflake",
    "airflow", "large language models",
)

_CANONICAL_POOL: tuple[str, ...] = tuple(
    dict.fromkeys([*ALIASES.values(), *ALIASES.keys(), *_CORE_TECH_SKILLS])
)


def canonical_skill(name: str) -> str:
    key = name.strip().lower()
    return ALIASES.get(key, key)


def fuzzy_ratio(a: str, b: str) -> float:
    """Normalized rapidfuzz similarity ratio (0..100)."""
    sa = (a or "").strip().lower()
    sb = (b or "").strip().lower()
    if not sa or not sb:
        return 0.0
    return float(fuzz.ratio(sa, sb))


def fuzzy_partial_ratio(a: str, b: str) -> float:
    """Normalized rapidfuzz partial ratio (0..100)."""
    sa = (a or "").strip().lower()
    sb = (b or "").strip().lower()
    if not sa or not sb:
        return 0.0
    return float(fuzz.partial_ratio(sa, sb))


def _skill_boundary_present(skill_lower: str, text_lower: str) -> bool:
    if not skill_lower or not text_lower:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(skill_lower) + r"(?![a-z0-9])"
    return re.search(pattern, text_lower) is not None


def extract_skills_from_text(text: str, taxonomy: list[str] | None = None) -> list[str]:
    lowered = (text or "").lower()
    pool = taxonomy or list(_CANONICAL_POOL)
    found: list[str] = []
    for skill in pool:
        s_low = str(skill).strip().lower()
        if not s_low:
            continue
        matched = (
            _skill_boundary_present(s_low, lowered)
            if taxonomy is None
            else (s_low in lowered if len(s_low) > 2 else _skill_boundary_present(s_low, lowered))
        )
        if matched:
            canon = canonical_skill(s_low)
            if canon not in found:
                found.append(canon)
    return found


def match_score(required: list[str], user_skills: list[str]) -> tuple[int, list[str], list[str]]:
    req = [canonical_skill(s) for s in required]
    mine = {canonical_skill(s) for s in user_skills}
    matched = [s for s in req if s in mine]
    missing = [s for s in req if s not in mine]
    score = round(len(matched) / len(req) * 100) if req else 100
    return score, matched, missing


def resolve_job_required_skills(db: Any, job: Any) -> list[str]:
    """Return canonical required skills from ``JobSkill`` rows, falling back to
    title + description skill extraction when ``job_skills`` has no rows."""
    from ..models.models import JobSkill, Skill

    rows = (
        db.query(Skill.name)
        .join(JobSkill, JobSkill.skill_id == Skill.id)
        .filter(JobSkill.job_id == job.id)
        .all()
    )
    if rows:
        return list(dict.fromkeys(canonical_skill(r[0]) for r in rows if r[0]))
    return extract_skills_from_text(
        f"{getattr(job, 'title', '') or ''} {getattr(job, 'description', '') or ''}"
    )


def ats_score(matched: int, total: int) -> int:
    """ATS breakdown: base 55 + matched/total * 42, capped at 100."""
    if total <= 0:
        return 55
    return min(100, round(55 + (matched / total) * 42))


# ---------------------------------------------------------------------------
# Pure-Python deterministic ISO 639-1 language detector
# ---------------------------------------------------------------------------

# Distinctive high-signal stopwords (weight 2.0) + light common tokens (weight 0.5)
_LANG_STOPWORDS_STRONG: dict[str, frozenset[str]] = {
    "de": frozenset({
        "wir", "suchen", "einen", "eine", "einem", "einer", "und", "mit", "für",
        "fuer", "der", "die", "das", "sind", "ist", "sie", "ihre", "unser",
        "unsere", "unserem", "erfahrung", "kenntnisse", "bei", "von", "zum",
        "zur", "auf", "als", "auch", "nicht", "oder", "über", "ueber", "arbeiten",
        "softwareentwickler", "entwickler",
    }),
    "fr": frozenset({
        "nous", "recherchons", "pour", "rejoindre", "notre", "équipe", "equipe",
        "avec", "dans", "vous", "votre", "une", "des", "les", "est", "sont",
        "qui", "sur", "par", "aux", "du", "et", "ou", "expérience", "experience",
        "expérimenté", "experimente", "ingénieur", "ingenieur", "logiciel",
        "poste", "compétences", "competences",
    }),
    "es": frozenset({
        "buscamos", "para", "con", "nuestro", "nuestra", "equipo", "experiencia",
        "los", "las", "unos", "unas", "una", "del", "por", "sobre", "trabajar",
        "como", "requisitos", "funciones", "también", "tambien", "más", "mas",
        "son", "ingeniero", "desarrollador",
    }),
    "pt": frozenset({
        "procuramos", "para", "com", "nosso", "nossa", "equipe", "experiência",
        "experiencia", "dos", "das", "uma", "por", "vaga", "trabalho", "você",
        "voce", "também", "tambem", "não", "nao", "são", "sao", "desenvolvedor",
        "engenheiro", "habilidades",
    }),
    "it": frozenset({
        "cerchiamo", "per", "con", "nostro", "nostra", "esperienza", "della",
        "dei", "degli", "nel", "nella", "gli", "una", "lavoro", "sviluppatore",
        "competenze", "requisiti", "sede", "anche", "più", "piu", "che", "sono",
        "ingegnere",
    }),
    "nl": frozenset({
        "wij", "zoeken", "voor", "met", "ons", "onze", "ervaring", "een", "het",
        "van", "bij", "als", "ook", "niet", "naar", "over", "werk", "werken",
        "jij", "jouw", "zijn", "ontwikkelaar", "functie",
    }),
    "en": frozenset({
        "the", "and", "with", "for", "you", "your", "our", "we", "are", "to",
        "of", "from", "will", "have", "has", "this", "that", "looking", "team",
        "work", "skills", "required", "requirements", "responsibilities",
        "join", "seeking", "engineer", "developer",
    }),
}

_LANG_DIACRITICS: dict[str, str] = {
    "de": "äöüß",
    "fr": "éèêëàâçùûîïôœ",
    "es": "ñáéíóúü¿¡",
    "pt": "ãõçáéíóúâêô",
    "it": "àèéìòù",
}


def detect_language(text: str) -> str:
    """Deterministic pure-Python ISO 639-1 language detector.

    Checks Unicode script blocks first (Japanese, Korean, Chinese, Arabic,
    Hindi, Russian), then scores Latin-script European languages using
    stopword + diacritic heuristics. Falls back cleanly to ``"en"``.
    """
    raw = (text or "").strip()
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

    # Japanese uses Kanji (0x4E00..0x9FFF) alongside Kana: if Kana is present, classify as ja.
    if counts["ja"] >= 2:
        return "ja"
    for lang in ("ko", "zh", "ar", "hi", "ru"):
        if counts[lang] >= 3 and (counts["alpha"] == 0 or counts[lang] / counts["alpha"] >= 0.15):
            return lang

    lowered = raw.lower()
    tokens = re.findall(r"[^\W\d_]+", lowered, re.UNICODE)
    if not tokens:
        return "en"

    scores: dict[str, float] = {lang: 0.0 for lang in _LANG_STOPWORDS_STRONG}
    for tok in tokens:
        for lang, words in _LANG_STOPWORDS_STRONG.items():
            if tok in words:
                scores[lang] += 2.0

    # Diacritic cues break ties and disambiguate short European postings
    for lang, chars in _LANG_DIACRITICS.items():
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


# ---------------------------------------------------------------------------
# V2 5-part scoring engine
# ---------------------------------------------------------------------------

_TITLE_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("engineer", "developer", "programmer", "swe", "sde", "dev"),
    ("frontend", "front-end"),
    ("backend", "back-end"),
    ("fullstack", "full-stack"),
    ("devops", "sre"),
    ("ml", "ai"),
)

_TITLE_SYNONYM_MAP: dict[str, str] = {
    alias: group[0]
    for group in _TITLE_SYNONYM_GROUPS
    for alias in group
}


def _title_tokens(text: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9+#]+", (text or "").lower()))
    return {_TITLE_SYNONYM_MAP.get(tok, tok) for tok in tokens}


def score_title_match(
    job_title: str,
    target_roles: list[str],
    *,
    search_query: str = "",
) -> tuple[int | None, str]:
    """Score job title similarity against target roles (and optional search_query)."""
    title = (job_title or "").strip()
    roles = [str(r).strip() for r in (target_roles or []) if str(r).strip()]
    q = (search_query or "").strip()
    if q and q.lower() not in {r.lower() for r in roles}:
        roles.insert(0, q)

    if not title or not roles:
        return None, "no_title_or_targets"

    job_toks = _title_tokens(title)
    if not job_toks:
        return None, "no_title_or_targets"

    best = 0.0
    for role in roles:
        role_toks = _title_tokens(role)
        if not role_toks:
            continue
        matched_count = 0
        for r_tok in role_toks:
            if r_tok in job_toks or (
                len(r_tok) >= 4
                and any(
                    len(j_tok) >= 4 and fuzz.ratio(r_tok, j_tok) >= 80.0
                    for j_tok in job_toks
                )
            ):
                matched_count += 1
        score = (matched_count / max(len(job_toks), len(role_toks))) * 100.0
        best = max(best, score)

    rounded = round(best)
    if rounded >= 80:
        label = "strong_match"
    elif rounded >= 40:
        label = "partial_match"
    elif rounded > 0:
        label = "weak_match"
    else:
        label = "no_match"
    return rounded, label


def _skill_matches_user(req_canon: str, user_set: set[str], user_list: list[str]) -> bool:
    if req_canon in user_set:
        return True
    if len(req_canon) < 4:
        return False
    return any(
        len(u) >= 4 and fuzz.ratio(req_canon, u) >= 85.0
        for u in user_list
    )


def score_tech_stack(
    required_skills: list[str],
    description: str,
    user_skills_list: list[str],
) -> tuple[int | None, str, list[str], list[str]]:
    """Score tech stack overlap using canonical_skill + rapidfuzz fuzzy matching."""
    user_canon = list(dict.fromkeys(
        canonical_skill(str(s)) for s in (user_skills_list or []) if str(s).strip()
    ))
    user_set = set(user_canon)

    req = [canonical_skill(str(s)) for s in (required_skills or []) if str(s).strip()]
    if not req and not user_canon:
        return None, "no_profile_skills", [], []
    if not req:
        req = extract_skills_from_text(description or "")
    if not req:
        return None, "no_skill_data", [], []

    matched: list[str] = []
    missing: list[str] = []
    for skill in req:
        if _skill_matches_user(skill, user_set, user_canon):
            matched.append(skill)
        else:
            missing.append(skill)

    score = round((len(matched) / len(req)) * 100)
    if score >= 80:
        label = "strong_match"
    elif score >= 40:
        label = "partial_match"
    elif score > 0:
        label = "weak_match"
    else:
        label = "no_match"
    return score, label, matched, missing


_CITY_ALIAS_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"bangalore", "bengaluru", "blr"}),
    frozenset({"mumbai", "bombay"}),
    frozenset({"chennai", "madras"}),
    frozenset({"kolkata", "calcutta"}),
    frozenset({"delhi", "new delhi"}),
    frozenset({"san francisco", "sf"}),
    frozenset({"new york", "nyc", "ny"}),
    frozenset({"london", "ldn"}),
    frozenset({"sydney", "syd"}),
    frozenset({"melbourne", "mel"}),
    frozenset({"singapore", "sg"}),
    frozenset({"toronto", "yyz"}),
)

_CITY_ALIASES: dict[str, frozenset[str]] = {
    alias: group
    for group in _CITY_ALIAS_GROUPS
    for alias in group
}

_REMOTE_WORDS = ("remote", "anywhere", "work from home", "wfh", "worldwide")


def _alias_in_location(alias: str, job_loc: str) -> bool:
    if len(alias) <= 3:
        return re.search(r"\b" + re.escape(alias) + r"\b", job_loc) is not None
    return alias in job_loc


def score_location_fit(
    job_location: str,
    job_remote: bool,
    preferred_locations: list[str],
    remote_preference: str | None,
) -> tuple[int | None, str]:
    """Score location fit with V2 city aliases, fuzzy match, and remote preference."""
    job_loc = (job_location or "").strip().lower()
    prefs = [str(p).strip().lower() for p in (preferred_locations or []) if str(p).strip()]
    pref_mode = (remote_preference or "").strip().lower() or None

    is_remote_job = bool(job_remote) or any(w in job_loc for w in _REMOTE_WORDS)
    accepts_remote = pref_mode in ("remote", "hybrid", "any") or any(
        w in p for p in prefs for w in ("remote", "anywhere", "worldwide")
    )

    if is_remote_job and accepts_remote:
        return 100, "remote_match"

    if pref_mode == "remote" and not is_remote_job and job_loc:
        return 0, "work_mode_mismatch"

    if not prefs:
        return None, "no_profile_locations"

    if not job_loc:
        return None, "no_location_data"

    for pref in prefs:
        if pref in ("remote", "anywhere", "worldwide"):
            continue
        city = pref.split(",")[0].strip()
        if pref == job_loc or (len(city) > 2 and city in job_loc):
            return 100, "location_match"
        aliases = _CITY_ALIASES.get(city)
        if aliases and any(_alias_in_location(a, job_loc) for a in aliases):
            return 100, "location_match"
        if len(city) >= 4 and (
            fuzz.partial_ratio(city, job_loc) >= 85.0
            or fuzz.token_set_ratio(pref, job_loc) >= 82.0
        ):
            return 100, "location_match"

    return 0, "location_mismatch"


def _annualize_salary(amount: float, pay_period: str | None, hours_per_week: int) -> float:
    period = (pay_period or "").strip().lower()
    hours = max(1, int(hours_per_week or 40))
    if period in ("hour", "hourly", "hr") or "hour" in period or "/hr" in period:
        return amount * hours * 52
    if period in ("day", "daily") or "day" in period:
        return amount * 5 * 52
    if period in ("week", "weekly") or "week" in period:
        return amount * 52
    if period in ("month", "monthly") or "month" in period:
        return amount * 12
    return amount


def _convert_salary(
    amount: float,
    from_ccy: str,
    to_ccy: str,
    fx_converter: Any,
) -> float | None:
    if fx_converter is not None:
        if hasattr(fx_converter, "amount_in_user_currency"):
            return fx_converter.amount_in_user_currency(amount, from_ccy)
        if callable(fx_converter):
            try:
                sig = inspect.signature(fx_converter)
                positional = [
                    p for p in sig.parameters.values()
                    if p.kind in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
                if len(positional) >= 3:
                    return fx_converter(amount, from_ccy, to_ccy)
                return fx_converter(amount, from_ccy)
            except FxUnavailable:
                return None
    fetch_fn = get_rates if get_rates is not _ORIG_GET_RATES else core_fx.get_rates
    try:
        rates = fetch_fn(to_ccy)
    except FxUnavailable:
        return None
    return convert(amount, from_ccy, to_ccy, rates)


def _safe_nonneg_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0.0:
        return None
    return parsed


def _safe_hours(value: Any, default: int = 40) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return int(parsed)


def score_salary_fit(
    salary_max: float | None,
    salary_currency: str | None,
    pay_period: str | None,
    profile_salary_min: float | None,
    user_currency: str,
    *,
    hours_per_week: int = 40,
    fx_converter: Callable | Any | None = None,
) -> tuple[int | None, str]:
    """Compare job salary_max against profile_salary_min using real FX only."""
    s_max = _safe_nonneg_float(salary_max)
    p_min = _safe_nonneg_float(profile_salary_min)
    if s_max is None or p_min is None:
        return None, "no_salary_data"

    s_max = _annualize_salary(s_max, pay_period, _safe_hours(hours_per_week))

    job_ccy = (salary_currency or "").strip().upper() or None
    usr_ccy = (user_currency or "").strip().upper() or "USD"
    if job_ccy is None:
        return None, "currency_unpriced"

    if job_ccy != usr_ccy:
        converted = _convert_salary(s_max, job_ccy, usr_ccy, fx_converter)
        if converted is None:
            return None, "fx_unavailable"
        s_max = float(converted)

    if p_min == 0:
        return 100, "salary_above_min"

    if s_max >= p_min:
        ratio = min(s_max / p_min, 2.0)
        return min(round(ratio * 50.0), 100), "salary_above_min"

    ratio = s_max / p_min
    return round(ratio * 40.0), "salary_below_min"


CANONICAL_SENIORITY_LEVELS: tuple[str, ...] = (
    "intern",
    "junior",
    "mid",
    "senior",
    "staff",
    "lead",
    "principal",
    "director",
)

_YEAR_BOUNDS: tuple[tuple[int, int], ...] = (
    (0, 1),    # intern (0)
    (1, 3),    # junior (1-2)
    (3, 6),    # mid (3-5)
    (6, 8),    # senior (6-7)
    (8, 12),   # staff (8-11)
    (8, 15),   # lead
    (12, 20),  # principal
    (12, 30),  # director
)

_SENIORITY_ALIASES: dict[str, str] = {
    "entry": "junior",
    "entry-level": "junior",
    "entry level": "junior",
    "associate": "junior",
    "jr": "junior",
    "mid-level": "mid",
    "mid level": "mid",
    "intermediate": "mid",
    "sr": "senior",
    "tech lead": "lead",
    "engineering manager": "lead",
    "manager": "lead",
    "vp": "director",
    "head": "director",
    "cto": "director",
}

_TECH_ROLE_MARKERS: tuple[str, ...] = (
    "engineer", "developer", "software", "swe", "sde", "programmer",
    "architect", "devops", "sre", "backend", "frontend", "full stack",
    "data scientist", "machine learning", "ml", "scientist", "researcher",
    "qa", "test",
)


def _level_from_years(years: float) -> str:
    for idx, (lo, hi) in enumerate(_YEAR_BOUNDS):
        if lo <= years < hi:
            return CANONICAL_SENIORITY_LEVELS[idx]
    return "director"


def _extract_required_years(description: str) -> int | None:
    if not description:
        return None
    patterns = (
        r"(\d+)\+?\s*(?:years?|yrs?)\s*(?:of\s+)?experience",
        r"experience\s*(?:of\s+)?(\d+)\+?\s*(?:years?|yrs?)",
        r"(\d+)\s*\+?\s*(?:years?|yrs?)(?:\s+of\s+)?(?:required|preferred|minimum)?",
    )
    found: list[int] = []
    for pat in patterns:
        for match in re.findall(pat, description, re.IGNORECASE):
            try:
                val = int(match)
                if 0 <= val <= 40:
                    found.append(val)
            except (TypeError, ValueError):
                continue
    return max(found) if found else None


def _level_from_title(title: str) -> str | None:
    if not title:
        return None
    title_l = title.lower()
    for level in CANONICAL_SENIORITY_LEVELS:
        if level == "staff":
            if "staff" in title_l and any(m in title_l for m in _TECH_ROLE_MARKERS):
                return "staff"
            continue
        if re.search(r"\b" + re.escape(level) + r"\b", title_l):
            return level
    for alias, canonical in _SENIORITY_ALIASES.items():
        if re.search(r"\b" + re.escape(alias) + r"\b", title_l):
            return canonical
    return None


def score_seniority(
    job_title: str,
    description: str,
    experience_years: int | None,
    target_roles: list[str],
) -> tuple[int | None, str]:
    """Score candidate-to-job seniority fit along V2's intern..director ladder."""
    profile_level: str | None = None
    if experience_years is not None and not isinstance(experience_years, bool):
        try:
            yrs = float(experience_years)
            if math.isfinite(yrs) and yrs >= 0:
                profile_level = _level_from_years(yrs)
        except (TypeError, ValueError):
            profile_level = None

    if profile_level is None:
        for role in (target_roles or []):
            detected = _level_from_title(str(role))
            if detected:
                profile_level = detected
                break

    if profile_level is None:
        return None, "no_seniority_data"

    profile_idx = CANONICAL_SENIORITY_LEVELS.index(profile_level)
    required_years = _extract_required_years(description or "")
    title_level = _level_from_title(job_title or "")

    if required_years is not None:
        job_level = _level_from_years(float(required_years))
        job_idx = CANONICAL_SENIORITY_LEVELS.index(job_level)
        if title_level is not None:
            job_idx = max(job_idx, CANONICAL_SENIORITY_LEVELS.index(title_level))
    elif title_level is not None:
        job_idx = CANONICAL_SENIORITY_LEVELS.index(title_level)
    else:
        return None, "no_level_indicator"

    diff = abs(job_idx - profile_idx)
    if diff == 0:
        return 100, "exact_match"
    if diff == 1:
        return 75, "close_match"
    if diff == 2:
        return 40, "moderate_mismatch"
    return 0, "far_mismatch"


def _attr(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


_COMPONENT_WEIGHTS: tuple[tuple[str, int], ...] = (
    ("titleMatch", 20),
    ("techStack", 35),
    ("locationFit", 15),
    ("salaryFit", 15),
    ("seniority", 15),
)


def score_job_5part(
    *,
    job: Any,
    required_skills: list[str],
    user_skills: list[str],
    profile: Any,
    settings: Any,
    user_currency: str,
    fx_converter: Callable | Any | None = None,
    search_query: str = "",
) -> dict[str, Any]:
    """Compute weighted 5-part score + breakdown + reasons for one job."""
    job_title = str(_attr(job, "title", "") or "")
    job_desc = str(_attr(job, "description", "") or "")
    job_loc = str(_attr(job, "location", "") or "")
    job_remote = bool(_attr(job, "remote", False))
    job_salary_max = _safe_nonneg_float(_attr(job, "salary_max", None))
    job_salary_currency = _attr(job, "salary_currency", None)
    job_pay_period = _attr(job, "pay_period", None)

    target_roles = list(_attr(profile, "roles", None) or _attr(settings, "roles", None) or [])
    pref_locs = list(
        _attr(profile, "location", None)
        or _attr(profile, "locations", None)
        or _attr(settings, "locations", None)
        or []
    )
    remote_pref = _attr(profile, "remote_preference", None)
    raw_exp_years = _attr(profile, "experience_years", None)
    exp_years = None if isinstance(raw_exp_years, bool) else raw_exp_years
    prof_sal_raw = _attr(profile, "salary_min", None)
    sett_sal_raw = _attr(settings, "salary_min", None)
    sal_candidates = [
        c for c in (_safe_nonneg_float(prof_sal_raw), _safe_nonneg_float(sett_sal_raw))
        if c is not None
    ]
    profile_salary_min = max(sal_candidates) if sal_candidates else None
    hours_per_week = _safe_hours(_attr(settings, "hours_per_week", 40))

    title_score, title_label = score_title_match(
        job_title, target_roles, search_query=search_query
    )
    tech_score, _tech_label, matched_skills, missing_skills = score_tech_stack(
        required_skills, job_desc, user_skills
    )
    loc_score, loc_label = score_location_fit(
        job_loc, job_remote, pref_locs, remote_pref
    )
    sal_score, sal_label = score_salary_fit(
        job_salary_max,
        job_salary_currency,
        job_pay_period,
        profile_salary_min,
        user_currency,
        hours_per_week=hours_per_week,
        fx_converter=fx_converter,
    )
    sen_score, sen_label = score_seniority(
        job_title, job_desc, exp_years, target_roles
    )

    breakdown: dict[str, int | None] = {
        "titleMatch": title_score,
        "techStack": tech_score,
        "locationFit": loc_score,
        "salaryFit": sal_score,
        "seniority": sen_score,
    }

    weighted_sum = 0.0
    total_weight = 0
    for key, weight in _COMPONENT_WEIGHTS:
        val = breakdown[key]
        if val is not None:
            weighted_sum += val * weight
            total_weight += weight

    if total_weight <= 0:
        fallback, _m, _x = match_score(required_skills, user_skills)
        total_score = fallback
    else:
        total_score = round(weighted_sum / total_weight)

    reasons: list[str] = []
    if tech_score is not None:
        total_req = len(matched_skills) + len(missing_skills)
        if required_skills:
            reasons.append(f"Matched {tech_score}% of required skills ({len(matched_skills)}/{total_req})")
        else:
            reasons.append(f"Matched {tech_score}% of description skills ({len(matched_skills)}/{total_req})")
    if title_score is not None:
        reasons.append(f"Title match: {title_score}% ({title_label.replace('_', ' ')})")
    if loc_score is not None:
        reasons.append(f"Location fit: {loc_score}% ({loc_label.replace('_', ' ')})")
    if sal_score is not None:
        reasons.append(f"Salary fit: {sal_score}% ({sal_label.replace('_', ' ')})")
    if sen_score is not None:
        reasons.append(f"Seniority fit: {sen_score}% ({sen_label.replace('_', ' ')})")

    return {
        "score": max(0, min(100, int(total_score))),
        "reasons": reasons,
        "breakdown": breakdown,
    }

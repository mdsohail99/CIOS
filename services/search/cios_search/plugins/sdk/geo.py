"""Offline worldwide GeoNames / ISO-3166 gazetteer & structured location engine.

Loads the bundled compact index ``cios_search/plugins/sdk/geo_data.json.gz``
lazily once using Python's standard library only (zero external runtime
dependencies). Provides:
  - Structured, segment-aware location parsing (countries, admin1 states/
    provinces, US/AU/CA state abbreviations, and ~70k worldwide GeoNames
    cities with diacritic folding and exonym/endonym aliases).
  - Context-based disambiguation (e.g. "London, Ontario" vs "London, UK",
    "Portland, ME" vs "Portland, OR", "Sydney, NSW" vs "Sydney, NS").
  - Short-word collision guards so 2-3 char town names in GeoNames ("la",
    "or", "in", "au", "wa", "bay", "of", "man", "est") never hijack ordinary
    words or multi-word names ("New York", "Bay Area", "University Park").
  - Metro suburb matching within the same (country, admin1) while rejecting
    distinct cities in the same state.
  - Region routing (``resolve_region``) for global + regional job search
    plugins with zero hardcoded default city.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

_DATA_PATH = Path(__file__).with_name("geo_data.json.gz")

_EXTRA_TRANSLIT = str.maketrans({
    "ł": "l", "Ł": "l",
    "ø": "o", "Ø": "o",
    "đ": "d", "Đ": "d",
    "ð": "d", "Ð": "d",
    "þ": "th", "Þ": "th",
    "ß": "ss",
    "æ": "ae", "Æ": "ae",
    "œ": "oe", "Œ": "oe",
    "ı": "i", "İ": "i",
})

_PREPOSITION_LIKE_CODES = frozenset({
    "in", "on", "or", "at", "me", "as", "to", "by", "of",
    "is", "it", "no", "so", "do", "go", "up", "we", "he", "my", "an",
})

_METRO_SLANG: dict[str, str] = {
    "sf": "san francisco",
    "s.f.": "san francisco",
    "nyc": "new york",
    "la": "los angeles",
    "blr": "bangalore",
    "hyd": "hyderabad",
    "kl": "kuala lumpur",
    "ldn": "london",
    "sg": "singapore",
    "hk": "hong kong",
}

_METRO_PHRASES: dict[str, str] = {
    "bay area": "san francisco",
    "san francisco bay area": "san francisco",
    "sf bay area": "san francisco",
    "silicon valley": "san francisco",
    "dfw": "dallas",
    "twin cities": "minneapolis",
    "research triangle": "raleigh",
}

_FORBIDDEN_SHORT_CITY_WORDS = frozenset({
    "of", "or", "in", "at", "by", "to", "on", "as", "is", "it", "no", "so",
    "do", "go", "up", "we", "he", "my", "us", "an", "the", "and", "for",
    "are", "was", "not", "but", "all", "any", "can", "had", "her", "his",
    "one", "our", "out", "day", "get", "has", "him", "how", "man", "new",
    "now", "old", "see", "two", "way", "who", "boy", "did", "its", "let",
    "put", "say", "she", "too", "use", "bay", "est", "san", "sea", "oak",
    "red", "big", "sun", "air", "six", "ten", "me", "la",
})

_CITY_STATE_COUNTRIES = frozenset({
    "sg", "hk", "lu", "mc", "dj", "mo", "sm", "va", "gi", "bm",
})

_MACRO_REGIONS = frozenset({
    "europe", "eu", "emea", "apac", "latam", "north america", "south america", "middle east",
})

_CANONICAL_DISPLAY_OVERRIDES: dict[str, str] = {
    "bengaluru": "bangalore",
    "new york city": "new york",
    "frankfurt am main": "frankfurt",
}

_EXTRA_COUNTRY_ALIASES: dict[str, str] = {
    "deutschland": "de",
    "osterreich": "at",
    "schweiz": "ch",
    "suisse": "ch",
    "svizzera": "ch",
    "espana": "es",
    "italia": "it",
    "frankreich": "fr",
    "nederland": "nl",
    "belgie": "be",
    "belgique": "be",
    "sverige": "se",
    "norge": "no",
    "danmark": "dk",
    "suomi": "fi",
    "polska": "pl",
    "brasil": "br",
    "nippon": "jp",
    "nihon": "jp",
}

_WORK_MODE_EXACT = frozenset({
    "remote", "hybrid", "flexible", "onsite", "on-site", "on site",
    "in-office", "in office", "work from home", "wfh", "anywhere",
    "worldwide", "global", "telecommute", "remote only", "remote-only",
    "remote friendly", "remote-friendly", "fully remote", "100% remote",
})

_WORK_MODE_EDGE_RE = re.compile(
    r"^(?:100%\s+)?(?:fully\s+)?(?:remote|hybrid|flexible|onsite|on-site|wfh|work from home)\b[\s:,\-–—/]*|"
    r"[\s:,\-–—/]*\b(?:remote|hybrid|flexible|onsite|on-site|wfh|work from home)(?:\s+only)?$",
    re.IGNORECASE,
)

_DECORATIVE_PREFIX_RE = re.compile(
    r"^(?:greater|city of|state of|province of|canton of|metropolitan)\s+",
    re.IGNORECASE,
)
_DECORATIVE_SUFFIX_RE = re.compile(
    r"\s+(?:metropolitan area|metro area|area|metro|region)$",
    re.IGNORECASE,
)

_SEGMENT_SPLIT_RE = re.compile(r"[,/|;()]+|\s+[-–—]\s+")

_LATAM_EXTRA_COUNTRIES = frozenset({
    "mx", "gt", "bz", "hn", "sv", "ni", "cr", "pa", "cu", "do", "ht", "pr", "jm",
})
_MIDDLE_EAST_COUNTRIES = frozenset({
    "ae", "sa", "qa", "om", "bh", "kw", "eg", "jo", "lb", "il", "iq", "ir", "sy", "ye", "ps", "tr",
})
_REGION_EXACT_OVERRIDES: dict[str, tuple[str, str]] = {
    "eu": ("EU", "europe"),
    "europe": ("EU", "europe"),
    "me": ("ME", "me"),
    "middle east": ("ME", "me"),
    "apac": ("", "apac"),
    "emea": ("", "europe"),
}


class CityEntry(NamedTuple):
    canonical: str
    country: str
    admin1: str
    pop: int
    feature_code: str
    lat: float
    lon: float


class CountryEntry(NamedTuple):
    iso2: str
    iso3: str
    name: str
    continent: str


@dataclass(frozen=True)
class ParsedLocation:
    city: CityEntry | None
    country: str
    admin1: str
    is_remote: bool
    remote_only: bool
    canonical_city_key: str
    raw_segments: tuple[str, ...]
    unknown_segments: tuple[str, ...]
    region_tokens: tuple[str, ...]


class _Gazetteer:
    def __init__(self, data: dict) -> None:
        self.countries: dict[str, CountryEntry] = {
            iso2: CountryEntry(iso2=iso2, iso3=vals[0], name=vals[1], continent=vals[2])
            for iso2, vals in data["countries"].items()
        }
        self.country_aliases: dict[str, str] = dict(data["country_aliases"])
        self.country_aliases.update(
            {k: v for k, v in _EXTRA_COUNTRY_ALIASES.items() if v in self.countries}
        )

        self.admin1_names: dict[tuple[str, str], str] = {}
        self.admin1_lookup: dict[str, list[tuple[str, str]]] = {}
        for key, names in data["admin1"].items():
            cc, _, a1 = key.partition(".")
            pair = (cc, a1)
            self.admin1_names[pair] = names[0]
            for nm in names:
                self.admin1_lookup.setdefault(nm, []).append(pair)

        self.state_abbr: dict[str, list[tuple[str, str]]] = {
            abbr: [(cc, a1) for cc, a1 in pairs]
            for abbr, pairs in data["state_abbr"].items()
        }

        self.cities_by_name: dict[str, list[tuple]] = {}
        self.city_count: int = len(data["cities"])
        cities_by_name = self.cities_by_name
        for row in data["cities"]:
            names, cc, a1, pop, fc, lat, lon = row
            entry = (names[0], cc, a1, pop, fc, lat, lon)
            for nm in names:
                bucket = cities_by_name.get(nm)
                if bucket is None:
                    cities_by_name[nm] = [entry]
                else:
                    bucket.append(entry)

        short = set(self.countries.keys()) | set(self.state_abbr.keys()) | {"uk", "me", "usa", "uae"}
        self.short_codes: frozenset[str] = frozenset(c for c in short if len(c) <= 3)
        self.country_tokens: frozenset[str] = frozenset(
            set(self.country_aliases.keys()) | _MACRO_REGIONS | {"me"}
        )


_GAZETTEER: _Gazetteer | None = None
_GAZETTEER_LOCK = threading.Lock()


def fold_text(value: str) -> str:
    """Fold Unicode diacritics and special Latin letters to clean lowercase ASCII."""
    text = (value or "").translate(_EXTRA_TRANSLIT)
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.lower().strip().split())


def normalize_location(location: str) -> str:
    """Lowercase ASCII normalisation of a free-text location."""
    return re.sub(r"[^a-z ]+", " ", fold_text(location)).strip()


def _get_gazetteer() -> _Gazetteer:
    global _GAZETTEER
    if _GAZETTEER is not None:
        return _GAZETTEER
    with _GAZETTEER_LOCK:
        if _GAZETTEER is not None:
            return _GAZETTEER
        with gzip.open(_DATA_PATH, "rb") as gz:
            data = json.loads(gz.read().decode("utf-8"))
        _GAZETTEER = _Gazetteer(data)
        return _GAZETTEER


def gazetteer_stats() -> dict[str, int]:
    """Return entry counts for the loaded GeoNames gazetteer."""
    g = _get_gazetteer()
    return {
        "countries": len(g.countries),
        "country_aliases": len(g.country_aliases),
        "admin1": len(g.admin1_names),
        "state_abbr": len(g.state_abbr),
        "cities": g.city_count,
        "city_keys": len(g.cities_by_name),
    }


def _display_city_key(canonical: str) -> str:
    return _CANONICAL_DISPLAY_OVERRIDES.get(canonical, canonical)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _is_known_token_or_phrase(seg: str, g: _Gazetteer) -> bool:
    return (
        seg in g.country_aliases
        or seg in g.admin1_lookup
        or seg in g.state_abbr
        or seg in g.cities_by_name
        or seg in _METRO_SLANG
        or seg in _METRO_PHRASES
        or seg in _MACRO_REGIONS
    )


def _extract_segments(raw: str, g: _Gazetteer) -> tuple[list[str], bool, tuple[str, ...]]:
    """Split location string into clean geographic segments + remote/region flags."""
    if not raw or not raw.strip():
        return [], False, ()

    is_remote = False
    region_tokens: list[str] = []
    segments: list[str] = []

    raw_parts = _SEGMENT_SPLIT_RE.split(raw)
    for raw_part in raw_parts:
        part_orig = raw_part.strip()
        if not part_orig:
            continue
        folded = fold_text(part_orig)
        if not folded:
            continue

        if folded in _WORK_MODE_EXACT:
            is_remote = True
            continue

        stripped_wm = _WORK_MODE_EDGE_RE.sub("", folded).strip()
        if stripped_wm != folded:
            is_remote = True
            folded = stripped_wm
            part_orig = _WORK_MODE_EDGE_RE.sub("", part_orig).strip()
            if not folded:
                continue

        if folded in _MACRO_REGIONS:
            if folded not in region_tokens:
                region_tokens.append(folded)
            continue

        if folded in _METRO_PHRASES:
            segments.append(_METRO_PHRASES[folded])
            continue

        cleaned = folded
        if not _is_known_token_or_phrase(cleaned, g):
            no_pref = _DECORATIVE_PREFIX_RE.sub("", cleaned).strip()
            if no_pref and (_is_known_token_or_phrase(no_pref, g) or no_pref != cleaned):
                cleaned = no_pref
            if not _is_known_token_or_phrase(cleaned, g):
                no_suff = _DECORATIVE_SUFFIX_RE.sub("", cleaned).strip()
                if no_suff:
                    cleaned = no_suff
        if cleaned in _METRO_PHRASES:
            segments.append(_METRO_PHRASES[cleaned])
            continue
        if cleaned in _MACRO_REGIONS:
            if cleaned not in region_tokens:
                region_tokens.append(cleaned)
            continue

        if not _is_known_token_or_phrase(cleaned, g) and " " in cleaned:
            orig_words = part_orig.split()
            clean_words = cleaned.split()
            if len(clean_words) >= 2:
                last_clean = clean_words[-1]
                last_orig = orig_words[-1] if orig_words else last_clean
                is_code = (
                    last_clean in g.state_abbr
                    or (last_clean in g.country_aliases and len(last_clean) <= 3)
                )
                if is_code and (
                    last_clean not in _PREPOSITION_LIKE_CODES or last_orig.isupper()
                ):
                    head = " ".join(clean_words[:-1])
                    segments.append(head)
                    segments.append(last_clean)
                    continue

        if cleaned:
            segments.append(cleaned)

    return segments, is_remote, tuple(region_tokens)


def _to_city_entry(raw: tuple) -> CityEntry:
    return CityEntry(*raw)


def _city_candidates_for_segment(seg: str, g: _Gazetteer, has_geo_context: bool) -> list[CityEntry]:
    if seg in _METRO_SLANG:
        mapped = _METRO_SLANG[seg]
        return [_to_city_entry(r) for r in g.cities_by_name.get(mapped, ())]
    if len(seg) <= 3:
        if seg in _FORBIDDEN_SHORT_CITY_WORDS or seg in g.country_aliases or seg in g.state_abbr:
            return []
        cands = g.cities_by_name.get(seg)
        if not cands:
            return []
        if has_geo_context:
            return [_to_city_entry(r) for r in cands]
        return [_to_city_entry(r) for r in cands if r[3] >= 20000]
    cands = g.cities_by_name.get(seg)
    return [_to_city_entry(r) for r in cands] if cands else []


def parse_location(raw: str) -> ParsedLocation:
    """Parse a location string into canonical city, country, admin1, and remote flags."""
    g = _get_gazetteer()
    segments, is_remote, region_tokens = _extract_segments(raw, g)

    if not segments:
        return ParsedLocation(
            city=None,
            country="",
            admin1="",
            is_remote=is_remote,
            remote_only=is_remote and not region_tokens,
            canonical_city_key="",
            raw_segments=(),
            unknown_segments=(),
            region_tokens=region_tokens,
        )

    if len(segments) == 1:
        s0 = segments[0]
        if s0 in g.country_aliases and g.country_aliases[s0] not in _CITY_STATE_COUNTRIES:
            cc = g.country_aliases[s0]
            return ParsedLocation(
                city=None,
                country=cc,
                admin1="",
                is_remote=is_remote,
                remote_only=False,
                canonical_city_key="",
                raw_segments=(s0,),
                unknown_segments=(),
                region_tokens=region_tokens,
            )
        if s0 in g.country_aliases and g.country_aliases[s0] in _CITY_STATE_COUNTRIES:
            cc = g.country_aliases[s0]
            cands = _city_candidates_for_segment(s0, g, has_geo_context=True)
            city = next((c for c in cands if c.country == cc), cands[0] if cands else None)
            return ParsedLocation(
                city=city,
                country=cc,
                admin1=city.admin1 if city else "",
                is_remote=is_remote,
                remote_only=False,
                canonical_city_key=_display_city_key(city.canonical) if city else "",
                raw_segments=(s0,),
                unknown_segments=(),
                region_tokens=region_tokens,
            )

        cands = _city_candidates_for_segment(s0, g, has_geo_context=False)
        if s0 in g.admin1_lookup and (
            not cands or s0 in ("victoria", "ontario", "quebec", "alberta", "tasmania")
        ):
            cc, a1 = g.admin1_lookup[s0][0]
            return ParsedLocation(
                city=None,
                country=cc,
                admin1=a1,
                is_remote=is_remote,
                remote_only=False,
                canonical_city_key="",
                raw_segments=(s0,),
                unknown_segments=(),
                region_tokens=region_tokens,
            )
        if cands:
            best = cands[0]
            return ParsedLocation(
                city=best,
                country=best.country,
                admin1=best.admin1,
                is_remote=is_remote,
                remote_only=False,
                canonical_city_key=_display_city_key(best.canonical),
                raw_segments=(s0,),
                unknown_segments=(),
                region_tokens=region_tokens,
            )
        if s0 in g.state_abbr:
            cc, a1 = g.state_abbr[s0][0]
            return ParsedLocation(
                city=None,
                country=cc,
                admin1=a1,
                is_remote=is_remote,
                remote_only=False,
                canonical_city_key="",
                raw_segments=(s0,),
                unknown_segments=(),
                region_tokens=region_tokens,
            )
        return ParsedLocation(
            city=None,
            country="",
            admin1="",
            is_remote=is_remote,
            remote_only=False,
            canonical_city_key="",
            raw_segments=(s0,),
            unknown_segments=(s0,),
            region_tokens=region_tokens,
        )

    seg_country_opts: list[str] = []
    seg_admin1_opts: list[list[tuple[str, str]]] = []
    for seg in segments:
        cc = g.country_aliases.get(seg, "")
        a1s: list[tuple[str, str]] = []
        if seg in g.state_abbr:
            a1s.extend(g.state_abbr[seg])
        if seg in g.admin1_lookup:
            for pair in g.admin1_lookup[seg]:
                if pair not in a1s:
                    a1s.append(pair)
        seg_country_opts.append(cc)
        seg_admin1_opts.append(a1s)

    explicit_country = ""
    for idx in range(len(segments) - 1, -1, -1):
        cc = seg_country_opts[idx]
        if cc and not seg_admin1_opts[idx] and (idx > 0 or segments[idx] not in g.cities_by_name):
            explicit_country = cc
            break

    explicit_admin1: tuple[str, str] | None = None
    for idx in range(len(segments) - 1, -1, -1):
        a1s = seg_admin1_opts[idx]
        if not a1s:
            continue
        if (
            idx == 0
            and segments[0] in g.cities_by_name
            and len(segments) >= 2
            and any(seg_country_opts[j] or seg_admin1_opts[j] for j in range(1, len(segments)))
        ):
            continue
        if explicit_country:
            matched = [p for p in a1s if p[0] == explicit_country]
            if matched:
                explicit_admin1 = matched[0]
                break
        else:
            explicit_admin1 = a1s[0]
            break

    best_city: CityEntry | None = None
    city_seg_idx = -1

    for idx, seg in enumerate(segments):
        if idx > 0 and (seg_country_opts[idx] or seg_admin1_opts[idx]):
            continue
        cands = _city_candidates_for_segment(seg, g, has_geo_context=True)
        if not cands:
            continue

        other_indices = [j for j in range(len(segments)) if j != idx]
        scored: list[tuple[int, int, CityEntry]] = []
        for c in cands:
            matches = 0
            conflicts = 0
            for j in other_indices:
                cc_opt = seg_country_opts[j]
                a1_opts = seg_admin1_opts[j]
                if not cc_opt and not a1_opts:
                    continue
                ok_country = bool(cc_opt and c.country == cc_opt)
                ok_admin1 = (c.country, c.admin1) in a1_opts
                if ok_country or ok_admin1:
                    matches += 2 if ok_admin1 else 1
                else:
                    conflicts += 1
            if (
                other_indices
                and any(seg_country_opts[j] or seg_admin1_opts[j] for j in other_indices)
                and (matches == 0 or conflicts > 0)
            ):
                continue
            scored.append((matches, c.pop, c))

        if scored:
            scored.sort(key=lambda item: (-item[0], -item[1]))
            best_city = scored[0][2]
            city_seg_idx = idx
            break

    if best_city is not None:
        return ParsedLocation(
            city=best_city,
            country=best_city.country,
            admin1=best_city.admin1,
            is_remote=is_remote,
            remote_only=False,
            canonical_city_key=_display_city_key(best_city.canonical),
            raw_segments=tuple(segments),
            unknown_segments=tuple(
                s for i, s in enumerate(segments)
                if i != city_seg_idx and not seg_country_opts[i] and not seg_admin1_opts[i]
            ),
            region_tokens=region_tokens,
        )

    resolved_country = explicit_country
    resolved_admin1 = ""
    if explicit_admin1 is not None and (
        not resolved_country or explicit_admin1[0] == resolved_country
    ):
        resolved_country = explicit_admin1[0]
        resolved_admin1 = explicit_admin1[1]

    if not resolved_country:
        for idx in range(len(segments) - 1, -1, -1):
            if seg_country_opts[idx]:
                resolved_country = seg_country_opts[idx]
                break

    if resolved_country and not resolved_admin1:
        for idx in range(len(segments) - 1, -1, -1):
            for cc, a1 in seg_admin1_opts[idx]:
                if cc == resolved_country:
                    resolved_admin1 = a1
                    break
            if resolved_admin1:
                break

    unknown = tuple(
        s for i, s in enumerate(segments)
        if not seg_country_opts[i] and not seg_admin1_opts[i]
    )
    return ParsedLocation(
        city=None,
        country=resolved_country,
        admin1=resolved_admin1,
        is_remote=is_remote,
        remote_only=False,
        canonical_city_key="",
        raw_segments=tuple(segments),
        unknown_segments=unknown,
        region_tokens=region_tokens,
    )


def resolve_country_code(location: str) -> str:
    """Return uppercased ISO-3166 alpha-2 country code for a location, or ''."""
    parsed = parse_location(location)
    return parsed.country.upper() if parsed.country else ""


def country_continent(country_code: str) -> str:
    """Return lowercased GeoNames continent code ('eu', 'as', 'na', 'sa', 'oc', 'af') or ''."""
    if not country_code:
        return ""
    g = _get_gazetteer()
    entry = g.countries.get(country_code.strip().lower())
    return entry.continent if entry else ""


def country_name(country_code: str) -> str:
    """Return lowercased canonical country name for an ISO-2 code, or ''."""
    if not country_code:
        return ""
    g = _get_gazetteer()
    entry = g.countries.get(country_code.strip().lower())
    return entry.name if entry else ""


def admin1_name(country_code: str, admin1_code: str) -> str:
    """Return lowercased canonical admin1 state/province name, or ''."""
    if not country_code or not admin1_code:
        return ""
    g = _get_gazetteer()
    return g.admin1_names.get((country_code.strip().lower(), admin1_code.strip().lower()), "")


def canonical_city(text: str) -> str:
    """Resolve the canonical city name from a location string, or ''."""
    return parse_location(text).canonical_city_key


def resolve_region(location: str) -> tuple[str, str]:
    """Return ``(country_code, region_slug)`` for a free-text location.

    Backed by ``geo_data.json.gz`` with zero hardcoded default city.
    Empty, remote-only, or unknown locations resolve to ``("", "global")``.
    """
    folded = fold_text(location)
    if not folded:
        return ("", "global")
    if folded in _REGION_EXACT_OVERRIDES:
        return _REGION_EXACT_OVERRIDES[folded]

    parsed = parse_location(location)
    if parsed.remote_only:
        return ("", "global")
    if parsed.region_tokens and not parsed.country:
        tok = parsed.region_tokens[0]
        if tok in _REGION_EXACT_OVERRIDES:
            return _REGION_EXACT_OVERRIDES[tok]
        return ("", "global")

    cc_low = parsed.country.lower()
    if not cc_low:
        return ("", "global")
    cc = cc_low.upper()
    if cc == "AU":
        return ("AU", "australia")
    if cc in ("US", "CA"):
        return (cc, "us")
    if cc == "GB":
        return ("GB", "uk")
    if cc == "IN":
        return ("IN", "in")
    if cc_low in _MIDDLE_EAST_COUNTRIES:
        return (cc, "me")

    cont = country_continent(cc_low)
    if cont == "eu":
        return (cc, "europe")
    if cont in ("as", "oc"):
        return (cc, "apac")
    return (cc, "global")


def is_remote_location(location: str) -> bool:
    """Return True when ``location`` is a remote-only work-mode indicator."""
    if not (location or "").strip():
        return False
    return parse_location(location).remote_only


def normalize_location_structured(query: str) -> tuple[str, bool]:
    """Normalize a location query using the offline GeoNames gazetteer.

    Returns ``(normalized_str, resolved_in_gazetteer)``.
    """
    q = (query or "").strip()
    if not q:
        return "", True

    parsed = parse_location(q)
    g = _get_gazetteer()

    if parsed.remote_only:
        return "remote", True

    if parsed.region_tokens and not parsed.city and not parsed.country:
        return parsed.region_tokens[0], True

    if parsed.city is not None:
        canon_key = parsed.canonical_city_key
        cands = _city_candidates_for_segment(canon_key, g, has_geo_context=True)
        if not cands:
            cands = [_to_city_entry(r) for r in g.cities_by_name.get(parsed.city.canonical, ())]
        top = cands[0] if cands else parsed.city

        if parsed.city.country != top.country:
            cname = country_name(parsed.city.country) or parsed.city.country
            return f"{canon_key}, {cname}", True
        if parsed.city.admin1 != top.admin1:
            aname = admin1_name(parsed.city.country, parsed.city.admin1) or parsed.city.admin1
            return f"{canon_key}, {aname}", True
        return canon_key, True

    if parsed.country and not parsed.unknown_segments:
        cname = country_name(parsed.country) or parsed.country
        if parsed.admin1:
            aname = admin1_name(parsed.country, parsed.admin1) or parsed.admin1
            return f"{aname}, {cname}", True
        return cname, True

    if parsed.country and parsed.unknown_segments:
        parts = [*parsed.unknown_segments]
        if parsed.admin1:
            parts.append(admin1_name(parsed.country, parsed.admin1) or parsed.admin1)
        parts.append(country_name(parsed.country) or parsed.country)
        return ", ".join(parts), True

    return fold_text(q), False


def _same_city(a: CityEntry, b: CityEntry) -> bool:
    if (a.country, a.admin1, a.canonical) == (b.country, b.admin1, b.canonical):
        return True
    return (
        _display_city_key(a.canonical) == _display_city_key(b.canonical)
        and a.country == b.country
        and a.admin1 == b.admin1
    )


def _is_suburb_of_metro(suburb: CityEntry, metro: CityEntry) -> bool:
    if suburb.country != metro.country or suburb.admin1 != metro.admin1:
        return False
    if metro.pop < 100_000 or metro.pop <= suburb.pop:
        return False
    dist = _haversine_km(suburb.lat, suburb.lon, metro.lat, metro.lon)
    if suburb.feature_code == "PPLX" and dist <= 40.0:
        return True
    return suburb.pop < 20_000 and dist <= 25.0


def _country_in_macro_region(country: str, region: str, g: _Gazetteer) -> bool:
    if not country:
        return False
    entry = g.countries.get(country)
    if not entry:
        return False
    cont = entry.continent
    if region in ("europe", "eu"):
        return cont == "eu"
    if region == "north america":
        return cont == "na"
    if region == "south america":
        return cont == "sa"
    if region == "latam":
        return cont == "sa" or country in _LATAM_EXTRA_COUNTRIES
    if region == "apac":
        return cont in ("as", "oc") and country not in _MIDDLE_EAST_COUNTRIES
    if region == "emea":
        return cont in ("eu", "af") or country in _MIDDLE_EAST_COUNTRIES
    if region == "middle east":
        return country in _MIDDLE_EAST_COUNTRIES
    return False


def _single_location_matches(
    job_loc: str, intent_parsed: ParsedLocation, allow_remote: bool, g: _Gazetteer
) -> bool:
    job = parse_location(job_loc)

    if intent_parsed.remote_only:
        return job.is_remote or not (job_loc or "").strip()

    if intent_parsed.city is not None:
        if job.city is not None:
            if _same_city(intent_parsed.city, job.city):
                return True
            return _is_suburb_of_metro(job.city, intent_parsed.city)

        if job.is_remote:
            if not allow_remote:
                return False
            if job.country:
                if job.country != intent_parsed.country:
                    return False
                return not (job.admin1 and intent_parsed.admin1 and job.admin1 != intent_parsed.admin1)
            if job.region_tokens:
                return any(
                    _country_in_macro_region(intent_parsed.country, reg, g)
                    for reg in job.region_tokens
                )
            return not job.admin1 and not job.unknown_segments

        if job.country and intent_parsed.country and job.country != intent_parsed.country:
            return False
        if job.admin1 and intent_parsed.admin1:
            return job.country == intent_parsed.country and job.admin1 == intent_parsed.admin1
        return bool(
            job.country == intent_parsed.country and not job.admin1 and not job.unknown_segments
        )

    if intent_parsed.admin1 and intent_parsed.country:
        if job.country == intent_parsed.country and job.admin1 == intent_parsed.admin1:
            return True
        if allow_remote and job.is_remote:
            if job.region_tokens:
                return any(
                    _country_in_macro_region(intent_parsed.country, reg, g)
                    for reg in job.region_tokens
                )
            if not job.country and not job.admin1 and not job.city and not job.unknown_segments:
                return True
            if (
                job.country == intent_parsed.country
                and (not job.admin1 or job.admin1 == intent_parsed.admin1)
                and not job.city
            ):
                return True
        return False

    if intent_parsed.country:
        if job.country == intent_parsed.country:
            return not (job.is_remote and not allow_remote and not job.city and not job.admin1)
        if (
            allow_remote
            and job.is_remote
            and not job.country
            and not job.city
            and not job.admin1
            and not job.unknown_segments
        ):
            if job.region_tokens:
                return any(
                    _country_in_macro_region(intent_parsed.country, reg, g)
                    for reg in job.region_tokens
                )
            return True
        return False

    if intent_parsed.region_tokens:
        for reg in intent_parsed.region_tokens:
            if reg in job.region_tokens or _country_in_macro_region(job.country, reg, g):
                return True
        return bool(
            allow_remote
            and job.is_remote
            and not job.country
            and not job.city
            and not job.admin1
            and not job.region_tokens
        )

    if (
        allow_remote
        and job.is_remote
        and not job.country
        and not job.city
        and not job.admin1
        and not job.region_tokens
    ):
        return True
    job_folded = fold_text(job_loc)
    for seg in intent_parsed.raw_segments:
        if len(seg) < 3:
            continue
        if len(seg) <= 3:
            if re.search(rf"(?<![a-z]){re.escape(seg)}(?![a-z])", job_folded):
                return True
        elif seg in job_folded:
            return True
    return False


def location_matches(job_loc: str, intent_loc: str, allow_remote: bool = False) -> bool:
    """Return True when ``job_loc`` satisfies ``intent_loc`` using the GeoNames gazetteer."""
    intent_str = (intent_loc or "").strip()
    if not intent_str:
        return True

    g = _get_gazetteer()
    intent_parsed = parse_location(intent_str)

    job_str = (job_loc or "").strip()
    if ";" in job_str or "|" in job_str:
        parts = [p.strip() for p in re.split(r"[;|]+", job_str) if p.strip()]
        if len(parts) >= 2:
            geo_parts = [parse_location(p) for p in parts]
            if (
                sum(
                    1
                    for gp in geo_parts
                    if not gp.remote_only and (gp.city or gp.country or gp.admin1)
                )
                >= 2
            ):
                return any(
                    _single_location_matches(p, intent_parsed, allow_remote, g)
                    for p in parts
                )

    return _single_location_matches(job_str, intent_parsed, allow_remote, g)


def all_country_codes() -> frozenset[str]:
    return frozenset(_get_gazetteer().countries.keys())


def all_country_tokens() -> frozenset[str]:
    return _get_gazetteer().country_tokens


def all_short_codes() -> frozenset[str]:
    return _get_gazetteer().short_codes

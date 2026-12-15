"""Learning-path providers: plugin interface, registry, lift computation.

A learning provider is a catalogue that can return real courses for a
skill. The interface is deliberately small so a new provider (Coursera,
Udemy, LinkedIn Learning, …) can be added by implementing one class and
registering it — no other code changes. Providers are location-agnostic:
no course, search or lift ever depends on where the user lives.

Only ONE provider ships that needs no key: ``free-catalogue`` — a local
catalogue of well-known free courses (freeCodeCamp, Harvard CS50, MIT
OpenCourseWare, Khan Academy, The Odin Project, MOOC.fi, fast.ai, AWS
Skill Builder free tier, GitHub Skills). Every entry is a real, free
course at a real URL; cost is always "Free" and duration is
"Self-paced" — no duration or price is invented, so courses that have
no verified duration simply do not claim one. A skill with no
catalogue entry returns an empty list, never a fabricated course.
Paid providers are per-user: each user connects their own account in
Settings / Skills (their own API credentials, stored in their vault
entry) — ``udemy`` ships as a real adapter for this, using the user's
own Udemy client id/secret. Coursera and others need their own
adapter + the user's own key before they can be registered.

Match-score lift (stated in plain words, computed from the real gap):
a job lists N required skills and the master resume matches M of them,
so the match score is M/N as a percentage. Learning one missing skill
would match M+1 of N. The lift is the difference between those two
percentages, rounded to whole points. The endpoint returns both the
number and this explanation, so the number is never unexplained.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ....services.matching import canonical_skill

# ---------------------------------------------------------------------------
# Course + provider interface
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Course:
    """One real course returned by a provider. ``cost_label`` is the
    human price ("Free" when ``cost_amount`` is 0); ``duration_label``
    is "Self-paced" when no verified duration exists — never invented."""
    title: str
    provider: str
    provider_id: str
    skill: str
    url: str
    cost_amount: float | None = None
    cost_currency: str | None = None
    cost_label: str = "Free"
    duration_hours: float | None = None
    duration_label: str = "Self-paced"

    def to_dict(self) -> dict:
        return {"title": self.title, "provider": self.provider, "providerId": self.provider_id,
                "skill": self.skill, "url": self.url, "costAmount": self.cost_amount,
                "costCurrency": self.cost_currency, "costLabel": self.cost_label,
                "durationHours": self.duration_hours, "durationLabel": self.duration_label}


class LearningProvider(Protocol):
    """Plugin interface for a learning provider.

    ``id`` is the stable registry key (e.g. ``"free-catalogue"``).
    ``requires_key`` is True when the user must supply their own API
    credentials before the provider can return anything;
    ``auth_description`` tells the user exactly what is needed, in
    plain words. ``search_courses`` returns real courses for the skill,
    or an empty list when the provider has nothing for it — never
    invented data. ``credentials`` carries that user's own stored
    credentials for the provider (e.g. a client id/secret pair), or
    None when the provider needs none.
    """
    id: str
    name: str
    requires_key: bool
    auth_description: str

    def search_courses(self, skill: str, *, limit: int = 5,
                       credentials: dict | None = None) -> list[Course]: ...


class LearningProviderError(RuntimeError):
    """A learning provider failed (bad credentials, network, or bad
    response) — the caller reports it honestly, never an empty list
    dressed up as 'no courses'."""


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_REGISTRY: dict[str, LearningProvider] = {}


def register_learning_provider(provider: LearningProvider) -> None:
    _REGISTRY[provider.id] = provider


def list_learning_providers() -> list[LearningProvider]:
    return list(_REGISTRY.values())


def get_learning_provider(provider_id: str) -> LearningProvider | None:
    return _REGISTRY.get(provider_id)


def search_courses(skill: str, *, provider_ids: list[str] | None = None, limit: int = 5,
                   credentials: dict[str, dict] | None = None) -> list[Course]:
    """Search every registered provider in ``provider_ids`` (all of them
    when None). Returns real courses only; empty when no provider has
    anything for the skill. ``credentials`` maps provider id -> that
    user's own stored credentials for the provider."""
    found: list[Course] = []
    for provider in _REGISTRY.values():
        if provider_ids is not None and provider.id not in provider_ids:
            continue
        creds = (credentials or {}).get(provider.id)
        found.extend(provider.search_courses(skill, limit=limit, credentials=creds))
    return found[:limit]


def search_courses_for_user(db, user_id: str, skill: str, *,
                            provider_ids: list[str] | None = None, limit: int = 5) -> list[Course]:
    """Search providers with this user's own stored credentials: each
    provider that needs credentials gets only this user's vault entry
    for it (``learning_secret_name``), never another user's, never a
    shared key. Providers that need credentials this user has not
    stored are skipped (they cannot return anything for this user)."""
    import json

    from ....core.vault import get_secret, learning_secret_name

    credentials: dict[str, dict] = {}
    for provider in _REGISTRY.values():
        if provider_ids is not None and provider.id not in provider_ids:
            continue
        if not provider.requires_key:
            continue
        raw = get_secret(learning_secret_name(str(user_id), provider.id))
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
            credentials[provider.id] = parsed if isinstance(parsed, dict) else {"apiKey": raw}
        except ValueError:
            credentials[provider.id] = {"apiKey": raw}
    enabled = list(provider_ids) if provider_ids is not None else None
    if enabled is not None:
        kept = []
        for pid in enabled:
            found = get_learning_provider(pid)
            if found is None:
                continue
            if pid in credentials or not found.requires_key:
                kept.append(pid)
        enabled = kept
    return search_courses(skill, provider_ids=enabled, limit=limit, credentials=credentials)


# ---------------------------------------------------------------------------
# The one shipped provider: local catalogue of well-known FREE courses.
# ---------------------------------------------------------------------------

# Canonical skill -> (course title, provider name, url). All free, all
# self-paced, all at their real public landing pages.
_FREE_CATALOGUE: dict[str, list[tuple[str, str, str]]] = {
    "python": [
        ("Scientific Computing with Python", "freeCodeCamp",
         "https://www.freecodecamp.org/learn/scientific-computing-with-python/"),
        ("CS50's Introduction to Programming with Python", "Harvard CS50",
         "https://cs50.harvard.edu/python/"),
    ],
    "javascript": [
        ("JavaScript Algorithms and Data Structures", "freeCodeCamp",
         "https://www.freecodecamp.org/learn/javascript-algorithms-and-data-structures/"),
        ("Full Stack JavaScript", "The Odin Project",
         "https://www.theodinproject.com/paths/full-stack-javascript"),
    ],
    "typescript": [
        ("Build JavaScript applications using TypeScript", "Microsoft Learn",
         "https://learn.microsoft.com/en-us/training/paths/build-javascript-applications-using-typescript/"),
    ],
    "react": [
        ("Front End Development Libraries", "freeCodeCamp",
         "https://www.freecodecamp.org/learn/front-end-development-libraries/"),
        ("Learn React", "Scrimba",
         "https://scrimba.com/learn/learnreact"),
    ],
    "nodejs": [
        ("Back End Development and APIs", "freeCodeCamp",
         "https://www.freecodecamp.org/learn/back-end-development-and-apis/"),
    ],
    "html": [
        ("Responsive Web Design", "freeCodeCamp",
         "https://www.freecodecamp.org/learn/2022/responsive-web-design/"),
    ],
    "css": [
        ("Responsive Web Design", "freeCodeCamp",
         "https://www.freecodecamp.org/learn/2022/responsive-web-design/"),
    ],
    "sql": [
        ("Intro to SQL", "Khan Academy",
         "https://www.khanacademy.org/computing/computer-programming/sql"),
        ("Relational Database", "freeCodeCamp",
         "https://www.freecodecamp.org/learn/relational-database/"),
    ],
    "git": [
        ("GitHub Skills", "GitHub",
         "https://skills.github.com/"),
    ],
    "java": [
        ("Java Programming", "MOOC.fi / University of Helsinki",
         "https://java-programming.mooc.fi/"),
    ],
    "computer science": [
        ("CS50's Introduction to Computer Science", "Harvard CS50",
         "https://cs50.harvard.edu/x/"),
        ("MIT OpenCourseWare", "MIT OpenCourseWare",
         "https://ocw.mit.edu/"),
    ],
    "machine learning": [
        ("Practical Deep Learning", "fast.ai",
         "https://www.fast.ai/"),
    ],
    "amazon web services": [
        ("AWS Skill Builder (free tier)", "AWS Skill Builder",
         "https://skillbuilder.aws/"),
    ],
    "aws": [
        ("AWS Skill Builder (free tier)", "AWS Skill Builder",
         "https://skillbuilder.aws/"),
    ],
}


class FreeCatalogueProvider:
    """Local catalogue of well-known free courses. No key, no account,
    no network call: the catalogue is code, so results are the same
    every time and nothing is invented for skills it does not cover."""
    id = "free-catalogue"
    name = "Free course catalogue"
    requires_key = False
    auth_description = "No key needed — a built-in catalogue of well-known free courses."

    def search_courses(self, skill: str, *, limit: int = 5,
                       credentials: dict | None = None) -> list[Course]:
        key = canonical_skill(skill)
        entries = _FREE_CATALOGUE.get(key, [])
        if not entries:
            # Substring fallback: "react.js" / "node js" style variants.
            for catalogue_key, value in _FREE_CATALOGUE.items():
                if catalogue_key in key or key in catalogue_key:
                    entries = value
                    break
        return [Course(title=title, provider=provider, provider_id=self.id,
                       skill=key, url=url, cost_amount=0.0, cost_label="Free",
                       duration_label="Self-paced")
                for title, provider, url in entries[:limit]]


register_learning_provider(FreeCatalogueProvider())


# ---------------------------------------------------------------------------
# Udemy: the one real paid provider, connected per-user with the user's
# own Udemy API credentials (client id + client secret, from their Udemy
# affiliate/API account). No shared key exists anywhere: without the
# user's own credentials this provider returns nothing for them.
# ---------------------------------------------------------------------------

UDEMY_API_BASE = "https://www.udemy.com/api-2.0"


class UdemyProvider:
    """Udemy course search over the public Udemy API, authenticated
    with the user's own client id/secret (HTTP Basic). Prices come
    from Udemy's own response (parsed from its price string); the
    course URL is Udemy's own. Duration is not claimed — Udemy's
    search response carries no verified duration here, so every Udemy
    course is "Self-paced" rather than an invented number."""
    id = "udemy"
    name = "Udemy"
    requires_key = True
    auth_description = ("Your own Udemy API client id and client secret "
                        "(from your Udemy account's API settings). Stored in "
                        "your vault entry only — never shared.")

    def search_courses(self, skill: str, *, limit: int = 5,
                       credentials: dict | None = None) -> list[Course]:
        import re

        import httpx

        creds = credentials or {}
        client_id = creds.get("clientId") or creds.get("client_id")
        client_secret = creds.get("clientSecret") or creds.get("client_secret")
        if not client_id or not client_secret:
            return []
        try:
            resp = httpx.get(
                f"{UDEMY_API_BASE}/courses/",
                params={"search": skill, "page_size": limit,
                        "fields[course]": "title,url,price"},
                auth=httpx.BasicAuth(str(client_id), str(client_secret)),
                timeout=15.0)
        except httpx.HTTPError as exc:
            raise LearningProviderError(f"Udemy request failed: {exc}") from exc
        if resp.status_code in (401, 403):
            raise LearningProviderError(
                "Udemy rejected the stored credentials — check the client id "
                "and client secret in your learning provider settings.")
        if resp.status_code != 200:
            raise LearningProviderError(f"Udemy returned HTTP {resp.status_code}.")
        results = resp.json().get("results") or []
        courses: list[Course] = []
        for item in results[:limit]:
            if not isinstance(item, dict) or not item.get("title"):
                continue
            url = item.get("url") or ""
            if url and not url.startswith("http"):
                url = "https://www.udemy.com" + url
            price = str(item.get("price") or "")
            amount: float | None = None
            currency = "USD"
            match = re.search(r"([\d,]+(?:\.\d+)?)", price)
            if match:
                try:
                    amount = float(match.group(1).replace(",", ""))
                except ValueError:
                    amount = None
            courses.append(Course(
                title=str(item["title"]), provider="Udemy", provider_id=self.id,
                skill=canonical_skill(skill), url=url,
                cost_amount=amount, cost_currency=currency,
                cost_label=price or "Paid", duration_label="Self-paced"))
        return courses


register_learning_provider(UdemyProvider())


# ---------------------------------------------------------------------------
# Match-score lift, computed honestly from the real skills gap.
# ---------------------------------------------------------------------------

@dataclass
class Lift:
    """Expected match-score lift from learning one missing skill."""
    points: int | None  # None when it cannot be computed (no job context)
    explanation: str


def lift_for_skill(required: list[str] | None, matched: list[str], skill: str) -> Lift:
    """Formula, in plain words: a job lists N required skills and the
    resume matches M of them, so the score is M/N as a percentage.
    Learning one missing skill matches M+1 of N. The lift is the
    difference between the two percentages, rounded to whole points."""
    skill_key = canonical_skill(skill)
    matched_keys = {canonical_skill(s) for s in matched}
    if skill_key in matched_keys:
        return Lift(points=0, explanation=(
            f"'{skill}' is already matched by your resume, so learning it would not "
            "raise your match score for this job."))
    if not required:
        return Lift(points=None, explanation=(
            "Pick a job first — the lift depends on how many skills that job requires, "
            "and no job is selected."))
    n = len(required)
    m = len([s for s in required if canonical_skill(s) in matched_keys])
    current = round(m / n * 100)
    after = round((m + 1) / n * 100)
    return Lift(points=after - current, explanation=(
        f"This job lists {n} required skills and your resume matches {m} of them "
        f"({current}%). Learning '{skill}' would take you to {m + 1} of {n} ({after}%) — "
        f"a lift of about {after - current} points."))

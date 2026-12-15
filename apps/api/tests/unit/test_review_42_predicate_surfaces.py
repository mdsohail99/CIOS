"""The structural guard for ``wants_recruiter_review``.

Rounds 4-11 each found the same defect on a *different surface* of the same
predicate: a gerund at position 0 is a grammatical subject, not an imperative,
but each fix closed only the surface the reviewer named. Hand-listed cases
cannot catch that, because the next surface is by definition not in the list.

So this module does two things:

1. Generates the cross-product of verb form x surface for **every** surface the
   predicate branches on, asserting the invariant in both directions.
2. ``test_every_predicate_alternative_has_a_covered_surface`` counts the
   ``re.search`` alternatives in the predicate and fails if the count and the
   surface registry disagree — so adding a branch without adding a surface is
   a test failure, not a round-12 finding.

The invariant, stated once:

* a bare gerund at position 0 is a SUBJECT, never an imperative -> chat;
* a framed request -> routes;
* a bare noun phrase routes only when the message ENDS at the resume.
"""
from __future__ import annotations

import inspect
import itertools

import pytest

from src.plugins.agent.service_loader import load_agent_worker

VERBS = ["review", "score", "rate", "assess", "evaluate"]
# Spelled out, NOT `v + "ing"`. Deriving the gerund by suffixing is exactly the
# bug round 12 found: it builds "scoreing"/"rateing"/"evaluateing", so the
# guard reproduced the predicate's own broken morphology and could never see
# that `would you mind scoring my cv as a recruiter` was a silent no-op.
GERUNDS = ["reviewing", "scoring", "rating", "assessing", "evaluating"]
RESUME = ["my resume", "my cv"]
POLITE = ["please ", "can you ", "could you ", "would you ", "will you "]

# --- Comparison surfaces: "<gerund> <resume> <tail>" is a subject -----------
# and "<verb> <resume> <tail>" / "<polite><verb> <resume> <tail>" are requests.
TAILS = [
    "like a recruiter would shows I am objective",
    "like a recruiter would be a good idea",
    "as a recruiter is what I do every Sunday",
    "as a recruiter would be honest",
    "the way a recruiter would shows I am objective",
    "the way a recruiter would be unfair to me",
    "the way my recruiter would be a good idea",
    "the way a recruiter does is odd",
]

# --- Noun-phrase surface: "<frame> a recruiter review of <resume>" ----------
# `doing` is reachable only behind `mind`, and bare `mind doing` only when the
# message ends at the resume.
NOUN_FRAMES = ["a recruiter review of", "an recruiter review of"]
NOUN_REQUESTS = (
    [f"{p}mind doing {f} {{r}}" for p, f in itertools.product(
        ["", "please ", "can you ", "would you "], NOUN_FRAMES)]
    + [f"do you mind doing {f} {{r}}" for f in NOUN_FRAMES]
    + [f"{p}do {f} {{r}}" for p, f in itertools.product(["", "please "], NOUN_FRAMES)]
    + [f"{p}give me {f} {{r}}" for p, f in itertools.product(["", "please "], NOUN_FRAMES)]
)
NOUN_STATEMENTS = (
    [f"doing {f} {{r}} {c}" for f, c in itertools.product(
        NOUN_FRAMES, ["was fun", "took an hour", "is expensive", "helped a lot"])]
    + [f"mind doing {f} {{r}} {c}" for f, c in itertools.product(
        NOUN_FRAMES, ["was odd", "took an hour", "is expensive", "helped a lot"])]
    + [f"{p}doing {f} {{r}}" for p, f in itertools.product(
        ["please ", "can you ", "would you "], NOUN_FRAMES)]
)

# How many `or re.search` alternatives the predicate's final `return bool(...)`
# has. Bump this AND add the matching surface when you add a branch — the drift
# test below enforces it.
PREDICATE_ALTERNATIVES = 8


@pytest.mark.parametrize(
    "message",
    [f"{g} {r} {t}" for g, r, t in itertools.product(GERUNDS, RESUME, TAILS)],
)
def test_a_bare_gerund_is_always_a_subject(message):
    """A gerund at position 0 is a subject on EVERY comparison surface."""
    _, tools = load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "chat"


@pytest.mark.parametrize(
    "message",
    [f"{v} {r} {t}" for v, r, t in itertools.product(VERBS, RESUME, TAILS)]
    + [f"{p}{v} {r} {t}" for p, v, r, t in itertools.product(POLITE, VERBS, RESUME, TAILS)],
)
def test_a_framed_request_always_routes(message):
    """The mirror invariant: a fix that closes a statement by rejecting real
    requests is not a fix."""
    _, tools = load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "recruiter_review"


@pytest.mark.parametrize(
    "message",
    [f"{p}{g} {r} {t}" for p, g, r, t in itertools.product(
        ["do you mind ", "would you mind "], GERUNDS, RESUME, TAILS)],
)
def test_a_polite_gerund_request_always_routes(message):
    """round 12: `_VERB + "ing"` built "scoreing"/"rateing"/"evaluateing", so
    three of the five verbs were silent no-ops on natural polite requests.
    Every verb must route in its gerund form, not just review/assess."""
    _, tools = load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "recruiter_review"


@pytest.mark.parametrize("gap", ["  ", "   ", "\t"])
def test_a_doubled_space_inside_the_frame_still_routes(gap):
    """round 13: the frames use literal `\\s+` between words, so a doubled
    space was a silent no-op on an otherwise natural request."""
    _, tools = load_agent_worker()
    message = f"would{gap}you mind scoring my cv as a recruiter"
    assert tools.parse_intent(message)["intent"] == "recruiter_review"
    assert tools.wants_recruiter_review(message) is True


@pytest.mark.parametrize(
    "message",
    [s.format(r=r) for s, r in itertools.product(NOUN_STATEMENTS, RESUME)],
)
def test_a_gerund_noun_phrase_subject_stays_chat(message):
    """rounds 10-11: bare `doing` and bare `mind doing` are gerund phrases —
    subjects, not imperatives — so they must not authorise a write."""
    _, tools = load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "chat"


@pytest.mark.parametrize(
    "message",
    [s.format(r=r) for s, r in itertools.product(NOUN_REQUESTS, RESUME)],
)
def test_a_framed_noun_phrase_request_routes(message):
    """round 10: `do you mind doing …` was a false negative while its
    bare-gerund lookalike wrote. round 11: bare `mind doing …` routes only
    because it ends at the resume."""
    _, tools = load_agent_worker()
    assert tools.parse_intent(message)["intent"] == "recruiter_review"


@pytest.mark.parametrize("resume", RESUME)
def test_a_bare_noun_phrase_routes_only_when_it_ends_at_the_resume(resume):
    _, tools = load_agent_worker()
    assert tools.parse_intent(f"recruiter review of {resume}")["intent"] == "recruiter_review"
    for clause in [" was harsh", " said maybe", " is attached", " took two days"]:
        assert tools.parse_intent(
            f"recruiter review of {resume}{clause}")["intent"] == "chat"


def test_every_predicate_alternative_has_a_covered_surface():
    """The guard against the guard's own blind spot.

    Rounds 8-11 all failed because a branch existed that no test exercised.
    Counting the predicate's alternatives makes "I added a branch" fail here
    unless the surface registry above was extended too.
    """
    _, tools = load_agent_worker()
    source = inspect.getsource(tools.wants_recruiter_review)
    # Only the alternatives of the final `return bool(...)`; the three
    # `if not re.search(...)` lines above are the word-presence guards.
    found = source.count("or re.search(")
    assert found == PREDICATE_ALTERNATIVES, (
        f"the predicate has {found} alternatives but this module declares "
        f"{PREDICATE_ALTERNATIVES}. Add the new surface to TAILS/NOUN_* above "
        f"and bump PREDICATE_ALTERNATIVES — do not just bump the number."
    )

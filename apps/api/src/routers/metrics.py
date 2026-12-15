"""Observability router: Prometheus metrics + alert evaluation.

- ``GET /api/v1/metrics`` — Prometheus text format (``text/plain;
  version=0.0.4``), authenticated like every other API route. Every
  value comes from live queries (``collect_db_metrics``) or from the
  request-metrics middleware counters; nothing is seeded, sampled or
  estimated. Until ``setup_observability(app)`` is wired in ``main.py``
  (see ``core/observability.py``), the ``cios_http_*`` series are
  absent — the middleware has observed no requests yet.
- ``GET /api/v1/alerts`` — evaluates the spec §21 alert rules against
  real state and returns firing/clear per rule. Read-only: it writes
  nothing. The response discloses the calling user's effective sink —
  ``"none"`` (in-app only, the default) unless that user configured
  an external sink in Settings.
- ``POST /api/v1/alerts/evaluate`` (owner/admin) — evaluates and
  emits firing alerts to the structured JSON log and the append-only
  audit log (``alert.firing``), so they are visible in the Activity /
  Audit page, and delivers them to the calling user's configured sink
  when they have one. In-app is always the default output.
  Install-wide: the evaluation covers the whole install (shared job
  sources, the shared audit chain) as well as the caller's own Gmail
  sync and agent runs. Permission-enforced at request time
  (``settings`` / ``events.publish`` + owner/admin role).
- ``POST /api/v1/alerts/evaluate/mine`` (any signed-in user) — the
  per-user emit path: evaluates the same §21 rules scoped to the
  calling user (their own Gmail sync, their own agent runs; the
  shared source/chain signals are reported to them, never to anyone
  else) and emits firing alerts to the structured log, the audit log
  (``alert.firing``, ``user_id`` = the caller) and the caller's own
  sink only. A regular user can never emit another user's alerts,
  and this endpoint never evaluates install-wide on anyone's behalf.

WIRING (coordinator): add ``metrics.router`` to the ``for _router
in (...)`` tuple in ``main.py`` and ``metrics`` to the routers import,
alongside the ``setup_observability(app)`` call documented in
``core/observability.py``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from ..core.audit import verify_chain
from ..core.database import get_db
from ..core.observability import (
    collect_db_metrics,
    emit_alerts,
    evaluate_alerts,
    get_http_metrics,
    render_prometheus_text,
)
from ..core.plugins import require_permission
from ..core.security import get_current_user

router = APIRouter(tags=["Observability"])


@router.get("/api/v1/metrics", response_class=PlainTextResponse)
def get_metrics(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Prometheus exposition text. Authenticated; per-user scoping
    applies to user-owned tables (applications, agent runs, emails)."""
    db_metrics = collect_db_metrics(db, user_id=user.id)
    valid, _detail = verify_chain(db)
    text = render_prometheus_text(db_metrics, get_http_metrics(), audit_chain_valid=valid)
    return PlainTextResponse(text, media_type="text/plain; version=0.0.4")


@router.get("/api/v1/alerts")
def get_alerts(db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Evaluate the §21 alert rules against real state. Read-only.
    ``sink`` is the calling user's effective sink: ``"none"`` (in-app
    only) unless they configured an external sink in Settings."""
    return evaluate_alerts(db, user_id=user.id)


@router.post("/api/v1/alerts/evaluate")
def evaluate_and_emit_alerts(db: Session = Depends(get_db),
                             user=Depends(require_permission("settings", "events.publish",
                                                             "owner", "admin"))):
    """Evaluate the §21 rules and emit firing alerts to the structured
    log + audit log, and to the calling user's configured sink when
    they have one. In-app is always the default output. Install-wide:
    owner/admin only — a regular user emits their own alerts via
    POST /api/v1/alerts/evaluate/mine instead."""
    evaluation = evaluate_alerts(db, user_id=user.id)
    emitted = emit_alerts(db, evaluation, actor=f"user:{user.id}", user_id=user.id)
    firing = [a for a in evaluation["alerts"] if a["status"] == "firing"]
    return {"evaluated": len(evaluation["alerts"]), "firing": firing,
            "emitted": emitted, "sink": evaluation["sink"], "sinkNote": evaluation["sinkNote"],
            "unevaluable": evaluation["unevaluable"],
            "evaluatedAt": evaluation["evaluatedAt"], "scope": "install"}


@router.post("/api/v1/alerts/evaluate/mine")
def evaluate_and_emit_my_alerts(db: Session = Depends(get_db),
                                user=Depends(get_current_user),
                                _perm=Depends(require_permission("settings", "events.publish"))):
    """Evaluate the §21 rules for the calling user only and emit their
    firing alerts to the structured log + audit log (``alert.firing``
    with ``user_id`` = the caller) and to the caller's own sink.
    Any signed-in user may call this for their own alerts; it never
    touches another user's data or sink, and install-wide evaluation
    stays on POST /api/v1/alerts/evaluate (owner/admin only)."""
    evaluation = evaluate_alerts(db, user_id=user.id)
    emitted = emit_alerts(db, evaluation, actor=f"user:{user.id}", user_id=user.id)
    firing = [a for a in evaluation["alerts"] if a["status"] == "firing"]
    return {"evaluated": len(evaluation["alerts"]), "firing": firing,
            "emitted": emitted, "sink": evaluation["sink"], "sinkNote": evaluation["sinkNote"],
            "unevaluable": evaluation["unevaluable"],
            "evaluatedAt": evaluation["evaluatedAt"], "scope": "mine"}

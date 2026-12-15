"""Alert rules and sink delivery (spec §21).

Evaluates real state (StateStore search source status, Gmail staleness,
stuck agent runs, audit-chain validity) and emits firing alerts to the
structured log, the append-only audit log, and optionally the user's own sink.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..config import settings
from ..paths import repo_root
from ..state_store import get_state_store
from .metrics import log

# ---------------------------------------------------------------------------
# Alerting sink — in-app is the default; each user may configure their
# own external sink in Settings. Keep the default honest: every alert
# payload and the /api/v1/alerts response carry the effective sink.
# ---------------------------------------------------------------------------
ALERT_SINK = "none"
ALERT_SINKS = ("none", "email", "webhook", "slack")
ALERT_SINK_NOTE = (
    "No external alerting sink is configured (no email, Slack or webhook). "
    "Firing alerts are written to the structured JSON log and, when emitted, "
    "to the append-only audit log (visible in the Activity / Audit page). "
    "Configure a sink in Settings before relying on alerts outside the app."
)


def get_alert_sink(db, user_id: str | None) -> dict:
    """This user's alerting sink (Settings → Notifications), or the
    in-app default when they configured nothing. Stored per-user as a
    ConfigEntry (plugin "alerts", key "sink"): {"sink": "none"|"email"|
    "webhook"|"slack", "webhookUrl": ..., "email": ...}. An invalid or
    incomplete stored value falls back to "none" — never to another
    user's sink, never to a half-configured destination."""
    default = {"sink": "none", "webhookUrl": None, "email": None}
    if user_id is None or db is None:
        return dict(default)
    try:
        from ...models.models import ConfigEntry

        row = db.query(ConfigEntry).filter(
            ConfigEntry.user_id == str(user_id), ConfigEntry.plugin_id == "alerts",
            ConfigEntry.key == "sink").first()
    except Exception:  # noqa: BLE001 — a sink read must never break evaluation
        return dict(default)
    value = dict(row.value or {}) if row else {}
    sink = value.get("sink") or "none"
    if sink not in ALERT_SINKS:
        return dict(default)
    if sink in ("webhook", "slack"):
        url = (value.get("webhookUrl") or "").strip()
        if not url.startswith(("http://", "https://")):
            return dict(default)
        return {"sink": sink, "webhookUrl": url, "email": None}
    if sink == "email":
        email = (value.get("email") or "").strip()
        if "@" not in email:
            return dict(default)
        return {"sink": "email", "webhookUrl": None, "email": email}
    return dict(default)


def alert_sink_note(sink: dict | None) -> str:
    """Plain-words note for the effective sink, for API responses."""
    sink = sink or {"sink": "none"}
    if sink.get("sink") == "none":
        return ALERT_SINK_NOTE
    if sink.get("sink") == "email":
        return (f"Alerts are also emailed to {sink.get('email')} from your Gmail. "
                "Firing alerts are always kept in the Activity / Audit page too.")
    return (f"Alerts are also posted to your {sink.get('sink')} webhook. "
            "Firing alerts are always kept in the Activity / Audit page too.")

# Spec §21 thresholds.
SEARCH_ALERT_AFTER_MINUTES = 30
AGENT_STUCK_AFTER_MINUTES = 30
# Gmail is stale when nothing arrived for two sync intervals.
GMAIL_STALE_MULTIPLIER = 2

_SEARCH_STATUS_STATE_KEY = "search:source_status"
_SEARCH_STATUS_FILE = Path(os.environ.get("CIOS_SEARCH_STATUS_FILE") or
                           repo_root() / "services" / "search" / "status.json")

# §21 rows with no source of truth in the DB — evaluated by nobody.
# Apply failures are not recorded (no failure status/event exists) and
# CAPTCHA encounters are not recorded either. Listing them here, instead
# of silently omitting them, keeps the gap visible.
UNEVALUABLE_RULES = [
    {
        "rule": "apply_failed",
        "severity": "warning",
        "reason": "No source of truth: application failures are not recorded "
                  "(no failure status or event type exists in the database), "
                  "so an alert would be invented, not measured.",
        "spec": "spec §21: 'Application to [job] failed, nothing sent'",
    },
    {
        "rule": "captcha_needs_takeover",
        "severity": "info",
        "reason": "No source of truth: CAPTCHA encounters are not recorded "
                  "anywhere the API can read.",
        "spec": "spec §21: 'Needs you — take over the browser to continue'",
    },
]

ALERT_RULES = [
    {"rule": "search_source_failure_30m", "severity": "warning",
     "spec": "spec §21: job search source down — alert after 30 min",
     "description": "A job source reported failure and has had no successful run for 30+ minutes."},
    {"rule": "gmail_sync_down", "severity": "warning",
     "spec": "spec §21: Gmail sync down — alert",
     "description": "Gmail is connected but no email has arrived for 2+ sync intervals."},
    {"rule": "agent_stuck", "severity": "warning",
     "spec": "spec §21: agent stuck — 'Agent paused on [job], no application sent'",
     "description": "An agent run has been 'running' for 30+ minutes."},
    {"rule": "audit_chain_broken", "severity": "critical",
     "spec": "docs/observability/audit-log.md: any chain break alerts (critical)",
     "description": "The hash-chained audit log failed verification."},
]

# ---------------------------------------------------------------------------
# Alerts (spec §21) — evaluate real state, emit to log + audit log only
# ---------------------------------------------------------------------------
def _parse_ts(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _read_search_status(status_file: Path | None = None) -> dict:
    """Read live per-source status from StateStore first (multi-replica cloud
    path), falling back to ``services/search/status.json`` only if present."""
    state_entry = get_state_store().get(_SEARCH_STATUS_STATE_KEY)
    if isinstance(state_entry, dict) and state_entry:
        return dict(state_entry)
    target = status_file or _SEARCH_STATUS_FILE
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _alert(rule: str, severity: str, status: str, message: str, detail: dict | None = None,
             sink: dict | None = None) -> dict:
    sink = sink or {"sink": "none"}
    return {
        "rule": rule, "severity": severity, "status": status, "message": message,
        "detail": detail or {}, "sink": sink.get("sink", "none"),
        "sinkNote": alert_sink_note(sink),
        "evaluatedAt": datetime.now(UTC).isoformat(),
    }


def evaluate_alerts(db, *, now: datetime | None = None, search_status: dict | None = None,
                    gmail_connected: bool | None = None, user_id: str | None = None,
                    sink: dict | None = None) -> dict:
    """Evaluate the §21 alert rules against real state.

    Returns ``{"alerts": [...], "unevaluable": [...], "sink": <this
    user's sink, default "none">, "sinkNote": ..., "evaluatedAt": ...}``.
    ``alerts`` holds one entry per evaluable rule (firing entries are
    per failing source / stuck run). Nothing is sent anywhere and
    nothing is written here — use :func:`emit_alerts` to log + audit-log
    firing alerts and deliver them to the user's sink.
    """
    from ...models.models import AgentRun, Email
    from ..audit import verify_chain
    from ..vault import gmail_secret_name, has_secret

    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    effective_sink = sink if sink is not None else get_alert_sink(db, user_id)
    alerts: list[dict] = []

    # 1. Job search source failure after 30 min (spec §21).
    stored = search_status if search_status is not None else _read_search_status()
    failing_sources = []
    for source, entry in sorted(stored.items()):
        if not isinstance(entry, dict) or source == "_totals":
            continue
        status = str(entry.get("status", "")).lower()
        if status not in {"failed", "error", "blocked"}:
            continue
        last_success = _parse_ts(entry.get("last_success_at") or entry.get("last_success"))
        last_attempt = (
            _parse_ts(entry.get("finished_at"))
            or _parse_ts(entry.get("last_run"))
            or _parse_ts(entry.get("started_at"))
        )
        reference = last_success or last_attempt
        if reference is None or (now - reference) >= timedelta(minutes=SEARCH_ALERT_AFTER_MINUTES):
            failing_sources.append((source, last_success, status))
    if failing_sources:
        for source, last_success, status in failing_sources:
            alerts.append(_alert(
                "search_source_failure_30m", "warning", "firing",
                f"Jobs from {source} are paused, last successful update "
                f"{last_success.isoformat() if last_success else 'never'}",
                {"source": source, "status": status,
                 "lastSuccessAt": last_success.isoformat() if last_success else None,
                 "thresholdMinutes": SEARCH_ALERT_AFTER_MINUTES},
                sink=effective_sink))
    else:
        alerts.append(_alert("search_source_failure_30m", "warning", "clear",
                             "No job source has been failing for 30+ minutes.", {},
                             sink=effective_sink))

    # 2. Gmail sync down (spec §21). Per-user when a user is in scope:
    # that user's own vault token. With no user in scope there is no
    # connection to report — deliberately no shared fallback, so one
    # account can never gate alert behaviour for the whole install.
    if gmail_connected is None:
        if user_id is not None:
            connected = has_secret(gmail_secret_name(str(user_id)))
        else:
            connected = False
    else:
        connected = gmail_connected
    if not connected:
        alerts.append(_alert("gmail_sync_down", "warning", "clear",
                             "Gmail is not connected, so no sync is expected.", {"connected": False},
                             sink=effective_sink))
    else:
        email_q = db.query(Email)
        if user_id is not None:
            email_q = email_q.filter(Email.user_id == str(user_id))
        last_email = email_q.order_by(Email.received_at.desc()).first()
        stale_after = timedelta(minutes=settings.email_sync_interval_minutes * GMAIL_STALE_MULTIPLIER)
        last_received = _parse_ts(last_email.received_at) if last_email else None
        if last_received is None or (now - last_received) >= stale_after:
            alerts.append(_alert(
                "gmail_sync_down", "warning", "firing",
                "Email sync paused, applications still tracked in CIOS"
                + (f" — last email received {last_received.isoformat()}"
                   if last_received else " — no email has ever been received"),
                {"connected": True,
                 "lastReceivedAt": last_received.isoformat() if last_received else None,
                 "staleAfterMinutes": settings.email_sync_interval_minutes * GMAIL_STALE_MULTIPLIER},
                sink=effective_sink))
        else:
            alerts.append(_alert("gmail_sync_down", "warning", "clear",
                                 "Gmail sync is receiving email within the expected interval.",
                                 {"connected": True,
                                  "lastReceivedAt": last_received.isoformat()},
                                 sink=effective_sink))

    # 3. Agent stuck (spec §21).
    run_q = db.query(AgentRun).filter(AgentRun.status == "running")
    if user_id is not None:
        run_q = run_q.filter(AgentRun.user_id == str(user_id))
    stuck = []
    for run in run_q.all():
        started = _parse_ts(run.started_at)
        if started is not None and (now - started) >= timedelta(minutes=AGENT_STUCK_AFTER_MINUTES):
            stuck.append((run, started))
    if stuck:
        for run, started in stuck:
            alerts.append(_alert(
                "agent_stuck", "warning", "firing",
                f"Agent paused on run {run.id}, no application sent",
                {"runId": run.id, "kind": run.kind,
                 "startedAt": started.isoformat(),
                 "thresholdMinutes": AGENT_STUCK_AFTER_MINUTES},
                sink=effective_sink))
    else:
        alerts.append(_alert("agent_stuck", "warning", "clear",
                             "No agent run has been running for 30+ minutes.", {},
                             sink=effective_sink))

    # 4. Audit chain break (docs/observability/audit-log.md: critical).
    valid, detail = verify_chain(db)
    if not valid:
        alerts.append(_alert("audit_chain_broken", "critical", "firing",
                             f"Audit log failed verification: {detail}",
                             {"detail": detail}, sink=effective_sink))
    else:
        alerts.append(_alert("audit_chain_broken", "critical", "clear",
                             "Audit hash chain verifies.", {}, sink=effective_sink))

    return {"alerts": alerts, "unevaluable": UNEVALUABLE_RULES,
            "sink": effective_sink.get("sink", "none"),
            "sinkNote": alert_sink_note(effective_sink),
            "evaluatedAt": now.isoformat()}


def _deliver_alert_external(db, user_id: str | None, sink: dict, alert: dict) -> bool:
    """Deliver one firing alert to the user's own external sink.
    Webhook/Slack: one HTTPS POST of the alert as JSON. Email: one
    message from the user's own Gmail (needs their gmail.send
    consent). Any failure returns False and is logged — delivery
    never raises, and the in-app audit record is unaffected."""
    kind = (sink or {}).get("sink") or "none"
    if kind in ("webhook", "slack"):
        url = (sink or {}).get("webhookUrl") or ""
        try:
            import httpx

            from ..llm.probe import validate_url_safety

            safe, reason = validate_url_safety(url, allow_local=False, require_dns=False)
            if not safe:
                log.warning("alert_sink_blocked", sink=kind, rule=alert["rule"], reason=reason)
                return False

            payload = {"rule": alert["rule"], "severity": alert["severity"],
                       "message": alert["message"], "detail": alert.get("detail", {})}
            if kind == "slack":
                payload = {"text": f"[{alert['severity']}] {alert['rule']}: {alert['message']}"}
            try:
                resp = httpx.post(url, json=payload, timeout=10.0, follow_redirects=False)
            except TypeError:
                resp = httpx.post(url, json=payload, timeout=10.0)
            return 200 <= resp.status_code < 300
        except Exception as exc:  # noqa: BLE001 — delivery failure is not an alert failure
            log.warning("alert_sink_delivery_failed", sink=kind, rule=alert["rule"], error=str(exc))
            return False
    if kind == "email":
        try:
            from ...services.gmail_sync import send_gmail_message

            send_gmail_message(db, str(user_id), (sink or {}).get("email") or "",
                               f"CIOS alert: {alert['rule']}", alert["message"])
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("alert_sink_delivery_failed", sink=kind, rule=alert["rule"], error=str(exc))
            return False
    return False


def emit_alerts(db, evaluation: dict, *, actor: str = "system", user_id: str | None = None) -> int:
    """Log every firing alert as structured JSON and write it to the
    append-only audit log (``alert.firing``), so it is visible in the
    Activity / Audit page. When the user configured an external sink,
    each firing alert is also delivered there (webhook/Slack POST, or
    email from their own Gmail). Returns the number of firing alerts
    emitted. This is the only alert output. Commits the audit rows it
    writes."""
    from ..audit import write_audit

    sink = get_alert_sink(db, user_id)
    firing = [a for a in evaluation.get("alerts", []) if a["status"] == "firing"]
    for alert in firing:
        log.warning("alert_firing", rule=alert["rule"], severity=alert["severity"],
                    message=alert["message"], sink=sink.get("sink", "none"))
        write_audit(db, actor=actor, action="alert.firing", entity_type="alert",
                    entity_id=alert["rule"], user_id=user_id,
                    details={"rule": alert["rule"], "severity": alert["severity"],
                             "message": alert["message"], "detail": alert.get("detail", {}),
                             "sink": sink.get("sink", "none")})
        _deliver_alert_external(db, user_id, sink, alert)
    if firing:
        db.commit()
    return len(firing)

__all__ = [
    "AGENT_STUCK_AFTER_MINUTES",
    "ALERT_RULES",
    "ALERT_SINK",
    "ALERT_SINKS",
    "ALERT_SINK_NOTE",
    "GMAIL_STALE_MULTIPLIER",
    "SEARCH_ALERT_AFTER_MINUTES",
    "UNEVALUABLE_RULES",
    "alert_sink_note",
    "emit_alerts",
    "evaluate_alerts",
    "get_alert_sink",
]

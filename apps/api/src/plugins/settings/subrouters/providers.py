"""LLM provider directory: per-user connection state, spend and vault
keys."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ....core.audit import write_audit
from ....core.database import get_db
from ....core.llm import (
    REASONING_EFFORT_VALUES,
    fetch_provider_models,
    get_routing_config,
    is_local_provider,
    save_routing_config,
    test_provider_connection,
    validate_url_safety,
)
from ....core.plugins import require_permission
from ....core.provider_catalog import (
    PROVIDER_CATALOG,
    PROVIDER_NAMES,
    PROVIDERS,
)
from ....core.redaction import redact_text, scrubbing_secret
from ....core.security import get_current_user, get_user_settings
from ....core.state_store import get_state_store
from ....core.user_prefs import effective_currency
from ....core.vault import delete_secret, get_secret, has_secret, llm_secret_name, set_secret
from ....models.models import AgentRun, ConfigEntry
from ....schemas import (
    LlmRoutingConfigIn,
    LlmRoutingConfigOut,
    ProviderModelsOut,
    ProviderOut,
    ProviderTestIn,
    ProviderTestOut,
)
from . import PluginToggleIn

api = APIRouter(tags=["Settings"])

# LLM provider catalog (spec §6): lives in core/provider_catalog.py —
# re-exported by the package module so existing imports keep working.
# The catalog is a code constant; per-user connection state lives in
# ConfigEntry rows (plugin_id "provider:<id>", key "security"), created
# on first list by ensure_provider_catalog() below — idempotent, so a
# reset re-seeds the same rows.


def ensure_provider_catalog(db, user_id: str) -> None:
    """Durable seed: one ConfigEntry per catalog provider for this user,
    created only when missing. Safe to call on every list — it never
    overwrites existing connection state."""
    for pid, _ in PROVIDER_CATALOG:
        existing = db.query(ConfigEntry).filter(
            ConfigEntry.user_id == user_id, ConfigEntry.plugin_id == f"provider:{pid}",
            ConfigEntry.key == "security").first()
        if not existing:
            db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user_id, plugin_id=f"provider:{pid}",
                               key="security", value={"enabled": False}, updated_by="system:seed"))
    db.commit()


class ProviderSecurityIn(BaseModel):
    defaultModel: str | None = None
    baseUrl: str | None = None
    costCapPerMonth: float | None = None
    enabled: bool | None = None
    resumeConsent: bool | None = None
    reasoningEffort: str | None = None


class ProviderKeyIn(BaseModel):
    apiKey: str


class ProviderKeyStatusOut(BaseModel):
    providerId: str
    hasApiKey: bool = False


def user_currency(db, user) -> str:
    """This user's effective currency (explicit choice, else locale,
    else the global fallback) — see core/user_prefs.py. Cost caps and
    spend are denominated in this currency, never AUD."""
    settings = get_user_settings(db, uuid.UUID(user.id))
    return effective_currency(settings.currency, settings.locale)


def provider_spend(db, user, provider_id: str, currency: str) -> dict:
    """Spend recorded for this provider in the current calendar month,
    in the user's effective ``currency``.

    Each run contributes exactly once, from its best stored amount:
    the converted amount (``cost_amount``/``cost_currency``, recorded
    with a real fetched rate at run time) where present, else the
    exact USD cost (``cost_usd``), else the legacy AUD amount
    (``cost_aud`` — rows recorded before the F3 re-denomination).
    Amounts already in ``currency`` need no rate; anything else is
    converted once per source currency with a REAL fetched rate
    (``core/fx.py``). ``AgentLog`` rows are NOT summed: the run-level
    writer records cost on ``AgentRun`` only, so per-step rows would
    double-count the same spend once that writer lands.

    Returns ``{"spent", "spent_aud", "unavailable"}``. ``spent`` is
    None when nothing was recorded. ``unavailable`` is True when a
    conversion was needed but no live rate could be fetched (or the
    pair cannot be priced): the spend is then None, never a partial
    sum or a guessed number — a partial sum would understate spend
    against the cap. ``spent_aud`` is the legacy AUD equivalent (None
    when no rate was fetched to price it; equal to ``spent`` when the
    user's currency is AUD). The legacy ``cost_aud`` column keeps
    being written by the run recorder (F3); this reader only sums
    from the stored columns, it never rewrites them."""
    from ....core.fx import FxUnavailable, convert, get_rates

    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = db.query(AgentRun.cost_usd, AgentRun.cost_aud, AgentRun.cost_amount,
                    AgentRun.cost_currency).filter(
        AgentRun.user_id == user.id, AgentRun.provider == provider_id,
        AgentRun.started_at >= start).all()
    totals: dict[str, float] = {}
    for cost_usd, cost_aud, cost_amount, cost_currency in rows:
        if cost_amount is not None and cost_currency:
            ccy = str(cost_currency).strip().upper()
            totals[ccy] = totals.get(ccy, 0.0) + float(cost_amount)
        elif cost_usd is not None:
            totals["USD"] = totals.get("USD", 0.0) + float(cost_usd)
        elif cost_aud is not None:
            totals["AUD"] = totals.get("AUD", 0.0) + float(cost_aud)
    if not totals or sum(totals.values()) == 0:
        return {"spent": None, "spent_aud": None, "unavailable": False}
    if set(totals) == {currency}:
        spent = totals[currency]
        return {"spent": float(spent),
                "spent_aud": float(spent) if currency == "AUD" else None,
                "unavailable": False}
    try:
        rates = get_rates(currency)
    except FxUnavailable:
        return {"spent": None, "spent_aud": None, "unavailable": True}
    spent = 0.0
    spent_aud = 0.0
    for source_currency, total in totals.items():
        converted = convert(total, source_currency, currency, rates)
        converted_aud = convert(total, source_currency, "AUD", rates)
        if converted is None or converted_aud is None:
            return {"spent": None, "spent_aud": None, "unavailable": True}
        spent += converted
        spent_aud += converted_aud
    return {"spent": float(spent), "spent_aud": float(spent_aud), "unavailable": False}


def provider_out(provider_id: str, db, user, currency: str | None = None) -> ProviderOut:
    row = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == f"provider:{provider_id}",
                                       ConfigEntry.key == "security").first()
    value = row.value if row else {}
    currency = currency or user_currency(db, user)
    spend = provider_spend(db, user, provider_id, currency)
    return ProviderOut(id=provider_id, name=PROVIDER_NAMES.get(provider_id, provider_id),
                       enabled=bool(value.get("enabled", False)),
                       defaultModel=value.get("defaultModel"),
                       baseUrl=value.get("baseUrl") or value.get("base_url"),
                       costCapPerMonth=value.get("costCapPerMonth"),
                       hasApiKey=has_secret(llm_secret_name(user.id, provider_id)),
                       costThisMonthAud=spend["spent_aud"],
                       costThisMonth=spend["spent"], costCurrency=currency,
                       costThisMonthUnavailable=spend["unavailable"],
                       reasoningEffort=value.get("reasoningEffort") or value.get("reasoning_effort"),
                       resumeConsent=bool(value.get("resumeConsent", False)))


@api.get("/api/v1/providers", response_model=list[ProviderOut])
def list_providers(db: Session = Depends(get_db), user=Depends(get_current_user),
                   _perm=Depends(require_permission("settings", "providers.read"))):
    ensure_provider_catalog(db, user.id)
    currency = user_currency(db, user)
    return [provider_out(pid, db, user, currency) for pid in PROVIDERS]


@api.get("/api/v1/providers/routing", response_model=LlmRoutingConfigOut)
def get_llm_routing(db: Session = Depends(get_db), user=Depends(get_current_user),
                    _perm=Depends(require_permission("settings", "providers.read"))):
    return LlmRoutingConfigOut(**get_routing_config(db, str(user.id)))


@api.put("/api/v1/providers/routing", response_model=LlmRoutingConfigOut)
def update_llm_routing(body: LlmRoutingConfigIn, db: Session = Depends(get_db),
                       user=Depends(get_current_user),
                       _perm=Depends(require_permission("settings", "providers.write"))):
    current = get_routing_config(db, str(user.id))
    if body.taskModels is not None:
        task_dict = body.taskModels.model_dump()
        for task_name, assignment in task_dict.items():
            if assignment is not None:
                pid = str(assignment.get("providerId") or "").strip().lower()
                if pid not in PROVIDERS:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Unknown provider '{assignment.get('providerId')}' for task '{task_name}'",
                    )
        current["taskModels"] = task_dict
    if body.localOnlyPrivacyLock is not None:
        current["localOnlyPrivacyLock"] = body.localOnlyPrivacyLock
    if body.scrubPiiForCloud is not None:
        current["scrubPiiForCloud"] = body.scrubPiiForCloud
    saved = save_routing_config(db, str(user.id), current, actor=f"user:{user.id}")
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="llm.routing_updated",
        entity_type="llm",
        entity_id="routing",
        user_id=user.id,
        details={
            "local_only_privacy_lock": bool(saved.get("localOnlyPrivacyLock", False)),
            "scrub_pii_for_cloud": bool(saved.get("scrubPiiForCloud", True)),
        },
    )
    db.commit()
    return LlmRoutingConfigOut(**saved)


def _provider_security_value(db: Session, user_id: str, provider_id: str) -> dict:
    row = db.query(ConfigEntry).filter(
        ConfigEntry.user_id == str(user_id),
        ConfigEntry.plugin_id == f"provider:{provider_id}",
        ConfigEntry.key == "security",
    ).first()
    return dict(row.value) if row and isinstance(row.value, dict) else {}


@api.get("/api/v1/providers/{provider_id}/models", response_model=ProviderModelsOut)
def list_provider_models(provider_id: str, refresh: bool = False, baseUrl: str | None = None,
                         db: Session = Depends(get_db), user=Depends(get_current_user),
                         _perm=Depends(require_permission("settings", "providers.read"))):
    _check_provider(provider_id)
    value = _provider_security_value(db, user.id, provider_id)
    base_url = baseUrl if baseUrl is not None else (value.get("baseUrl") or value.get("base_url"))
    effective_base_url = base_url.strip() if isinstance(base_url, str) and base_url.strip() else None
    allow_local = provider_id in {"ollama", "lm-studio", "openai-compatible"}
    if effective_base_url:
        safe, err = validate_url_safety(effective_base_url, allow_local=allow_local)
        if not safe:
            raise HTTPException(status_code=422, detail=f"SSRF violation: {err}")
    routing = get_routing_config(db, str(user.id))
    if routing.get("localOnlyPrivacyLock") and not is_local_provider(provider_id, effective_base_url):
        raise HTTPException(
            status_code=403,
            detail="LOCAL_ONLY_PRIVACY_LOCK: Local-Only Privacy Lock blocks non-local providers",
        )
    api_key = get_secret(llm_secret_name(user.id, provider_id))
    with scrubbing_secret(api_key):
        try:
            result = fetch_provider_models(
                provider_id,
                api_key=api_key,
                base_url=effective_base_url,
                allow_local=allow_local,
                refresh=refresh,
                state_store=get_state_store(),
                user_id=str(user.id),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_text(str(exc))) from exc
    return ProviderModelsOut(**result)


@api.post("/api/v1/providers/{provider_id}/test", response_model=ProviderTestOut)
def test_provider_endpoint(provider_id: str, body: ProviderTestIn | None = None,
                           db: Session = Depends(get_db), user=Depends(get_current_user),
                           _perm=Depends(require_permission("settings", "providers.write"))):
    _check_provider(provider_id)
    value = _provider_security_value(db, user.id, provider_id)
    stored_base_url = value.get("baseUrl") or value.get("base_url")
    effective_base_url = (
        body.baseUrl.strip() if body and body.baseUrl is not None else ""
    ) or (str(stored_base_url).strip() if stored_base_url else None)
    effective_model = (
        body.model.strip() if body and body.model is not None else ""
    ) or (str(value.get("defaultModel")).strip() if value.get("defaultModel") else None)
    allow_local = provider_id in {"ollama", "lm-studio", "openai-compatible"}
    if effective_base_url:
        safe, err = validate_url_safety(effective_base_url, allow_local=allow_local)
        if not safe:
            raise HTTPException(status_code=422, detail=f"SSRF violation: {err}")
    routing = get_routing_config(db, str(user.id))
    if routing.get("localOnlyPrivacyLock") and not is_local_provider(provider_id, effective_base_url):
        raise HTTPException(
            status_code=403,
            detail="LOCAL_ONLY_PRIVACY_LOCK: Local-Only Privacy Lock blocks non-local providers",
        )
    api_key = get_secret(llm_secret_name(user.id, provider_id))
    with scrubbing_secret(api_key):
        try:
            result = test_provider_connection(
                provider_id,
                model_id=effective_model,
                api_key=api_key,
                base_url=effective_base_url,
                allow_local=allow_local,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_text(str(exc))) from exc
    write_audit(
        db,
        actor=f"user:{user.id}",
        action="provider.tested",
        entity_type="provider",
        entity_id=provider_id,
        user_id=user.id,
        details={"connected": bool(result.get("connected"))},
    )
    db.commit()
    return ProviderTestOut(**result)


@api.put("/api/v1/providers/{provider_id}/security", response_model=ProviderOut)
def update_provider_security(provider_id: str, body: ProviderSecurityIn, db: Session = Depends(get_db),
                             user=Depends(get_current_user),
                             _perm=Depends(require_permission("settings", "providers.write"))):
    if provider_id not in PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown provider")
    row = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == f"provider:{provider_id}",
                                       ConfigEntry.key == "security").first()
    value = dict(row.value) if row else {}
    if "baseUrl" in body.model_fields_set:
        if body.baseUrl is not None and body.baseUrl.strip():
            cleaned_url = body.baseUrl.strip()
            allow_local = provider_id in {"ollama", "lm-studio", "openai-compatible"}
            safe, err = validate_url_safety(cleaned_url, allow_local=allow_local)
            if not safe:
                raise HTTPException(status_code=422, detail=f"SSRF violation: {err}")
            value["baseUrl"] = cleaned_url
        else:
            value.pop("baseUrl", None)
            value.pop("base_url", None)
    if body.defaultModel is not None:
        value["defaultModel"] = body.defaultModel
    if body.costCapPerMonth is not None:
        value["costCapPerMonth"] = body.costCapPerMonth
    if body.enabled is not None:
        value["enabled"] = body.enabled
    if body.resumeConsent is not None:
        value["resumeConsent"] = body.resumeConsent
    if "reasoningEffort" in body.model_fields_set:
        if body.reasoningEffort is not None and body.reasoningEffort.strip():
            cleaned_effort = body.reasoningEffort.strip().lower()
            if cleaned_effort not in REASONING_EFFORT_VALUES:
                raise HTTPException(
                    status_code=422,
                    detail=f"reasoningEffort must be one of: {', '.join(REASONING_EFFORT_VALUES)}",
                )
            value["reasoningEffort"] = cleaned_effort
        else:
            value.pop("reasoningEffort", None)
            value.pop("reasoning_effort", None)
    if row:
        row.value = value
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id, plugin_id=f"provider:{provider_id}",
                           key="security", value=value, updated_by=f"user:{user.id}"))
    write_audit(db, actor=f"user:{user.id}", action="provider.security_updated", entity_type="provider",
                entity_id=provider_id, user_id=user.id, details={"has_api_key": has_secret(llm_secret_name(user.id, provider_id))})
    db.commit()
    return provider_out(provider_id, db, user)


@api.post("/api/v1/providers/{provider_id}/toggle", response_model=ProviderOut)
def toggle_provider(provider_id: str, body: PluginToggleIn, db: Session = Depends(get_db),
                    user=Depends(get_current_user),
                    _perm=Depends(require_permission("settings", "providers.write"))):
    if provider_id not in PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown provider")
    row = db.query(ConfigEntry).filter(ConfigEntry.user_id == user.id, ConfigEntry.plugin_id == f"provider:{provider_id}",
                                       ConfigEntry.key == "security").first()
    value = dict(row.value) if row else {}
    value["enabled"] = body.enabled
    if row:
        row.value = value
        row.version += 1
    else:
        db.add(ConfigEntry(id=str(uuid.uuid4()), user_id=user.id, plugin_id=f"provider:{provider_id}",
                           key="security", value=value, updated_by=f"user:{user.id}"))
    db.commit()
    return provider_out(provider_id, db, user)


def _check_provider(provider_id: str) -> None:
    if provider_id not in PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown provider")


@api.post("/api/v1/providers/{provider_id}/key", response_model=ProviderOut)
def store_provider_key(provider_id: str, body: ProviderKeyIn, db: Session = Depends(get_db),
                       user=Depends(get_current_user),
                       _perm=Depends(require_permission("settings", "providers.write"))):
    """Store this user's API key for a provider in the secure vault.

    The key is stored per user (vault name carries the user id) and is
    NEVER returned in any response, written to the audit log, or logged:
    responses and audit entries carry only ``has_api_key`` (boolean)."""
    _check_provider(provider_id)
    key = (body.apiKey or "").strip()
    if not key:
        raise HTTPException(status_code=422, detail="API key is required")
    if len(key) > 4096:
        raise HTTPException(status_code=422, detail="API key is too long")
    set_secret(llm_secret_name(user.id, provider_id), key)
    write_audit(db, actor=f"user:{user.id}", action="provider.api_key_stored", entity_type="provider",
                entity_id=provider_id, user_id=user.id, details={"has_api_key": True})
    db.commit()
    return provider_out(provider_id, db, user)


@api.get("/api/v1/providers/{provider_id}/key", response_model=ProviderKeyStatusOut)
def provider_key_status(provider_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
                        _perm=Depends(require_permission("settings", "providers.read"))):
    """Key presence only: whether this user has a key stored for the
    provider. The key itself is never returned."""
    _check_provider(provider_id)
    return ProviderKeyStatusOut(providerId=provider_id,
                                hasApiKey=has_secret(llm_secret_name(user.id, provider_id)))


@api.delete("/api/v1/providers/{provider_id}/key", response_model=ProviderOut)
def revoke_provider_key(provider_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
                        _perm=Depends(require_permission("settings", "providers.write"))):
    """Revoke (delete) this user's stored API key for a provider.
    Idempotent: revoking when no key is stored still succeeds."""
    _check_provider(provider_id)
    delete_secret(llm_secret_name(user.id, provider_id))
    write_audit(db, actor=f"user:{user.id}", action="provider.api_key_revoked", entity_type="provider",
                entity_id=provider_id, user_id=user.id, details={"has_api_key": False})
    db.commit()
    return provider_out(provider_id, db, user)

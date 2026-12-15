"""Core LLM Router: per-task model routing, Local-Only Privacy Lock,
cloud PII scrubbing, multi-currency monthly cost caps, and streaming.

Never imports ``src.plugins.*``; persists per-user routing settings in
``ConfigEntry(plugin_id="llm", key="routing")``.
"""
from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from ...models.models import AgentRun, ConfigEntry
from ..fx import FxUnavailable, convert, get_rates
from ..provider_catalog import KEY_OPTIONAL_PROVIDERS, PROVIDER_CATALOG, get_provider_spec
from ..redaction import redact_text, scrubbing_secret
from ..security import get_user_settings
from ..state_store import get_state_store
from ..user_prefs import effective_currency
from ..vault import get_secret, has_secret, llm_secret_name
from .pii_scrubber import restore_pii, scrub_messages
from .probe import (
    VERTEX_EXPRESS_BASE_URL,
    extract_vertex_global_base,
    is_gemini_api_blocked_error,
    is_vertex_api_key,
)


class PrivacyLockError(RuntimeError):
    """Raised when Local-Only Privacy Lock blocks a remote AI provider."""


class LlmRouterError(RuntimeError):
    """Raised when routing or LiteLLM invocation fails."""


TASK_KEYS: tuple[str, ...] = ("assistant", "tailoring", "judge", "browser_agent")
_TASK_TO_CAMEL: dict[str, str] = {
    "assistant": "assistant",
    "tailoring": "tailoring",
    "judge": "judge",
    "browser_agent": "browserAgent",
    "browseragent": "browserAgent",
}
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_log = logging.getLogger(__name__)
# Conservative USD-per-1M-token fallback rates for unpriced/custom cloud models.
_FALLBACK_PROMPT_USD_PER_1M = 1.0
_FALLBACK_COMPLETION_USD_PER_1M = 3.0


def _estimate_fallback_cost_usd(usage: dict[str, int]) -> float:
    prompt_toks = int(usage.get("prompt_tokens") or 0)
    completion_toks = int(usage.get("completion_tokens") or 0)
    if prompt_toks <= 0 and completion_toks <= 0:
        return 0.0
    return (
        prompt_toks * _FALLBACK_PROMPT_USD_PER_1M
        + completion_toks * _FALLBACK_COMPLETION_USD_PER_1M
    ) / 1_000_000.0


def is_local_provider(provider_id: str, base_url: str | None = None) -> bool:
    """True ONLY for ``ollama``, ``lm-studio`` (default/loopback), or
    ``openai-compatible`` whose explicit ``base_url`` targets loopback."""
    pid = (provider_id or "").strip().lower()
    if pid in ("ollama", "lm-studio"):
        if not base_url or not str(base_url).strip():
            return True
        parsed = urlparse(str(base_url).strip())
        if parsed.scheme not in ("http", "https"):
            return False
        return (parsed.hostname or "").lower() in _LOCAL_HOSTS
    if pid in ("openai-compatible", "openai_compatible"):
        parsed = urlparse(str(base_url or "").strip())
        if parsed.scheme not in ("http", "https"):
            return False
        return (parsed.hostname or "").lower() in _LOCAL_HOSTS
    return False


def _default_routing_config() -> dict[str, Any]:
    return {
        "taskModels": {
            "assistant": None,
            "tailoring": None,
            "judge": None,
            "browserAgent": None,
        },
        "localOnlyPrivacyLock": False,
        "scrubPiiForCloud": True,
    }


def _normalize_task_assignment(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw or ":" not in raw:
            return None
        pid, model = raw.split(":", 1)
        pid_c, model_c = pid.strip().lower(), model.strip()
        if pid_c and model_c:
            return {"providerId": pid_c, "model": model_c}
        return None
    if isinstance(value, dict):
        pid = str(value.get("providerId") or value.get("provider") or "").strip().lower()
        model = str(value.get("model") or "").strip()
        if pid and model:
            return {"providerId": pid, "model": model}
    return None


def _normalize_routing_config(raw: Any) -> dict[str, Any]:
    cfg = _default_routing_config()
    if not isinstance(raw, dict):
        return cfg
    raw_tasks = raw.get("taskModels")
    if isinstance(raw_tasks, dict):
        for k, camel in (
            ("assistant", "assistant"),
            ("tailoring", "tailoring"),
            ("judge", "judge"),
            ("browserAgent", "browserAgent"),
            ("browser_agent", "browserAgent"),
        ):
            if k in raw_tasks:
                cfg["taskModels"][camel] = _normalize_task_assignment(raw_tasks.get(k))
    if "localOnlyPrivacyLock" in raw:
        cfg["localOnlyPrivacyLock"] = bool(raw["localOnlyPrivacyLock"])
    if "scrubPiiForCloud" in raw:
        cfg["scrubPiiForCloud"] = bool(raw["scrubPiiForCloud"])
    return cfg


def get_routing_config(db: Session, user_id: str) -> dict[str, Any]:
    row = (
        db.query(ConfigEntry)
        .filter(
            ConfigEntry.user_id == str(user_id),
            ConfigEntry.plugin_id == "llm",
            ConfigEntry.key == "routing",
        )
        .first()
    )
    return _normalize_routing_config(row.value if row else None)


def save_routing_config(
    db: Session,
    user_id: str,
    config: dict[str, Any],
    *,
    actor: str | None = None,
) -> dict[str, Any]:
    uid = str(user_id)
    normalized = _normalize_routing_config(config)
    row = (
        db.query(ConfigEntry)
        .filter(
            ConfigEntry.user_id == uid,
            ConfigEntry.plugin_id == "llm",
            ConfigEntry.key == "routing",
        )
        .first()
    )
    if row is None:
        row = ConfigEntry(
            id=str(uuid.uuid4()),
            user_id=uid,
            plugin_id="llm",
            key="routing",
            value=normalized,
            version=1,
            updated_by=actor or f"user:{uid}",
        )
        db.add(row)
    else:
        row.value = normalized
        row.version = int(row.version or 1) + 1
        row.updated_by = actor or f"user:{uid}"
    db.commit()
    db.refresh(row)
    return _normalize_routing_config(row.value)


def _user_currency(db: Session, user: Any) -> str:
    settings = get_user_settings(db, user.id)
    return effective_currency(settings.currency, settings.locale)


def _cost_this_month(db: Session, user_id: str, provider_id: str, currency: str) -> dict[str, Any]:
    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = (
        db.query(AgentRun.cost_usd, AgentRun.cost_aud, AgentRun.cost_amount, AgentRun.cost_currency)
        .filter(
            AgentRun.user_id == str(user_id),
            AgentRun.provider == provider_id,
            AgentRun.started_at >= start,
        )
        .all()
    )
    totals: dict[str, float] = {}
    for cost_usd, cost_aud, cost_amount, cost_currency in rows:
        ccy = str(cost_currency or "").strip().upper()
        if cost_amount is not None and ccy:
            totals[ccy] = totals.get(ccy, 0.0) + float(cost_amount)
        elif cost_usd is not None:
            totals["USD"] = totals.get("USD", 0.0) + float(cost_usd)
        elif cost_aud is not None:
            totals["AUD"] = totals.get("AUD", 0.0) + float(cost_aud)

    nonzero = {ccy: total for ccy, total in totals.items() if total != 0}
    if not nonzero:
        return {"spent": 0.0, "spent_aud": 0.0, "rates": None}

    target_ccy = (currency or "AUD").strip().upper()
    if set(nonzero) == {target_ccy}:
        spent_only = nonzero[target_ccy]
        return {
            "spent": float(spent_only),
            "spent_aud": float(spent_only) if target_ccy == "AUD" else None,
            "rates": None,
        }

    rates = get_rates(target_ccy)
    spent = 0.0
    spent_aud = 0.0
    for source_currency, total in nonzero.items():
        converted = total if source_currency == target_ccy else convert(total, source_currency, target_ccy, rates)
        converted_aud = total if source_currency == "AUD" else convert(total, source_currency, "AUD", rates)
        if converted is None or converted_aud is None:
            raise FxUnavailable(f"{source_currency} spend cannot be priced in {target_ccy}/AUD")
        spent += converted
        spent_aud += converted_aud
    return {"spent": float(spent), "spent_aud": float(spent_aud), "rates": rates}


REASONING_EFFORT_VALUES: tuple[str, ...] = ("none", "low", "medium", "high")


def normalize_reasoning_effort(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    return cleaned if cleaned in REASONING_EFFORT_VALUES else None


def resolve_task_route(
    db: Session,
    user: Any,
    *,
    task: str = "assistant",
    override_provider: str | None = None,
    override_model: str | None = None,
    estimated_cost: float | None = None,
) -> dict[str, Any]:
    """Resolve provider + model + privacy/cap gate for ``task``."""
    uid = str(user.id)
    currency = _user_currency(db, user)
    routing = get_routing_config(db, uid)
    privacy_lock = bool(routing["localOnlyPrivacyLock"]) or os.environ.get("CIOS_LOCAL_ONLY_LLM") == "1"
    scrub_cloud = bool(routing["scrubPiiForCloud"])

    rows = (
        db.query(ConfigEntry)
        .filter(
            ConfigEntry.user_id == uid,
            ConfigEntry.plugin_id.like("provider:%"),
            ConfigEntry.key == "security",
        )
        .all()
    )
    by_id = {r.plugin_id.split(":", 1)[1]: (r.value or {}) for r in rows}
    catalog_names = dict(PROVIDER_CATALOG)

    selected_pid: str | None = None
    selected_model: str | None = None
    selected_cfg: dict[str, Any] = {}

    if override_provider:
        pid = str(override_provider).strip().lower()
        selected_pid = pid
        selected_cfg = dict(by_id.get(pid) or {})
        selected_model = (override_model or selected_cfg.get("defaultModel") or "").strip() or None
    else:
        task_camel = _TASK_TO_CAMEL.get(task.strip().lower(), "assistant")
        assigned = routing["taskModels"].get(task_camel)
        if assigned is not None:
            a_pid = assigned["providerId"]
            a_cfg = by_id.get(a_pid) or {}
            if a_cfg.get("enabled"):
                selected_pid = a_pid
                selected_cfg = dict(a_cfg)
                selected_model = assigned["model"]

        if selected_pid is None:
            for pid, _name in PROVIDER_CATALOG:
                if (by_id.get(pid) or {}).get("enabled"):
                    selected_pid = pid
                    selected_cfg = dict(by_id[pid])
                    selected_model = (override_model or selected_cfg.get("defaultModel") or "").strip() or None
                    break

    if not selected_pid:
        return {
            "provider": None,
            "model": None,
            "base_url": None,
            "is_local": False,
            "local_only_privacy_lock": privacy_lock,
            "scrub_pii_for_cloud": scrub_cloud,
            "privacy_locked": False,
            "status": "not_configured",
            "blocked_reason": None,
            "cost_spent": 0.0,
            "cost_cap": None,
            "cost_currency": currency,
            "cost_spent_aud": 0.0,
            "cost_cap_aud": None,
            "reasoning_effort": None,
        }

    name = catalog_names.get(selected_pid, selected_pid)
    raw_base_url = (selected_cfg.get("baseUrl") or selected_cfg.get("base_url") or "").strip() or None
    spec = get_provider_spec(selected_pid)
    default_base = (
        spec.default_base_url
        if spec and spec.default_base_url and spec.transport in ("openai_compatible", "ollama")
        else None
    )
    base_url = raw_base_url or default_base
    if selected_pid == "google-gemini" and not base_url:
        cached_vertex_base = get_state_store().get(f"llm:vertex_global_base:{uid}")
        if isinstance(cached_vertex_base, str) and cached_vertex_base.startswith("https://aiplatform.googleapis.com/"):
            base_url = cached_vertex_base
        elif is_vertex_api_key(get_secret(llm_secret_name(uid, selected_pid))):
            base_url = VERTEX_EXPRESS_BASE_URL
    local_flag = is_local_provider(selected_pid, base_url)

    try:
        cap = (
            float(selected_cfg["costCapPerMonth"])
            if selected_cfg.get("costCapPerMonth") is not None
            else None
        )
    except (TypeError, ValueError):
        cap = None

    resume_consent = (
        bool(selected_cfg["resumeConsent"])
        if "resumeConsent" in selected_cfg and selected_cfg["resumeConsent"] is not None
        else None
    )

    reasoning_effort = normalize_reasoning_effort(
        selected_cfg.get("reasoningEffort") or selected_cfg.get("reasoning_effort")
    )

    spent: float | None = 0.0
    spent_aud: float | None = 0.0
    cap_aud: float | None = None

    base: dict[str, Any] = {
        "provider": selected_pid,
        "model": selected_model,
        "base_url": base_url,
        "is_local": local_flag,
        "local_only_privacy_lock": privacy_lock,
        "scrub_pii_for_cloud": scrub_cloud,
        "privacy_locked": False,
        "resume_consent": resume_consent,
        "reasoning_effort": reasoning_effort,
        "cost_spent": spent,
        "cost_cap": cap,
        "cost_currency": currency,
        "cost_spent_aud": spent_aud,
        "cost_cap_aud": cap_aud,
    }

    if privacy_lock and not local_flag:
        return {
            **base,
            "privacy_locked": True,
            "status": "blocked",
            "blocked_reason": (
                "Local-Only Privacy Lock is active — remote AI providers are blocked."
            ),
        }

    if cap is not None:
        try:
            month = _cost_this_month(db, uid, selected_pid, currency)
        except FxUnavailable:
            return {
                **base,
                "status": "blocked",
                "blocked_reason": (
                    f"Couldn't check the {name} cost cap of {cap:.2f} {currency} "
                    "for this month — live exchange rates were unavailable — "
                    "so the provider was not called."
                ),
                "cost_spent": None,
                "cost_spent_aud": None,
                "cost_cap_aud": None,
            }
        spent = month["spent"]
        spent_aud = month["spent_aud"]
        rates = month["rates"]
        if rates is not None:
            cap_aud = convert(cap, currency, "AUD", rates)
        base["cost_spent"] = spent
        base["cost_spent_aud"] = spent_aud
        base["cost_cap_aud"] = cap_aud

    if not selected_model:
        return {
            **base,
            "status": "blocked",
            "blocked_reason": (
                f"{name} is connected but no model is set — set a model in Settings > Providers."
            ),
        }

    if (
        selected_pid not in KEY_OPTIONAL_PROVIDERS
        and not local_flag
        and not has_secret(llm_secret_name(uid, selected_pid))
    ):
        return {
            **base,
            "status": "blocked",
            "blocked_reason": (
                f"No API key is stored for {name} — add one in Settings > Providers before chat can use it."
            ),
        }

    if cap is not None and spent is not None and spent >= cap:
        return {
            **base,
            "status": "blocked",
            "blocked_reason": (
                f"The {name} cost cap of {cap:.2f} {currency} for this month has been "
                f"reached ({spent:.2f} {currency} spent), so the provider was not called."
            ),
        }

    if (
        cap is not None
        and spent is not None
        and estimated_cost is not None
        and estimated_cost > 0
        and spent + estimated_cost > cap
    ):
        return {
            **base,
            "status": "blocked",
            "blocked_reason": (
                f"The {name} cost cap of {cap:.2f} {currency} for this month would be "
                f"exceeded ({spent:.2f} spent + {estimated_cost:.4f} estimated {currency}), "
                "so the provider was not called."
            ),
        }

    return {**base, "status": "ok", "blocked_reason": None}


_LITELLM_CUSTOM_PROVIDERS: dict[str, str] = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google-gemini": "gemini",
    "meta": "openai",
    "mistral": "mistral",
    "cohere": "openai",
    "xai": "xai",
    "deepseek": "deepseek",
    "openai-compatible": "openai",
    "ollama": "ollama",
    "lm-studio": "openai",
    "together": "together_ai",
    "groq": "groq",
}


def _normalize_litellm_model(provider: str, model: str) -> str:
    pid = (provider or "").strip().lower()
    cleaned = model.strip()
    if pid == "openrouter" and not cleaned.startswith("openrouter/"):
        return f"openrouter/{cleaned}"
    return cleaned


def build_litellm_routing_kwargs(
    provider: str, model: str, base_url: str | None = None
) -> dict[str, Any]:
    """Build ``model`` + ``custom_llm_provider`` + ``api_base`` kwargs for LiteLLM."""
    pid = (provider or "").strip().lower()
    out: dict[str, Any] = {"model": _normalize_litellm_model(pid, model)}
    custom_prov = _LITELLM_CUSTOM_PROVIDERS.get(pid)
    if custom_prov:
        out["custom_llm_provider"] = custom_prov
    effective_base = (base_url or "").strip()
    if not effective_base:
        spec = get_provider_spec(pid)
        if spec and spec.default_base_url and spec.transport in ("openai_compatible", "ollama"):
            effective_base = spec.default_base_url
    if effective_base:
        out["api_base"] = effective_base
    return out


def _build_messages(
    *,
    messages: list[dict[str, Any]] | None,
    prompt: str | None,
    system_prompt: str | None,
) -> list[dict[str, Any]]:
    built: list[dict[str, Any]] = []
    if system_prompt:
        built.append({"role": "system", "content": system_prompt})
    if messages:
        built.extend(messages)
    elif prompt is not None:
        built.append({"role": "user", "content": prompt})
    return built


def _extract_content(resp: Any) -> str:
    try:
        choices = getattr(resp, "choices", None) or []
        if not choices:
            return ""
        msg = getattr(choices[0], "message", None)
        if msg is not None:
            return str(getattr(msg, "content", "") or "")
        delta = getattr(choices[0], "delta", None)
        if delta is not None:
            return str(getattr(delta, "content", "") or "")
    except Exception:  # noqa: BLE001 — non-standard chunk/response degrades cleanly
        return ""
    return ""


def _extract_finish_reason(resp: Any) -> str | None:
    try:
        choices = getattr(resp, "choices", None) or []
        if not choices:
            return None
        fr = getattr(choices[0], "finish_reason", None)
        return str(fr) if fr else None
    except Exception:  # noqa: BLE001 — non-standard response degrades cleanly
        return None


def _extract_usage(resp: Any) -> dict[str, int]:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return {}
    out: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        val = getattr(usage, key, None) if not isinstance(usage, dict) else usage.get(key)
        if isinstance(val, int):
            out[key] = val
    return out


def _prepare_completion_call(
    db: Session,
    user: Any,
    *,
    task: str,
    messages: list[dict[str, Any]] | None,
    prompt: str | None,
    system_prompt: str | None,
    override_provider: str | None,
    override_model: str | None,
    pii_values: dict[str, str] | None,
    contains_resume: bool = False,
    estimated_cost: float | None = None,
    max_request_cost: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, str], str | None]:
    route = resolve_task_route(
        db,
        user,
        task=task,
        override_provider=override_provider,
        override_model=override_model,
        estimated_cost=estimated_cost,
    )
    if route.get("privacy_locked") or (
        route.get("local_only_privacy_lock")
        and route.get("provider")
        and not route.get("is_local")
    ):
        raise PrivacyLockError(
            route.get("blocked_reason")
            or "Local-Only Privacy Lock is active — remote AI providers are blocked."
        )
    if route["status"] != "ok":
        raise LlmRouterError(route.get("blocked_reason") or "No LLM provider is configured.")

    if (
        max_request_cost is not None
        and estimated_cost is not None
        and estimated_cost > max_request_cost
    ):
        raise LlmRouterError(
            f"Estimated request cost ({estimated_cost:.4f}) exceeds per-request ceiling ({max_request_cost:.4f})."
        )

    if contains_resume and not route["is_local"]:
        consent = route.get("resume_consent")
        if consent is False:
            raise PrivacyLockError(
                f"RESUME_CONSENT_REQUIRED: Sending resume data to cloud provider '{route['provider']}' "
                "is disabled in Settings > Providers."
            )
        if consent is None:
            _log.warning(
                "llm_router.resume_consent_unset provider=%s allowing_legacy=true",
                route["provider"],
            )

    raw_msgs = _build_messages(
        messages=messages, prompt=prompt, system_prompt=system_prompt
    )
    if route["scrub_pii_for_cloud"] and not route["is_local"]:
        effective_pii = dict(pii_values) if pii_values is not None else {}
        if not effective_pii and user is not None:
            for label, attr in (("NAME", "name"), ("EMAIL", "email")):
                val = getattr(user, attr, None)
                if val:
                    effective_pii[label] = str(val)
        outbound_msgs, pii_map = scrub_messages(raw_msgs, extra_values=effective_pii or None)
    else:
        outbound_msgs, pii_map = raw_msgs, {}

    uid = str(user.id)
    pid = str(route["provider"])
    api_key = get_secret(llm_secret_name(uid, pid))
    return route, outbound_msgs, pii_map, api_key


def complete(
    db: Session,
    user: Any,
    *,
    task: str = "assistant",
    messages: list[dict[str, Any]] | None = None,
    prompt: str | None = None,
    system_prompt: str | None = None,
    override_provider: str | None = None,
    override_model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    timeout: float | None = 60.0,
    contains_resume: bool = False,
    estimated_cost: float | None = None,
    max_request_cost: float | None = None,
    pii_values: dict[str, str] | None = None,
    litellm_fn: Any = None,
) -> dict[str, Any]:
    """Execute one completion via LiteLLM with privacy lock, PII scrub, and cost tracking."""
    route, outbound_msgs, pii_map, api_key = _prepare_completion_call(
        db,
        user,
        task=task,
        messages=messages,
        prompt=prompt,
        system_prompt=system_prompt,
        override_provider=override_provider,
        override_model=override_model,
        pii_values=pii_values,
        contains_resume=contains_resume,
        estimated_cost=estimated_cost,
        max_request_cost=max_request_cost,
    )

    pid = str(route["provider"])
    model = str(route["model"])
    litellm_mod = None
    if litellm_fn is None:
        import litellm as _litellm  # type: ignore[import-untyped]

        _litellm.suppress_debug_info = True
        litellm_mod = _litellm
        call_fn = _litellm.completion
    else:
        call_fn = litellm_fn

    kwargs: dict[str, Any] = {
        **build_litellm_routing_kwargs(pid, model, route.get("base_url")),
        "messages": outbound_msgs,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    if route.get("reasoning_effort"):
        kwargs["reasoning_effort"] = route["reasoning_effort"]
    if api_key and (not route["is_local"] or pid not in KEY_OPTIONAL_PROVIDERS):
        kwargs["api_key"] = api_key
    if pid == "google-gemini" and not kwargs.get("api_base") and is_vertex_api_key(api_key):
        kwargs["api_base"] = VERTEX_EXPRESS_BASE_URL

    with scrubbing_secret(api_key):
        try:
            resp = call_fn(**kwargs)
        except Exception as exc:  # noqa: BLE001 — upstream LiteLLM failure scrubbed and wrapped
            final_exc: Exception | None = exc
            if pid == "google-gemini":
                next_bases: list[str] = []
                if not kwargs.get("api_base") and is_gemini_api_blocked_error(None, str(exc)):
                    next_bases.append(VERTEX_EXPRESS_BASE_URL)
                global_base = extract_vertex_global_base(str(exc))
                if global_base and kwargs.get("api_base") != global_base:
                    next_bases.append(global_base)
                for candidate_base in next_bases:
                    kwargs["api_base"] = candidate_base
                    try:
                        resp = call_fn(**kwargs)
                        final_exc = None
                        if "locations/global" in candidate_base:
                            get_state_store().set(f"llm:vertex_global_base:{user.id}", candidate_base, ttl_seconds=86400)
                        break
                    except Exception as retry_exc:  # noqa: BLE001
                        final_exc = retry_exc
                        retry_global = extract_vertex_global_base(str(retry_exc))
                        if retry_global and retry_global not in next_bases:
                            next_bases.append(retry_global)
            if final_exc is not None:
                safe_err = redact_text(f"{type(final_exc).__name__}: {final_exc}")
                if api_key:
                    safe_err = safe_err.replace(api_key, "[REDACTED:secret]")
                raise LlmRouterError(f"LLM provider {pid} failed: {safe_err}") from None

    raw_content = _extract_content(resp)
    with scrubbing_secret(api_key):
        safe_content = redact_text(raw_content)
        if api_key:
            safe_content = safe_content.replace(api_key, "[REDACTED:secret]")
    restored = restore_pii(safe_content, pii_map) if pii_map else safe_content
    usage = _extract_usage(resp)
    cost_usd = 0.0
    if litellm_mod is not None and hasattr(litellm_mod, "completion_cost"):
        try:
            cost_usd = float(litellm_mod.completion_cost(completion_response=resp) or 0.0)
        except Exception as exc:  # noqa: BLE001 — unpriced models fall back to conservative token estimate
            _log.debug(
                "llm_router.completion_cost_unavailable provider=%s model=%s err=%s",
                pid,
                model,
                type(exc).__name__,
            )
            cost_usd = 0.0
    if cost_usd <= 0.0 and not route["is_local"]:
        est = _estimate_fallback_cost_usd(usage)
        if est > 0.0:
            _log.debug(
                "llm_router.completion_cost_estimated provider=%s model=%s cost_usd=%.6f",
                pid,
                model,
                est,
            )
            cost_usd = est

    return {
        "content": restored,
        "provider": pid,
        "model": model,
        "costUsd": round(cost_usd, 6),
        "usage": usage,
        "finishReason": _extract_finish_reason(resp),
        "scrubbed": bool(pii_map),
    }


def stream_completion(
    db: Session,
    user: Any,
    *,
    task: str = "assistant",
    messages: list[dict[str, Any]] | None = None,
    prompt: str | None = None,
    system_prompt: str | None = None,
    override_provider: str | None = None,
    override_model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    timeout: float | None = 60.0,
    contains_resume: bool = False,
    estimated_cost: float | None = None,
    max_request_cost: float | None = None,
    pii_values: dict[str, str] | None = None,
    litellm_fn: Any = None,
) -> Iterator[dict[str, Any]]:
    """Stream SSE-ready delta events followed by a final ``done`` event."""
    route, outbound_msgs, pii_map, api_key = _prepare_completion_call(
        db,
        user,
        task=task,
        messages=messages,
        prompt=prompt,
        system_prompt=system_prompt,
        override_provider=override_provider,
        override_model=override_model,
        pii_values=pii_values,
        contains_resume=contains_resume,
        estimated_cost=estimated_cost,
        max_request_cost=max_request_cost,
    )

    pid = str(route["provider"])
    model = str(route["model"])
    if litellm_fn is None:
        import litellm as _litellm

        _litellm.suppress_debug_info = True
        call_fn = _litellm.completion
    else:
        call_fn = litellm_fn

    kwargs: dict[str, Any] = {
        **build_litellm_routing_kwargs(pid, model, route.get("base_url")),
        "messages": outbound_msgs,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    if route.get("reasoning_effort"):
        kwargs["reasoning_effort"] = route["reasoning_effort"]
    if api_key and (not route["is_local"] or pid not in KEY_OPTIONAL_PROVIDERS):
        kwargs["api_key"] = api_key
    if pid == "google-gemini" and not kwargs.get("api_base") and is_vertex_api_key(api_key):
        kwargs["api_base"] = VERTEX_EXPRESS_BASE_URL

    full_parts: list[str] = []
    pending_pii = ""
    with scrubbing_secret(api_key):
        try:
            try:
                stream = call_fn(**kwargs)
            except Exception as init_exc:
                stream = None
                if pid == "google-gemini":
                    next_bases = []
                    if not kwargs.get("api_base") and is_gemini_api_blocked_error(None, str(init_exc)):
                        next_bases.append(VERTEX_EXPRESS_BASE_URL)
                    global_base = extract_vertex_global_base(str(init_exc))
                    if global_base and kwargs.get("api_base") != global_base:
                        next_bases.append(global_base)
                    last_exc: Exception = init_exc
                    for candidate_base in next_bases:
                        kwargs["api_base"] = candidate_base
                        try:
                            stream = call_fn(**kwargs)
                            if "locations/global" in candidate_base:
                                get_state_store().set(f"llm:vertex_global_base:{user.id}", candidate_base, ttl_seconds=86400)
                            break
                        except Exception as retry_exc:  # noqa: BLE001
                            last_exc = retry_exc
                            retry_global = extract_vertex_global_base(str(retry_exc))
                            if retry_global and retry_global not in next_bases:
                                next_bases.append(retry_global)
                    if stream is None:
                        raise last_exc from None
                else:
                    raise
            for chunk in stream:
                piece = _extract_content(chunk)
                if piece:
                    safe_piece = redact_text(piece)
                    if api_key:
                        safe_piece = safe_piece.replace(api_key, "[REDACTED:secret]")
                    full_parts.append(safe_piece)
                    if not pii_map:
                        yield {"type": "delta", "content": safe_piece}
                        continue
                    pending_pii += safe_piece
                    last_lt = pending_pii.rfind("<")
                    if last_lt != -1 and ">" not in pending_pii[last_lt:]:
                        emit_part = pending_pii[:last_lt]
                        pending_pii = pending_pii[last_lt:]
                    else:
                        emit_part = pending_pii
                        pending_pii = ""
                    if emit_part:
                        yield {"type": "delta", "content": restore_pii(emit_part, pii_map)}
            if pending_pii:
                yield {"type": "delta", "content": restore_pii(pending_pii, pii_map)}
                pending_pii = ""
        except Exception as exc:  # noqa: BLE001 — upstream LiteLLM stream failure scrubbed and wrapped
            safe_err = redact_text(f"{type(exc).__name__}: {exc}")
            if api_key:
                safe_err = safe_err.replace(api_key, "[REDACTED:secret]")
            raise LlmRouterError(f"LLM provider {pid} stream failed: {safe_err}") from None

        full_text = redact_text("".join(full_parts))
        if api_key:
            full_text = full_text.replace(api_key, "[REDACTED:secret]")
    yield {
        "type": "done",
        "content": restore_pii(full_text, pii_map) if pii_map else full_text,
        "provider": pid,
        "model": model,
        "scrubbed": bool(pii_map),
    }

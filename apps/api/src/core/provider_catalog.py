"""LLM provider catalog (spec §6) — core-owned, not plugin-owned.

Moved here from ``routers/settings.py`` (2026-12-01, plugin-architecture
work, spec §17): the agent runner needs the catalog, and importing it
from the settings *router* was a direct cross-plugin dependency
(agent plugin -> settings plugin). The catalog is a code constant; the
per-user connection state lives in ``ConfigEntry`` rows
(``plugin_id="provider:<id>"``, key ``"security"``) managed by the
settings router. ``routers/settings.py`` re-exports these names so
existing imports keep working.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# LLM provider catalog (spec §6): 14 entries. The catalog is a code
# constant, so it survives any database reset.
PROVIDER_CATALOG: list[tuple[str, str]] = [
    ("openai", "OpenAI"), ("anthropic", "Anthropic"), ("google-gemini", "Google Gemini"),
    ("meta", "Meta"), ("mistral", "Mistral"), ("cohere", "Cohere"), ("xai", "xAI"),
    ("deepseek", "DeepSeek"), ("openai-compatible", "OpenAI-compatible (custom)"),
    ("ollama", "Ollama"), ("lm-studio", "LM Studio"), ("together", "Together"),
    ("groq", "Groq"), ("openrouter", "OpenRouter"),
]
PROVIDERS = [pid for pid, _ in PROVIDER_CATALOG]
PROVIDER_NAMES = dict(PROVIDER_CATALOG)
# Local providers that run without an API key (a key may still be
# stored for them, but chat does not require one).
KEY_OPTIONAL_PROVIDERS = frozenset({"ollama", "lm-studio"})


@dataclass(frozen=True)
class ProviderSpec:
    """Declarative transport and discovery specification for an LLM provider."""

    id: str
    name: str
    transport: str  # 'openai_compatible' | 'anthropic' | 'gemini' | 'ollama'
    default_base_url: str
    is_local: bool = False
    allow_local: bool = False
    models_path: str = "/models"
    default_model: str = ""
    headers: dict[str, str] = field(default_factory=dict)


PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "openai": ProviderSpec(
        id="openai",
        name="OpenAI",
        transport="openai_compatible",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
    ),
    "anthropic": ProviderSpec(
        id="anthropic",
        name="Anthropic",
        transport="anthropic",
        default_base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-4-5",
    ),
    "google-gemini": ProviderSpec(
        id="google-gemini",
        name="Google Gemini",
        transport="gemini",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        default_model="gemini-2.5-flash",
    ),
    "meta": ProviderSpec(
        id="meta",
        name="Meta",
        transport="openai_compatible",
        default_base_url="https://api.llama.com/compat/v1",
        default_model="llama-4-maverick",
    ),
    "mistral": ProviderSpec(
        id="mistral",
        name="Mistral",
        transport="openai_compatible",
        default_base_url="https://api.mistral.ai/v1",
        default_model="mistral-large-latest",
    ),
    "cohere": ProviderSpec(
        id="cohere",
        name="Cohere",
        transport="openai_compatible",
        default_base_url="https://api.cohere.com/compatibility/v1",
        default_model="command-r-plus",
    ),
    "xai": ProviderSpec(
        id="xai",
        name="xAI",
        transport="openai_compatible",
        default_base_url="https://api.x.ai/v1",
        default_model="grok-4",
    ),
    "deepseek": ProviderSpec(
        id="deepseek",
        name="DeepSeek",
        transport="openai_compatible",
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
    ),
    "openai-compatible": ProviderSpec(
        id="openai-compatible",
        name="OpenAI-compatible (custom)",
        transport="openai_compatible",
        default_base_url="",
        is_local=False,
        allow_local=True,
        default_model="",
    ),
    "ollama": ProviderSpec(
        id="ollama",
        name="Ollama",
        transport="ollama",
        default_base_url="http://localhost:11434",
        is_local=True,
        allow_local=True,
        models_path="/api/tags",
        default_model="llama3.1",
    ),
    "lm-studio": ProviderSpec(
        id="lm-studio",
        name="LM Studio",
        transport="openai_compatible",
        default_base_url="http://localhost:1234/v1",
        is_local=True,
        allow_local=True,
        models_path="/models",
        default_model="",
    ),
    "together": ProviderSpec(
        id="together",
        name="Together",
        transport="openai_compatible",
        default_base_url="https://api.together.xyz/v1",
        default_model="meta-llama/Llama-3.3-70B-Instruct-Turbo",
    ),
    "groq": ProviderSpec(
        id="groq",
        name="Groq",
        transport="openai_compatible",
        default_base_url="https://api.groq.com/openai/v1",
        default_model="llama-3.3-70b-versatile",
    ),
    "openrouter": ProviderSpec(
        id="openrouter",
        name="OpenRouter",
        transport="openai_compatible",
        default_base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-4o",
        headers={
            "HTTP-Referer": "http://localhost:8000",
            "X-Title": "Career Intelligence OS",
        },
    ),
}


def get_provider_spec(provider_id: str) -> ProviderSpec | None:
    """Return the declarative ProviderSpec for ``provider_id``, or None."""
    if not provider_id:
        return None
    return PROVIDER_SPECS.get(provider_id.strip().lower())

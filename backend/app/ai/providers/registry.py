"""Build primary and fallback provider configs from environment variables."""

import os
from typing import Any

import httpx

from app.ai.config import get_ai_settings
from app.ai.providers.base import ProviderConfig, capabilities_for
from app.core.config import Settings, settings as app_settings

PROVIDER_DEFAULTS: dict[str, dict[str, Any]] = {
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "key_envs": ("OPENROUTER_API_KEY",),
        "default_model": "openai/gpt-oss-120b",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "key_envs": ("OPENAI_API_KEY",),
        "default_model": "gpt-4.1",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_envs": ("GROQ_API_KEY", "LLM_API_KEY"),
        "default_model": "openai/gpt-oss-20b",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_envs": ("GEMINI_API_KEY",),
        "default_model": "",
    },
}


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _float(name: str, default: float, minimum: float | None = None) -> float:
    try:
        value = float(_env(name) or default)
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    return value


def _int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        value = int(_env(name) or default)
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _first(*values: str) -> str:
    for value in values:
        if value:
            return value
    return ""


def _key_for(provider: str, *, explicit: str = "") -> str:
    defaults = PROVIDER_DEFAULTS.get(provider, {})
    env_names = tuple(defaults.get("key_envs", ())) + (f"{provider.upper()}_API_KEY",)
    values = [explicit] + [_env(name) for name in env_names]
    if provider in {"openrouter", "groq", "compat"}:
        values.append(_env("LLM_API_KEY"))
    return _first(*values)


def _base_url_for(provider: str, *, explicit: str = "", default: str = "") -> str:
    defaults = PROVIDER_DEFAULTS.get(provider, {})
    provider_env = _env(f"{provider.upper()}_BASE_URL")
    fallback = explicit or provider_env or (default or defaults.get("base_url", ""))
    if not fallback and provider in {"compat", "custom"}:
        fallback = _env("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    return fallback.rstrip("/")


def _reasoning_effort(provider: str, model: str, env_name: str) -> str | None:
    effort = _env(env_name).lower()
    if effort not in {"low", "medium", "high"}:
        return None
    if not capabilities_for(provider, model).reasoning_effort:
        return None
    return effort


def _build(
    provider: str,
    *,
    model_env: str,
    key_env: str = "",
    base_url_env: str = "",
    timeout_env: str,
    retries_env: str,
    reasoning_env: str,
    style_env: str,
    default_style: str = "chat_completions",
    api_key_override: str | None = None,
) -> ProviderConfig:
    provider = provider.strip().lower()
    key = api_key_override if api_key_override is not None else _key_for(provider, explicit=_env(key_env))
    defaults = PROVIDER_DEFAULTS.get(provider, {})
    model = _env(model_env) or str(defaults.get("default_model", ""))
    base_url = _base_url_for(provider, explicit=_env(base_url_env) if base_url_env else "")
    if not base_url and provider == "compat":
        base_url = _env("LLM_BASE_URL").rstrip("/")
    effort = _reasoning_effort(provider, model, reasoning_env)
    return ProviderConfig(
        name=provider,
        model=model,
        api_key=key or None,
        base_url=base_url,
        api_style=_env(style_env).lower() or default_style,
        timeout_seconds=_float(timeout_env, 60.0, 1.0),
        max_retries=_int(retries_env, 2, 0, 10),
        retry_backoff_seconds=_float("LLM_RETRY_BACKOFF_SECONDS", 0.5, 0.0),
        retry_jitter_seconds=_float("LLM_RETRY_JITTER_SECONDS", 0.25, 0.0),
        retry_after_cap_seconds=_float("LLM_RETRY_AFTER_CAP_SECONDS", 30.0, 0.0),
        reasoning_effort=effort,
    )


def resolve_primary_config(settings: Settings | None = None) -> ProviderConfig | None:
    """Return the configured primary provider, or None when legacy profiles should be used."""
    provider = _env("LLM_PROVIDER").lower()
    if not provider:
        return None
    explicit_key = ""
    if settings is not None and provider in {"openrouter", "compat"}:
        explicit_key = getattr(settings, "llm_api_key", None) or ""
    return _build(
        provider,
        model_env="LLM_MODEL",
        key_env=f"LLM_PROVIDER_API_KEY",
        base_url_env="LLM_BASE_URL" if provider in {"compat", "custom"} else "",
        timeout_env="LLM_TIMEOUT_SECONDS",
        retries_env="LLM_MAX_RETRIES",
        reasoning_env="LLM_REASONING_EFFORT",
        style_env="LLM_API_STYLE",
        api_key_override=_first(explicit_key, "") or None,
    )


def resolve_fallback_config() -> ProviderConfig | None:
    """Return the independent fallback provider when explicitly configured."""
    provider = _env("FALLBACK_LLM_PROVIDER").lower()
    if not provider:
        return None
    config = _build(
        provider,
        model_env="FALLBACK_LLM_MODEL",
        key_env="FALLBACK_LLM_API_KEY",
        base_url_env="FALLBACK_LLM_BASE_URL",
        timeout_env="FALLBACK_LLM_TIMEOUT_SECONDS",
        retries_env="FALLBACK_LLM_MAX_RETRIES",
        reasoning_env="FALLBACK_LLM_REASONING_EFFORT",
        style_env="FALLBACK_LLM_API_STYLE",
    )
    if not _env("FALLBACK_LLM_MAX_RETRIES"):
        config = ProviderConfig(
            **{**config.__dict__, "max_retries": _int("LLM_MAX_RETRIES", 2, 0, 10)}
        )
    return config


def resolve_legacy_config(settings: Settings | None = None) -> ProviderConfig | None:
    """Adapt the existing LLM_API_KEY/LLM_BASE_URL/LLM_MODEL variables to a provider config."""
    current = settings or app_settings
    api_key = getattr(current, "llm_api_key", None)
    if not api_key or not current.llm_model:
        return None
    host = httpx.URL(current.llm_base_url).host if current.llm_base_url else ""
    if host == "api.groq.com":
        name = "groq"
    elif host == "openrouter.ai":
        name = "openrouter"
    elif host == "api.openai.com":
        name = "openai"
    elif "googleapis.com" in host:
        name = "gemini"
    else:
        name = "compat"
    effort = _env("LLM_REASONING_EFFORT").lower() or None
    if effort not in {"low", "medium", "high"} or not capabilities_for(name, current.llm_model).reasoning_effort:
        effort = None
    return ProviderConfig(
        name=name,
        model=current.llm_model,
        api_key=api_key,
        base_url=current.llm_base_url.rstrip("/"),
        api_style=current.llm_api_style,
        timeout_seconds=current.llm_timeout_seconds,
        max_retries=_int("LLM_MAX_RETRIES", 2, 0, 10),
        retry_backoff_seconds=_float("LLM_RETRY_BACKOFF_SECONDS", 0.5, 0.0),
        retry_jitter_seconds=_float("LLM_RETRY_JITTER_SECONDS", 0.25, 0.0),
        retry_after_cap_seconds=_float("LLM_RETRY_AFTER_CAP_SECONDS", 30.0, 0.0),
        reasoning_effort=effort,
    )


def provider_catalog() -> dict[str, Any]:
    """Describe provider selection without exposing any secret values."""
    ai = get_ai_settings()
    return {
        "configured_primary": (_env("LLM_PROVIDER") or "legacy").lower(),
        "configured_fallback": (_env("FALLBACK_LLM_PROVIDER") or None),
        "observability": {
            "langsmith_enabled": bool(ai.observability.langsmith_tracing and ai.observability.langsmith_api_key),
            "langsmith_project": ai.observability.langsmith_project,
        },
    }


__all__ = [
    "PROVIDER_DEFAULTS",
    "provider_catalog",
    "resolve_fallback_config",
    "resolve_legacy_config",
    "resolve_primary_config",
]

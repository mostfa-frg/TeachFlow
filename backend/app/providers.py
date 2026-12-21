"""Server-side provider selection for live TeachFlow workflows."""
import os
import time
from dataclasses import replace
from itertools import count
from math import ceil

import httpx
from pydantic import ValidationError

from app.ai.providers import (
    LLMConfigurationError,
    LLMError,
    LLMResponseError,
    LLMService,
    ProviderConfig,
    resolve_primary_config,
)
from app.core.config import Settings, settings
from app.services import (
    BatchOutputError,
    GeneratorNotConfigured,
    InvalidRoadmap,
    OpenAICompatibleRoadmapGenerator,
    TruncatedOutput,
    provider_bad_request,
)


def configured_profiles(primary=settings):
    profiles = {}
    provider_name = os.getenv("LLM_PROVIDER", "").strip().lower()
    resolved = resolve_primary_config(primary) if provider_name else None
    if resolved and resolved.configured:
        profiles["primary"] = replace(
            primary,
            llm_api_key=resolved.api_key,
            llm_model=resolved.model,
            llm_base_url=resolved.base_url,
            llm_api_style=resolved.api_style,
            llm_timeout_seconds=resolved.timeout_seconds,
            llm_reasoning_effort=resolved.reasoning_effort,
        )
    elif not provider_name and primary.llm_api_key and primary.llm_model:
        profiles["primary"] = primary
    for name, prefix, url, default_model in (
        ("gemini", "GEMINI", "https://generativelanguage.googleapis.com/v1beta/openai", ""),
        ("openrouter", "OPENROUTER", "https://openrouter.ai/api/v1", "openrouter/free"),
    ):
        key = os.getenv(prefix + "_API_KEY")
        model = os.getenv(prefix + "_MODEL") or default_model
        if key and model:
            existing = profiles.get("primary")
            if (name == "openrouter" and existing is not None
                    and existing.llm_api_key == key and existing.llm_base_url == url):
                continue
            profiles[name] = replace(primary, llm_api_key=key, llm_model=model,
                                     llm_base_url=url, llm_api_style="chat_completions")
    return profiles


PROVIDER_ERRORS = (httpx.HTTPError, InvalidRoadmap, ValidationError)


def can_fall_back(error):
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status == 400:
            return provider_bad_request(error.response) != "unknown"
        return status in {401, 408, 413, 429} or status >= 500
    return isinstance(error, (httpx.TransportError, InvalidRoadmap, ValidationError))


class SharedGenerator(OpenAICompatibleRoadmapGenerator):
    """Rotate per completion, so an interrupted roadmap retries only its current batch."""

    def __init__(self, profiles):
        super().__init__(next(iter(profiles.values()), settings))
        self.clients = {key: OpenAICompatibleRoadmapGenerator(cfg) for key, cfg in profiles.items()}
        self.sequence = count()
        self.cooldowns = {}

    async def generate_structured(self, context, schema, instructions):
        if not self.clients:
            return await super().generate_structured(context, schema, instructions)
        names = list(self.clients)
        start = next(self.sequence) % len(names)
        last_error = None
        for name in names[start:] + names[:start]:
            if self.cooldowns.get(name, 0) > time.monotonic():
                continue
            try:
                return await self.clients[name].generate_structured(context, schema, instructions)
            except PROVIDER_ERRORS as exc:
                if not can_fall_back(exc):
                    raise
                if isinstance(exc,httpx.HTTPStatusError) and exc.response.status_code == 429:
                    wait = exc.response.headers.get("Retry-After", "")
                    if wait.isascii() and wait.isdigit() and len(wait) <= 9:
                        self.cooldowns[name] = time.monotonic() + int(wait)
                last_error = exc
        if last_error:
            raise last_error
        remaining = min(self.cooldowns[name] for name in names) - time.monotonic()
        httpx.Response(429, headers={"Retry-After": str(max(1, ceil(remaining)))},
                       request=httpx.Request("POST", "https://providers.invalid")).raise_for_status()


def _settings_for(config: ProviderConfig | None) -> Settings:
    if config is None:
        return replace(
            settings,
            llm_api_key=None,
            llm_model=os.getenv("LLM_MODEL", "openai/gpt-oss-120b"),
            llm_base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"),
            llm_api_style=os.getenv("LLM_API_STYLE", "chat_completions").strip().lower(),
        )
    return Settings(
        llm_api_key=config.api_key,
        llm_model=config.model,
        llm_base_url=config.base_url,
        llm_api_style=config.api_style,
        llm_timeout_seconds=config.timeout_seconds,
        llm_provider=config.name,
        llm_reasoning_effort=config.reasoning_effort,
        llm_max_retries=config.max_retries,
        roadmap_batch_bytes=settings.roadmap_batch_bytes,
    )


def _synthetic_http_error(error: LLMError) -> httpx.HTTPStatusError:
    status = error.status
    if status is None:
        status = {
            "rate_limit": 429,
            "timeout": 408,
            "server": 503,
            "connection": 502,
            "authentication": 401,
            "invalid_request": 400,
        }.get(error.category, 502)
    headers = {"Retry-After": str(int(error.retry_after))} if error.retry_after else {}
    request = httpx.Request("POST", "https://providers.teachflow.invalid/chat/completions")
    response = httpx.Response(status, headers=headers, request=request)
    return httpx.HTTPStatusError(error.message, request=request, response=response)


class FallbackGenerator(OpenAICompatibleRoadmapGenerator):
    """Primary -> fallback provider pipeline with normalized retries and usage tracking."""

    def __init__(
        self,
        primary: ProviderConfig | None = None,
        fallback: ProviderConfig | None = None,
        service: LLMService | None = None,
    ) -> None:
        self.service = service or LLMService(primary, fallback)
        super().__init__(_settings_for(self.service.primary_config))
        self.clients = {"primary": self}

    async def generate_structured(self, context, schema, instructions):
        self.last_tokens = None
        try:
            result = await self.service.generate_structured(context, schema, instructions)
        except LLMConfigurationError as exc:
            raise GeneratorNotConfigured(str(exc)) from exc
        except LLMResponseError as exc:
            if exc.kind == "truncated":
                raise TruncatedOutput(exc.message) from exc
            raise BatchOutputError(exc.message) from exc
        except LLMError as exc:
            self.last_tokens = self.service.last_tokens
            cause = exc.cause
            if isinstance(cause, httpx.HTTPError):
                raise cause from exc
            raise _synthetic_http_error(exc) from exc
        self.last_tokens = self.service.last_tokens
        return result


def build_default_generator():
    """New explicit provider pipeline when LLM_PROVIDER is set, legacy sharing otherwise."""
    if os.getenv("LLM_PROVIDER", "").strip():
        return FallbackGenerator()
    return SharedGenerator(configured_profiles())

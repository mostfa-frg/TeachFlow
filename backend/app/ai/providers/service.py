"""Ordered primary -> fallback LLM service with capability checks and usage telemetry."""

import asyncio
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Any, Callable

from app.ai.providers.base import (
    LLMCapabilityError,
    LLMCompletion,
    LLMConfigurationError,
    LLMError,
    LLMTimeoutError,
    LLMUsage,
    ProviderCapabilities,
    ProviderConfig,
    StructuredProvider,
    ToolSpec,
    capabilities_for,
    is_transient,
)
from app.ai.providers.openai_compat import OpenAICompatibleProvider
from app.ai.providers.registry import (
    resolve_fallback_config,
    resolve_legacy_config,
    resolve_primary_config,
)

logger = logging.getLogger("teachflow.ai")


def _env_float(name: str, default: float, minimum: float | None = None) -> float:
    try:
        value = float(os.getenv(name, "").strip() or default)
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    return value


def _env_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _estimate_chars(value: Any, *, depth: int = 0) -> int:
    if depth > 8:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return len(str(value))
    if isinstance(value, dict):
        return sum(len(str(key)) + _estimate_chars(item, depth=depth + 1) for key, item in value.items())
    if isinstance(value, (list, tuple, set)):
        return sum(_estimate_chars(item, depth=depth + 1) for item in value)
    return len(str(value))


def estimate_tokens(value: Any) -> int:
    return max(1, int(_estimate_chars(value) / 4) + 16)


def missing_capabilities(
    config: ProviderConfig | None,
    required: dict[str, bool] | None,
    estimated_tokens: int | None = None,
) -> list[str]:
    if config is None:
        return ["provider_unconfigured"]
    caps = config.capabilities
    missing: list[str] = []
    for name, needed in (required or {}).items():
        if needed and not getattr(caps, name, False):
            missing.append(name)
    if estimated_tokens is not None and caps.max_context_tokens:
        if estimated_tokens > caps.max_context_tokens:
            missing.append(f"context_length:{estimated_tokens}>{caps.max_context_tokens}")
    return missing


@dataclass(frozen=True)
class LLMCallRecord:
    operation: str
    ok: bool
    provider: str
    model: str
    role: str
    fallback_used: bool
    attempts: int
    latency_ms: int
    category: str | None = None
    status: int | None = None
    usage: dict[str, Any] | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "ok": self.ok,
            "provider": self.provider,
            "model": self.model,
            "role": self.role,
            "fallback_used": self.fallback_used,
            "attempts": self.attempts,
            "latency_ms": self.latency_ms,
            "category": self.category,
            "status": self.status,
            "usage": self.usage,
            "error": self.error,
        }


class LLMService:
    """Calls the primary provider, falling back only for transient failures.

    Fallback is never used for invalid requests, authentication errors, schema
    failures or any non-retryable error, and generation calls have no side
    effects so a retry cannot duplicate instructor-visible writes. Before any
    fallback the required capabilities (structured output, tool calling,
    context length) are verified; incompatible fallbacks produce a controlled
    ``LLMCapabilityError`` instead of a silently degraded result.
    """

    def __init__(
        self,
        primary: ProviderConfig | None = None,
        fallback: ProviderConfig | None = None,
        *,
        primary_provider: StructuredProvider | None = None,
        fallback_provider: StructuredProvider | None = None,
        history_size: int = 100,
        outage_threshold: int | None = None,
        outage_cooldown_seconds: float | None = None,
        max_concurrency: int | None = None,
    ) -> None:
        self.primary_config = primary if primary is not None else self._resolve_primary()
        if fallback is not None:
            fallback_config = fallback
        elif primary is not None:
            fallback_config = None
        else:
            fallback_config = resolve_fallback_config()
        if fallback_config is not None:
            if not fallback_config.configured:
                fallback_config = None
            elif self.primary_config is not None and self._same_provider(self.primary_config, fallback_config):
                fallback_config = None
        self.fallback_config = fallback_config
        self._injected_primary = primary_provider is not None
        self.primary_provider: StructuredProvider | None = (
            primary_provider
            if primary_provider is not None
            else OpenAICompatibleProvider(self.primary_config) if self.primary_config else None
        )
        self.fallback_provider: StructuredProvider | None = (
            fallback_provider
            if fallback_provider is not None
            else OpenAICompatibleProvider(self.fallback_config) if self.fallback_config else None
        )
        self.history: deque[LLMCallRecord] = deque(maxlen=history_size)
        self.last_usage: LLMUsage | None = None
        self.last_tokens: int | None = None
        self.last_fallback_used: bool = False
        self.last_provider: str | None = None
        self.last_model: str | None = None
        self.last_error: LLMError | None = None
        self.last_complexity: str = "standard"
        self.last_retry_events: list[dict[str, Any]] = []

        # Outage circuit breaker for the primary provider.
        self.outage_threshold = max(
            1, int(outage_threshold if outage_threshold is not None else _env_int("LLM_OUTAGE_THRESHOLD", 3, 1, 100))
        )
        self.outage_cooldown_seconds = max(
            0.0,
            float(
                outage_cooldown_seconds
                if outage_cooldown_seconds is not None
                else _env_float("LLM_OUTAGE_COOLDOWN_SECONDS", 30.0, 0.0)
            ),
        )
        self._primary_failure_count = 0
        self._primary_open_until = 0.0
        self.outage_events: deque[dict[str, Any]] = deque(maxlen=50)

        # Concurrency limit shared across requests (threading semaphore so the
        # service can be reused across event loops).
        concurrency = max_concurrency if max_concurrency is not None else _env_int("LLM_MAX_CONCURRENCY", 4, 1, 64)
        self.max_concurrency = max(1, int(concurrency))
        self.concurrency_timeout_seconds = _env_float("LLM_CONCURRENCY_TIMEOUT_SECONDS", 60.0, 0.1)
        self._semaphore = threading.BoundedSemaphore(self.max_concurrency)

        # Optional cheaper model for simple tasks.
        self.simple_config: ProviderConfig | None = None
        simple_model = os.getenv("LLM_SIMPLE_MODEL", "").strip()
        if simple_model and self.primary_config and simple_model != self.primary_config.model:
            caps = capabilities_for(self.primary_config.name, simple_model)
            self.simple_config = replace(
                self.primary_config,
                model=simple_model,
                capabilities=caps,
                reasoning_effort=self.primary_config.reasoning_effort if caps.reasoning_effort else None,
            )
        self._derived_providers: dict[tuple[str, str, str], StructuredProvider] = {}

    # -- construction -------------------------------------------------------
    def _resolve_primary(self) -> ProviderConfig | None:
        return resolve_primary_config() or resolve_legacy_config()

    @staticmethod
    def _same_provider(a: ProviderConfig, b: ProviderConfig) -> bool:
        return (a.name, a.base_url, a.model) == (b.name, b.base_url, b.model)

    @classmethod
    def from_env(cls) -> "LLMService":
        return cls()

    # -- properties ---------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self.primary_config and self.primary_config.configured)

    @property
    def model(self) -> str:
        return self.primary_config.model if self.primary_config else ""

    @property
    def provider_name(self) -> str:
        return self.primary_config.name if self.primary_config else ""

    @property
    def circuit_open(self) -> bool:
        return bool(self._primary_open_until and time.monotonic() < self._primary_open_until)

    # -- public API ---------------------------------------------------------
    async def generate_structured(
        self,
        context: Any,
        schema: type,
        instructions: str,
        *,
        complexity: str = "standard",
    ):
        return await self._run(
            "generate_structured",
            lambda provider: provider.generate_structured(context, schema, instructions),
            required={"structured_output": True},
            estimated_tokens=estimate_tokens({"context": context, "instructions": instructions}),
            complexity=complexity,
        )

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[ToolSpec] | None = None,
        response_schema: type | None = None,
        context: Any = None,
        instructions: str | None = None,
        complexity: str = "standard",
    ) -> LLMCompletion:
        required: dict[str, bool] = {}
        if tools:
            required["tool_calling"] = True
        if response_schema is not None:
            required["structured_output"] = True
        return await self._run(
            "complete",
            lambda provider: provider.complete(
                messages,
                tools=tools,
                response_schema=response_schema,
                context=context,
                instructions=instructions,
            ),
            required=required,
            estimated_tokens=estimate_tokens(
                {"messages": messages, "context": context, "instructions": instructions}
            ),
            complexity=complexity,
        )

    def status(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "primary": self.primary_config.safe_dict() if self.primary_config else None,
            "fallback": self.fallback_config.safe_dict() if self.fallback_config else None,
            "last": {
                "provider": self.last_provider,
                "model": self.last_model,
                "tokens": self.last_tokens,
                "fallback_used": self.last_fallback_used,
                "complexity": self.last_complexity,
                "usage": self.last_usage.as_dict() if self.last_usage else None,
                "error": self.last_error.as_dict() if self.last_error else None,
                "retry_events": list(self.last_retry_events),
            },
            "recent_calls": [record.as_dict() for record in list(self.history)[-10:]],
            "outage": {
                "primary_failures": self._primary_failure_count,
                "circuit_open": self.circuit_open,
                "threshold": self.outage_threshold,
                "cooldown_seconds": self.outage_cooldown_seconds,
                "events": list(self.outage_events)[-5:],
            },
            "concurrency": {
                "max_concurrency": self.max_concurrency,
                "timeout_seconds": self.concurrency_timeout_seconds,
            },
            "model_selection": {
                "simple_model": self.simple_config.model if self.simple_config else None,
                "available_complexities": ["standard", "simple"] if self.simple_config else ["standard"],
            },
        }

    # -- internals ----------------------------------------------------------
    def _unconfigured_message(self) -> str:
        if self.primary_config:
            return (
                f"{self.primary_config.name or 'LLM'} provider is not configured. "
                "Set the provider API key and model in .env "
                "(for OpenRouter: OPENROUTER_API_KEY, LLM_MODEL, LLM_PROVIDER=openrouter)."
            )
        return (
            "AI unavailable: configure LLM_PROVIDER, LLM_MODEL and the provider API key "
            "(for example OPENROUTER_API_KEY), or legacy LLM_API_KEY and LLM_MODEL."
        )

    def _provider_for(self, config: ProviderConfig) -> StructuredProvider:
        if config is self.primary_config and self.primary_provider is not None:
            return self.primary_provider
        if config is self.fallback_config and self.fallback_provider is not None:
            return self.fallback_provider
        key = (config.name, config.base_url, config.model)
        provider = self._derived_providers.get(key)
        if provider is None:
            provider = OpenAICompatibleProvider(config)
            self._derived_providers[key] = provider
        return provider

    def _primary_route(self, complexity: str) -> tuple[ProviderConfig | None, StructuredProvider | None]:
        if (
            complexity == "simple"
            and self.simple_config is not None
            and not self._injected_primary
        ):
            return self.simple_config, self._provider_for(self.simple_config)
        return self.primary_config, self.primary_provider

    async def _acquire_slot(self, config: ProviderConfig | None) -> None:
        if self.max_concurrency <= 0:
            return
        timeout = self.concurrency_timeout_seconds
        try:
            if timeout > 0:
                await asyncio.wait_for(asyncio.to_thread(self._semaphore.acquire), timeout=timeout)
            else:  # pragma: no cover - defensive branch
                await asyncio.to_thread(self._semaphore.acquire)
        except asyncio.TimeoutError as exc:
            raise LLMTimeoutError(
                "Timed out waiting for an LLM concurrency slot.",
                provider=config.name if config else "",
                model=config.model if config else "",
                cause=exc,
            ) from exc
        except RuntimeError as exc:  # pragma: no cover - defensive
            raise LLMTimeoutError(
                "LLM concurrency limiter is unavailable.",
                provider=config.name if config else "",
                model=config.model if config else "",
                cause=exc,
            ) from exc

    def _release_slot(self) -> None:
        if self.max_concurrency > 0:
            try:
                self._semaphore.release()
            except Exception:  # pragma: no cover - defensive
                pass

    @staticmethod
    def _trace_fallback(**details: Any) -> None:
        try:
            from app.ai.observability import current_trace

            trace = current_trace()
            if trace is not None:
                trace.record_fallback(**details)
        except Exception:  # pragma: no cover - telemetry must never break calls
            pass

    def _trace_outage(self, **details: Any) -> None:
        event = {"at": time.time(), **details}
        self.outage_events.append(event)
        try:
            from app.ai.observability import current_trace

            trace = current_trace()
            if trace is not None:
                trace.metrics.setdefault("outages", []).append(event)
        except Exception:  # pragma: no cover - telemetry must never break calls
            pass

    def _note_primary_failure(self) -> None:
        self._primary_failure_count += 1
        if self._primary_failure_count >= self.outage_threshold and self.outage_cooldown_seconds > 0:
            self._primary_open_until = time.monotonic() + self.outage_cooldown_seconds
            self._trace_outage(
                event="circuit_opened",
                failures=self._primary_failure_count,
                cooldown_seconds=self.outage_cooldown_seconds,
                provider=self.primary_config.name if self.primary_config else None,
                model=self.primary_config.model if self.primary_config else None,
            )
            logger.warning(
                "Primary LLM provider marked temporarily unavailable",
                extra={
                    "provider": self.primary_config.name if self.primary_config else None,
                    "failures": self._primary_failure_count,
                    "cooldown_seconds": self.outage_cooldown_seconds,
                },
            )

    def _note_primary_success(self) -> None:
        if self._primary_failure_count or self._primary_open_until:
            self._primary_failure_count = 0
            self._primary_open_until = 0.0

    async def _run(
        self,
        operation: str,
        call: Callable[[StructuredProvider], Any],
        *,
        required: dict[str, bool] | None = None,
        estimated_tokens: int | None = None,
        complexity: str = "standard",
    ) -> Any:
        if not self.primary_config or not self.primary_config.configured:
            error = LLMConfigurationError(
                self._unconfigured_message(),
                provider=self.primary_config.name if self.primary_config else "",
                model=self.primary_config.model if self.primary_config else "",
            )
            self.last_error = error
            raise error
        self.last_complexity = complexity
        primary_config, primary_provider = self._primary_route(complexity)
        assert primary_config is not None and primary_provider is not None
        fallback_ready = bool(
            self.fallback_provider is not None and self.fallback_config and self.fallback_config.configured
        )
        route: list[tuple[str, ProviderConfig, StructuredProvider]] = [("primary", primary_config, primary_provider)]
        if fallback_ready and self.fallback_config is not None and self.fallback_provider is not None:
            route.append(("fallback", self.fallback_config, self.fallback_provider))
        fallback_config = self.fallback_config if fallback_ready else None

        await self._acquire_slot(primary_config)
        try:
            skip_primary = False
            if self.circuit_open and fallback_config is not None:
                fb_missing = missing_capabilities(fallback_config, required, estimated_tokens)
                if not fb_missing:
                    skip_primary = True
                    self._trace_fallback(
                        from_provider=primary_config.name,
                        from_model=primary_config.model,
                        to_provider=fallback_config.name,
                        to_model=fallback_config.model,
                        reason="primary_outage_circuit_open",
                    )
                    logger.info(
                        "Primary LLM circuit open; routing directly to fallback",
                        extra={
                            "primary": primary_config.name,
                            "fallback": fallback_config.name,
                        },
                    )
            last_error: LLMError | None = None
            for role, config, provider in route:
                if role == "primary" and skip_primary:
                    continue
                missing = missing_capabilities(config, required, estimated_tokens)
                if missing:
                    capability_error = LLMCapabilityError(
                        f"{config.name} ({config.model}) cannot satisfy required capabilities: {', '.join(missing)}.",
                        missing=missing,
                        provider=config.name,
                        model=config.model,
                        cause=last_error,
                    )
                    if role == "primary" and fallback_config is not None:
                        fb_missing = missing_capabilities(fallback_config, required, estimated_tokens)
                        if not fb_missing:
                            self._trace_fallback(
                                from_provider=config.name,
                                from_model=config.model,
                                to_provider=fallback_config.name,
                                to_model=fallback_config.model,
                                reason="primary_missing_capability",
                                missing=missing,
                            )
                            continue
                    self._record(
                        LLMCallRecord(
                            operation=operation,
                            ok=False,
                            provider=config.name,
                            model=config.model,
                            role=role,
                            fallback_used=role == "fallback",
                            attempts=0,
                            latency_ms=0,
                            category=capability_error.category,
                            error=capability_error.message,
                        ),
                        error=capability_error,
                    )
                    raise capability_error
                started = time.perf_counter()
                try:
                    result = await call(provider)
                except LLMError as error:
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    record = LLMCallRecord(
                        operation=operation,
                        ok=False,
                        provider=config.name,
                        model=config.model,
                        role=role,
                        fallback_used=role == "fallback",
                        attempts=getattr(provider, "last_attempts", 1),
                        latency_ms=latency_ms,
                        category=error.category,
                        status=error.status,
                        usage=provider.last_usage.as_dict() if provider.last_usage else None,
                        error=error.message,
                    )
                    self.last_retry_events = list(getattr(provider, "last_retry_events", []) or [])
                    self._record(record, error=error)
                    last_error = error
                    if role == "primary" and is_transient(error):
                        self._note_primary_failure()
                    if role == "primary" and fallback_ready and fallback_config is not None and is_transient(error):
                        fb_missing = missing_capabilities(fallback_config, required, estimated_tokens)
                        if fb_missing:
                            capability_error = LLMCapabilityError(
                                f"Fallback {fallback_config.name} ({fallback_config.model}) cannot satisfy required capabilities: {', '.join(fb_missing)}.",
                                missing=fb_missing,
                                provider=fallback_config.name,
                                model=fallback_config.model,
                                cause=error,
                            )
                            self._trace_fallback(
                                from_provider=config.name,
                                from_model=config.model,
                                to_provider=fallback_config.name,
                                to_model=fallback_config.model,
                                reason="fallback_capability_mismatch",
                                missing=fb_missing,
                            )
                            self._record(
                                LLMCallRecord(
                                    operation=operation,
                                    ok=False,
                                    provider=fallback_config.name,
                                    model=fallback_config.model,
                                    role="fallback",
                                    fallback_used=False,
                                    attempts=0,
                                    latency_ms=0,
                                    category=capability_error.category,
                                    error=capability_error.message,
                                ),
                                error=capability_error,
                            )
                            raise capability_error
                        self._trace_fallback(
                            from_provider=config.name,
                            from_model=config.model,
                            to_provider=fallback_config.name,
                            to_model=fallback_config.model,
                            reason=error.category,
                            status=error.status,
                        )
                        logger.info(
                            "Primary LLM provider failed transiently; trying fallback",
                            extra={
                                "provider": config.name,
                                "model": config.model,
                                "category": error.category,
                                "status": error.status,
                                "fallback_provider": fallback_config.name,
                                "fallback_model": fallback_config.model,
                            },
                        )
                        continue
                    raise
                usage = provider.last_usage
                self.last_usage = usage
                self.last_tokens = provider.last_tokens
                self.last_provider = config.name
                self.last_model = config.model
                self.last_fallback_used = role == "fallback"
                self.last_error = None
                self.last_retry_events = list(getattr(provider, "last_retry_events", []) or [])
                if role == "primary":
                    self._note_primary_success()
                latency_ms = int((time.perf_counter() - started) * 1000)
                self._record(
                    LLMCallRecord(
                        operation=operation,
                        ok=True,
                        provider=config.name,
                        model=config.model,
                        role=role,
                        fallback_used=role == "fallback",
                        attempts=getattr(provider, "last_attempts", 1),
                        latency_ms=latency_ms,
                        usage=usage.as_dict() if usage else None,
                    )
                )
                if role == "fallback":
                    logger.info(
                        "LLM fallback provider succeeded",
                        extra={"provider": config.name, "model": config.model},
                    )
                return result
            assert last_error is not None  # pragma: no cover - loop always raises or returns
            raise last_error
        finally:
            self._release_slot()

    def _record(self, record: LLMCallRecord, *, error: LLMError | None = None) -> None:
        self.history.append(record)
        if error is not None:
            self.last_error = error
            self.last_usage = None
            self.last_tokens = None
            self.last_provider = record.provider
            self.last_model = record.model
            self.last_fallback_used = record.fallback_used


__all__ = [
    "LLMCallRecord",
    "LLMService",
    "estimate_tokens",
    "missing_capabilities",
]

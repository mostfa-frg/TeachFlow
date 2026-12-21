"""Provider-independent contracts: configs, capabilities, errors and usage."""

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ProviderCapabilities:
    structured_output: bool = True
    json_object: bool = True
    json_schema: bool = False
    tool_calling: bool = True
    reasoning_effort: bool = False
    responses_api: bool = False
    max_context_tokens: int = 128_000

    def as_dict(self) -> dict[str, Any]:
        return {
            "structured_output": self.structured_output,
            "json_object": self.json_object,
            "json_schema": self.json_schema,
            "tool_calling": self.tool_calling,
            "reasoning_effort": self.reasoning_effort,
            "responses_api": self.responses_api,
            "max_context_tokens": self.max_context_tokens,
        }


def capabilities_for(provider: str, model: str) -> ProviderCapabilities:
    """Model-specific capabilities. Unknown models get conservative defaults."""
    name = (provider or "").lower()
    lower = (model or "").lower()
    if "gpt-oss" in lower:
        return ProviderCapabilities(
            json_schema=name == "groq",
            tool_calling=True,
            reasoning_effort=True,
            max_context_tokens=131_072,
        )
    if lower.startswith("gpt-4.1") or lower.startswith("gpt-4o") or lower.startswith("o4"):
        return ProviderCapabilities(
            json_schema=name in {"openai", "compat"},
            tool_calling=True,
            reasoning_effort="o4" in lower or "o3" in lower,
            responses_api=name == "openai",
            max_context_tokens=1_000_000 if "gpt-4.1" in lower else 128_000,
        )
    if lower.startswith("gemini"):
        return ProviderCapabilities(
            json_object=True,
            json_schema=False,
            tool_calling=True,
            max_context_tokens=1_000_000,
        )
    if lower.startswith("openrouter/"):
        return ProviderCapabilities(json_object=True, json_schema=False, tool_calling=True)
    return ProviderCapabilities()


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    base_url: str = ""
    api_style: str = "chat_completions"
    timeout_seconds: float = 60.0
    max_retries: int = 2
    retry_backoff_seconds: float = 0.5
    retry_jitter_seconds: float = 0.25
    retry_after_cap_seconds: float = 30.0
    reasoning_effort: str | None = None
    temperature: float = 0.2
    max_tokens: int | None = None
    capabilities: ProviderCapabilities = field(default_factory=ProviderCapabilities)

    def __post_init__(self) -> None:
        if not self.capabilities or self.capabilities == ProviderCapabilities():
            object.__setattr__(self, "capabilities", capabilities_for(self.name, self.model))

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)

    def safe_dict(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "model": self.model,
            "base_url": self.base_url,
            "api_style": self.api_style,
            "timeout_seconds": self.timeout_seconds,
            "max_retries": self.max_retries,
            "retry_backoff_seconds": self.retry_backoff_seconds,
            "retry_jitter_seconds": self.retry_jitter_seconds,
            "reasoning_effort": self.reasoning_effort,
            "configured": self.configured,
            "capabilities": self.capabilities.as_dict(),
        }


@dataclass(frozen=True)
class LLMUsage:
    provider: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    latency_ms: int | None = None

    @property
    def total(self) -> int | None:
        if self.total_tokens is not None:
            return self.total_tokens
        if self.prompt_tokens is not None or self.completion_tokens is not None:
            return (self.prompt_tokens or 0) + (self.completion_tokens or 0)
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total,
            "latency_ms": self.latency_ms,
        }


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LLMCompletion:
    text: str
    usage: LLMUsage
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None


class LLMError(Exception):
    """Normalized provider error with a stable category and retryable flag."""

    category = "unknown"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        model: str = "",
        status: int | None = None,
        retry_after: float | None = None,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.model = model
        self.status = status
        self.retry_after = retry_after
        self.cause = cause

    def as_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "provider": self.provider,
            "model": self.model,
            "status": self.status,
            "retryable": self.retryable,
            "message": self.message,
        }


class LLMConfigurationError(LLMError):
    category = "configuration"


class LLMAuthenticationError(LLMError):
    category = "authentication"


class LLMInvalidRequestError(LLMError):
    category = "invalid_request"


class LLMRateLimitError(LLMError):
    category = "rate_limit"
    retryable = True


class LLMTimeoutError(LLMError):
    category = "timeout"
    retryable = True


class LLMConnectionError(LLMError):
    category = "connection"
    retryable = True


class LLMServerError(LLMError):
    category = "server"
    retryable = True


class LLMCapabilityError(LLMError):
    """The selected provider cannot satisfy the required operation capabilities."""

    category = "capability"
    retryable = False

    def __init__(self, message: str, *, missing: list[str] | None = None, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.missing = list(missing or [])

    def as_dict(self) -> dict[str, Any]:
        data = super().as_dict()
        data["missing"] = self.missing
        return data


class LLMResponseError(LLMError):
    """The provider answered but the structured content was unusable."""

    category = "invalid_output"

    def __init__(self, message: str, *, kind: str = "invalid", **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.kind = kind


def is_transient(error: BaseException) -> bool:
    return isinstance(error, LLMError) and error.retryable


class StructuredProvider(Protocol):
    config: ProviderConfig
    last_usage: LLMUsage | None
    last_tokens: int | None

    async def generate_structured(self, context: Any, schema: type, instructions: str): ...

    async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMCompletion: ...

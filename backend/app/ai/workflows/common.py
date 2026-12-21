"""Shared helpers for LangGraph AI workflows."""

from __future__ import annotations

import logging
from typing import Any, Callable

import anyio
import httpx
from langgraph.checkpoint.memory import MemorySaver
from pydantic import ValidationError

from app.ai.observability import current_trace, step_span
from app.services import GeneratorNotConfigured, InvalidRoadmap

logger = logging.getLogger("teachflow.ai")


class WorkflowUnavailable(RuntimeError):
    """The AI provider is not configured for this workflow."""


class WorkflowOutputError(RuntimeError):
    """The provider responded, but the output failed validation."""

    def __init__(self, message: str, *, original: Exception | None = None) -> None:
        super().__init__(message)
        self.original = original


def run_structured(
    generator: Any,
    context: dict[str, Any],
    schema: Any,
    instructions: str,
    *,
    step: str = "llm_structured",
) -> Any:
    """Call a generator's structured-output seam with normalized errors and tracing."""
    trace = current_trace()
    with step_span(step, schema=getattr(schema, "__name__", str(schema))):
        try:
            answer = anyio.run(generator.generate_structured, context, schema, instructions)
            value = schema.model_validate(answer)
        except GeneratorNotConfigured as exc:
            raise WorkflowUnavailable(str(exc)) from exc
        except (httpx.HTTPError, InvalidRoadmap) as exc:
            raise WorkflowOutputError(
                f"Provider request failed: {type(exc).__name__}", original=exc
            ) from exc
        except ValidationError as exc:
            details = []
            for issue in exc.errors(include_input=False, include_url=False)[:4]:
                location = ".".join(map(str, issue["loc"])) or "response"
                details.append(f"{location}: {issue['msg']}")
            raise WorkflowOutputError(
                "Correct these fields: " + "; ".join(details), original=exc
            ) from exc
    if trace is not None:
        trace.record_generator(generator)
    return value


def new_checkpointer() -> MemorySaver:
    return MemorySaver()


def invoke_graph(graph: Any, state: dict[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
    if thread_id:
        return graph.invoke(state, config={"configurable": {"thread_id": thread_id}})
    return graph.invoke(state)


def callable_or_none(generator: Any, name: str) -> Callable[..., Any] | None:
    candidate = getattr(generator, name, None)
    return candidate if callable(candidate) else None


__all__ = [
    "WorkflowOutputError",
    "WorkflowUnavailable",
    "callable_or_none",
    "invoke_graph",
    "new_checkpointer",
    "run_structured",
]

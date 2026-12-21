"""LangGraph roadmap generation workflow with validation, correction and evidence checks."""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai.observability import current_trace, step_span
from app.services import BatchOutputError, InvalidRoadmap, validate_chunk_references, validate_roadmap


class RoadmapState(TypedDict, total=False):
    context: dict[str, Any]
    known_material_ids: set[str]
    chunk_sources: dict[str, str]
    feedback: str | None
    attempt: int
    maximum_attempts: int
    proposal: Any
    status: str


def build_roadmap_graph(generator: Any, *, max_attempts: int = 2):
    """Two-step generate/validate loop preserving legacy exception contracts."""

    def _failed(state: RoadmapState, message: str) -> RoadmapState:
        attempt = int(state.get("attempt", 1))
        limit = int(state.get("maximum_attempts", max_attempts))
        if attempt >= limit:
            raise InvalidRoadmap(message)
        trace = current_trace()
        if trace is not None:
            trace.add_step(
                "roadmap_validation_feedback",
                status="retry",
                attempt=attempt,
                feedback=message[:300],
            )
        return {"feedback": message, "attempt": attempt + 1, "proposal": None, "status": "retry"}

    def generate(state: RoadmapState) -> RoadmapState:
        context = dict(state["context"])
        if state.get("feedback"):
            context["validation_feedback"] = state["feedback"]
        with step_span("generate_roadmap_proposal", attempt=state.get("attempt", 1)):
            try:
                proposal = _generate_sync(generator, context)
            except BatchOutputError:
                raise
            except InvalidRoadmap as exc:
                return _failed(state, str(exc))
        return {"proposal": proposal, "context": context, "status": "generated"}

    def validate(state: RoadmapState) -> RoadmapState:
        proposal = state["proposal"]
        with step_span("validate_roadmap_proposal", attempt=state.get("attempt", 1)):
            try:
                validate_roadmap(proposal, state.get("known_material_ids") or set())
                validate_chunk_references(proposal, state.get("chunk_sources") or {})
            except BatchOutputError:
                raise
            except InvalidRoadmap as exc:
                return _failed(state, str(exc))
        return {"feedback": None, "status": "valid"}

    def route(state: RoadmapState) -> str:
        if state.get("status") == "valid" and state.get("proposal") is not None:
            return END
        return "generate"

    def route_generated(state: RoadmapState) -> str:
        return "validate" if state.get("status") == "generated" else "generate"

    graph = StateGraph(RoadmapState)
    graph.add_node("generate", generate)
    graph.add_node("validate", validate)
    graph.add_edge(START, "generate")
    graph.add_conditional_edges(
        "generate", route_generated, {"validate": "validate", "generate": "generate"}
    )
    graph.add_conditional_edges("validate", route, {"generate": "generate", END: END})
    return graph.compile()


def _generate_sync(generator: Any, context: dict[str, Any]) -> Any:
    import anyio

    try:
        return anyio.run(generator.generate, context)
    finally:
        trace = current_trace()
        if trace is not None:
            trace.record_generator(generator)


def run_roadmap_graph(
    generator: Any,
    context: dict[str, Any],
    *,
    known_material_ids: set[str],
    chunk_sources: dict[str, str],
) -> Any:
    graph = build_roadmap_graph(generator)
    result = graph.invoke(
        {
            "context": context,
            "known_material_ids": known_material_ids,
            "chunk_sources": chunk_sources,
            "feedback": None,
            "attempt": 1,
        }
    )
    return result["proposal"]


__all__ = ["RoadmapState", "build_roadmap_graph", "run_roadmap_graph"]

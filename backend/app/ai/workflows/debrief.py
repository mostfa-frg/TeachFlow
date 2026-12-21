"""LangGraph session debrief workflow (transcript evidence coverage)."""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai import prompts
from app.ai.guardrails import GuardrailReport, check_transcript
from app.ai.observability import record_guardrail, trace_workflow
from app.ai.workflows.common import WorkflowUnavailable, run_structured


class DebriefState(TypedDict, total=False):
    objectives: list[str]
    transcript: str
    generated: Any
    status: str
    unavailable_reason: str | None


def build_debrief_graph(generator: Any, schema: Any):
    def validate_input(state: DebriefState) -> DebriefState:
        report = GuardrailReport()
        try:
            check_transcript(state.get("transcript") or "", report=report)
        except Exception as exc:
            record_guardrail({"guardrail": "transcript", "decision": "flagged", "reason": str(exc)[:200]})
        for decision in report.as_list():
            record_guardrail(decision)
        return {"status": "ready"}

    def generate(state: DebriefState) -> DebriefState:
        try:
            result = run_structured(
                generator,
                {"objectives": state.get("objectives") or [], "transcript": state.get("transcript") or ""},
                schema,
                prompts.DEBRIEF,
                step="debrief_llm",
            )
        except WorkflowUnavailable as exc:
            return {"generated": None, "status": "manual", "unavailable_reason": str(exc)}
        return {"generated": result, "status": "generated"}

    graph = StateGraph(DebriefState)
    graph.add_node("validate_input", validate_input)
    graph.add_node("generate", generate)
    graph.add_edge(START, "validate_input")
    graph.add_edge("validate_input", "generate")
    graph.add_edge("generate", END)
    return graph.compile()


def run_debrief_workflow(
    generator: Any,
    *,
    objectives: list[str],
    transcript: str,
    schema: Any,
    db: Any = None,
    group_id: str | None = None,
    session_id: str | None = None,
) -> Any:
    """Return a validated coverage object, or None when the provider is unconfigured.

    Raises WorkflowOutputError when the provider response is invalid.
    """
    with trace_workflow("session_debrief", db=db, group_id=group_id) as trace:
        trace.record_generator(generator)
        graph = build_debrief_graph(generator, schema)
        state = graph.invoke(
            {"objectives": objectives, "transcript": transcript, "status": "ready"}
        )
        generated = state.get("generated")
        trace.status = "manual" if generated is None else "completed"
        trace.extra["session_id"] = session_id
        return generated


__all__ = ["DebriefState", "build_debrief_graph", "run_debrief_workflow"]

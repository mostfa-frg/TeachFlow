"""LangGraph teaching-material (follow-up package) workflow."""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai import prompts
from app.ai.guardrails import GuardrailReport, check_objectives
from app.ai.observability import record_guardrail, trace_workflow
from app.ai.workflows.common import WorkflowUnavailable, run_structured


class TeachingMaterialState(TypedDict, total=False):
    session: str
    objectives: list[str]
    findings: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    draft: Any
    status: str
    unavailable_reason: str | None


def build_teaching_material_graph(generator: Any, schema: Any):
    def validate_input(state: TeachingMaterialState) -> TeachingMaterialState:
        report = GuardrailReport()
        try:
            objectives = check_objectives(state.get("objectives") or [])
            report.record("package_objectives", "ok", count=len(objectives))
        except Exception as exc:
            report.record("package_objectives", "flagged", reason=str(exc)[:200])
        for decision in report.as_list():
            record_guardrail(decision)
        return {"status": "ready"}

    def generate(state: TeachingMaterialState) -> TeachingMaterialState:
        context = {
            "session": state.get("session") or "",
            "objectives": state.get("objectives") or [],
            "findings": state.get("findings") or [],
        }
        if state.get("sources"):
            context["sources"] = state["sources"]
        try:
            draft = run_structured(
                generator,
                context,
                schema,
                prompts.TEACHING_MATERIAL,
                step="teaching_material_llm",
            )
        except WorkflowUnavailable as exc:
            return {"draft": None, "status": "manual", "unavailable_reason": str(exc)}
        return {"draft": draft, "status": "generated"}

    graph = StateGraph(TeachingMaterialState)
    graph.add_node("validate_input", validate_input)
    graph.add_node("generate", generate)
    graph.add_edge(START, "validate_input")
    graph.add_edge("validate_input", "generate")
    graph.add_edge("generate", END)
    return graph.compile()


def run_teaching_material_workflow(
    generator: Any,
    *,
    session: str,
    objectives: list[str],
    findings: list[dict[str, Any]],
    schema: Any,
    sources: list[dict[str, Any]] | None = None,
    db: Any = None,
    group_id: str | None = None,
) -> Any:
    with trace_workflow("teaching_material", db=db, group_id=group_id) as trace:
        trace.record_generator(generator)
        graph = build_teaching_material_graph(generator, schema)
        state = graph.invoke(
            {
                "session": session,
                "objectives": objectives,
                "findings": findings,
                "sources": sources or [],
                "status": "ready",
            }
        )
        draft = state.get("draft")
        trace.status = "manual" if draft is None else "completed"
        return draft


__all__ = ["TeachingMaterialState", "build_teaching_material_graph", "run_teaching_material_workflow"]

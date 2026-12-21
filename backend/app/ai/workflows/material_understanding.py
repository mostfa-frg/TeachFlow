"""LangGraph material understanding workflow."""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai import prompts
from app.ai.guardrails import GuardrailViolation, check_objectives, screen_sources, verify_citations
from app.ai.observability import current_trace, record_guardrail, trace_workflow
from app.ai.schemas import MaterialUnderstanding
from app.ai.workflows.common import WorkflowOutputError, WorkflowUnavailable, run_structured


class MaterialState(TypedDict, total=False):
    material: dict[str, Any]
    course: dict[str, Any]
    sources: list[dict[str, Any]]
    feedback: str | None
    attempt: int
    maximum_attempts: int
    understanding: dict[str, Any] | None
    raw_citations: Any
    citations: list[dict[str, Any]]
    warnings: list[str]
    status: str
    error: str | None
    unavailable_reason: str | None


def build_material_graph(generator: Any, *, max_attempts: int = 2):
    def validate_input(state: MaterialState) -> MaterialState:
        warnings: list[str] = []
        try:
            sources, flagged = screen_sources(state.get("sources") or [])
            warnings.extend(flagged)
        except Exception:
            sources = list(state.get("sources") or [])
        budget = 12_000
        kept: list[dict[str, Any]] = []
        consumed = 0
        for source in sources:
            remaining = budget - consumed
            if remaining <= 0:
                break
            text = str(source.get("text") or "")
            if len(text) > remaining:
                text = text[:remaining]
            kept.append({**source, "text": text})
            consumed += len(text)
        if not kept:
            return {"status": "insufficient", "warnings": warnings, "sources": []}
        record_guardrail({"guardrail": "material_sources", "decision": "allowed", "chunks": len(kept)})
        return {"sources": kept, "warnings": warnings, "status": "ready", "attempt": state.get("attempt", 1)}

    def generate(state: MaterialState) -> MaterialState:
        context = {
            "course": state.get("course") or {},
            "material": state.get("material") or {},
            "sources": state.get("sources") or [],
        }
        if state.get("feedback"):
            context["validation_feedback"] = state["feedback"]
        try:
            result = run_structured(
                generator,
                context,
                MaterialUnderstanding,
                prompts.MATERIAL_UNDERSTANDING,
                step="material_understanding_llm",
            )
        except WorkflowUnavailable as exc:
            return {"status": "unavailable", "unavailable_reason": str(exc)}
        except WorkflowOutputError as exc:
            return _failed_attempt(state, str(exc))
        trace = current_trace()
        if trace is not None:
            trace.add_step("material_understanding_draft", status="ok", concepts=len(result.key_concepts))
        return {"understanding": result.model_dump(exclude={"citations"}), "raw_citations": result.citations, "status": "generated"}

    def verify(state: MaterialState) -> MaterialState:
        raw = state.get("raw_citations") or []
        refs = {source["ref"]: source for source in state.get("sources") or []}
        citations, problems = verify_citations(refs, raw)
        if problems or not citations:
            return _failed_attempt(state, "; ".join(problems) or "Include at least one exact supporting quote.")
        try:
            check_objectives([item for item in (state.get("understanding") or {}).get("learning_objectives", [])])
        except GuardrailViolation as exc:
            return _failed_attempt(state, exc.message)
        record_guardrail({"guardrail": "material_citations", "decision": "verified", "citations": len(citations)})
        understanding = state.get("understanding") or {}
        understanding = {
            **understanding,
            "citations": [{"ref": item["ref"], "quote": item["text"]} for item in citations],
        }
        return {"understanding": understanding, "citations": citations, "status": "answered", "error": None}

    def route_after_generate(state: MaterialState) -> str:
        if state.get("status") in {"unavailable", "invalid", "insufficient"}:
            return END
        if state.get("status") == "retry":
            return "generate"
        return "verify"

    def route_after_verify(state: MaterialState) -> str:
        if state.get("status") == "retry":
            return "generate"
        return END

    graph = StateGraph(MaterialState)
    graph.add_node("validate_input", validate_input)
    graph.add_node("generate", generate)
    graph.add_node("verify", verify)
    graph.add_edge(START, "validate_input")
    graph.add_conditional_edges(
        "validate_input",
        lambda state: END if state.get("status") == "insufficient" else "generate",
        {"generate": "generate", END: END},
    )
    graph.add_conditional_edges(
        "generate",
        route_after_generate,
        {"generate": "generate", "verify": "verify", END: END},
    )
    graph.add_conditional_edges("verify", route_after_verify, {"generate": "generate", END: END})
    return graph.compile()


def _failed_attempt(state: MaterialState, message: str) -> MaterialState:
    attempt = int(state.get("attempt", 1))
    limit = int(state.get("maximum_attempts", 2))
    trace = current_trace()
    if attempt < limit:
        if trace is not None:
            trace.add_step("material_understanding_retry", status="retry", attempt=attempt, feedback=message[:300])
        return {"feedback": message, "attempt": attempt + 1, "status": "retry"}
    return {"status": "invalid", "error": message}


def run_material_understanding(
    generator: Any,
    *,
    course: dict[str, Any],
    material: dict[str, Any],
    sources: list[dict[str, Any]],
    db: Any = None,
) -> dict[str, Any]:
    with trace_workflow(
        "material_understanding",
        db=db,
        course_id=course.get("id"),
        status="answered",
    ) as trace:
        trace.record_generator(generator)
        graph = build_material_graph(generator)
        state = graph.invoke(
            {
                "course": course,
                "material": material,
                "sources": sources,
                "attempt": 1,
                "maximum_attempts": 2,
            }
        )
        status = state.get("status")
        if status == "retry":  # defensive: graph should not end in retry
            state["status"] = "invalid"
            state["error"] = state.get("feedback") or "Material understanding failed validation."
        trace.status = state.get("status") or "answered"
        return {
            "status": state.get("status", "answered"),
            "material_id": material.get("id"),
            "filename": material.get("filename"),
            "understanding": state.get("understanding"),
            "citations": state.get("citations") or [],
            "references": state.get("sources") or [],
            "warnings": state.get("warnings") or [],
            "error": state.get("error") or state.get("unavailable_reason"),
            "requires_approval": False,
        }


__all__ = ["build_material_graph", "run_material_understanding"]

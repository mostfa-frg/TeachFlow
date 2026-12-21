"""LangGraph session planning workflow with duration, objective and citation checks."""

from __future__ import annotations

import uuid
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai import prompts
from app.ai.guardrails import (
    GuardrailViolation,
    check_objectives,
    check_plan_duration,
    screen_sources,
    verify_citations,
)
from app.ai.observability import current_trace, record_guardrail, trace_workflow
from app.ai.schemas import SessionPlan
from app.ai.workflows.common import WorkflowOutputError, WorkflowUnavailable, new_checkpointer, run_structured


class SessionPlanState(TypedDict, total=False):
    course: dict[str, Any]
    group: dict[str, Any]
    session: dict[str, Any]
    focus: str | None
    duration_minutes: int
    sources: list[dict[str, Any]]
    context_sources: list[dict[str, Any]]
    feedback: str | None
    attempt: int
    maximum_attempts: int
    raw_plan: Any
    plan: dict[str, Any] | None
    citations: list[dict[str, Any]]
    references: list[dict[str, Any]]
    warnings: list[str]
    total_minutes: int | None
    status: str
    error: str | None
    unavailable_reason: str | None


def build_session_plan_graph(generator: Any, *, max_attempts: int = 2, checkpointer: Any = None):
    def validate_input(state: SessionPlanState) -> SessionPlanState:
        warnings: list[str] = []
        try:
            kept, flagged = screen_sources(state.get("sources") or [])
            warnings.extend(flagged)
        except Exception:
            kept = list(state.get("sources") or [])
        if not kept:
            warnings.append("No course materials were retrieved; the plan relies on session metadata and should be reviewed.")
        budget = 10_000
        context_sources: list[dict[str, Any]] = []
        consumed = 0
        for source in kept:
            remaining = budget - consumed
            if remaining <= 0:
                break
            text = str(source.get("text") or "")
            if len(text) > remaining:
                text = text[:remaining]
            context_sources.append({**source, "text": text})
            consumed += len(text)
        record_guardrail(
            {"guardrail": "session_plan_sources", "decision": "allowed", "sources": len(kept)}
        )
        return {
            "references": kept,
            "context_sources": context_sources,
            "warnings": warnings,
            "status": "ready",
            "attempt": state.get("attempt", 1),
        }

    def generate(state: SessionPlanState) -> SessionPlanState:
        context = {
            "course": state.get("course") or {},
            "group": state.get("group") or {},
            "session": state.get("session") or {},
            "duration_minutes": state.get("duration_minutes"),
            "focus": state.get("focus"),
            "sources": state.get("context_sources") or [],
        }
        if state.get("feedback"):
            context["validation_feedback"] = state["feedback"]
        try:
            result = run_structured(
                generator,
                context,
                SessionPlan,
                prompts.SESSION_PLANNING,
                step="session_plan_llm",
            )
        except WorkflowUnavailable as exc:
            return {"status": "unavailable", "unavailable_reason": str(exc)}
        except WorkflowOutputError as exc:
            return _failed_attempt(state, str(exc))
        trace = current_trace()
        if trace is not None:
            trace.add_step("session_plan_draft", status="ok", steps=len(result.steps))
        return {"raw_plan": result, "status": "generated"}

    def verify(state: SessionPlanState) -> SessionPlanState:
        plan: SessionPlan = state["raw_plan"]
        expected = int(state.get("duration_minutes") or plan.duration_minutes)
        try:
            total = check_plan_duration([step.model_dump() for step in plan.steps], expected_minutes=expected)
            if plan.duration_minutes > expected:
                raise GuardrailViolation(
                    "duration_exceeded",
                    f"The plan duration {plan.duration_minutes} exceeds the available {expected} minutes.",
                )
            objectives = check_objectives(plan.learning_objectives)
        except GuardrailViolation as exc:
            return _failed_attempt(state, exc.message)
        refs = {source["ref"]: source for source in state.get("references") or []}
        citations, problems = verify_citations(refs, plan.citations)
        if refs:
            if problems or not citations:
                return _failed_attempt(
                    state, "; ".join(problems) or "Cite at least one exact passage from the supplied sources."
                )
        else:
            citations = []
        record_guardrail(
            {"guardrail": "session_plan_validation", "decision": "verified", "total_minutes": total, "citations": len(citations)}
        )
        plan_data = plan.model_dump(exclude={"citations"})
        plan_data["learning_objectives"] = objectives
        plan_data["citations"] = [{"ref": item["ref"], "quote": item["text"]} for item in citations]
        plan_data["total_minutes"] = total
        return {
            "plan": plan_data,
            "citations": citations,
            "total_minutes": total,
            "status": "answered",
            "error": None,
        }

    def route_after_generate(state: SessionPlanState) -> str:
        if state.get("status") in {"unavailable", "invalid"}:
            return END
        if state.get("status") == "retry":
            return "generate"
        return "verify"

    def route_after_verify(state: SessionPlanState) -> str:
        if state.get("status") == "retry":
            return "generate"
        return END

    graph = StateGraph(SessionPlanState)
    graph.add_node("validate_input", validate_input)
    graph.add_node("generate", generate)
    graph.add_node("verify", verify)
    graph.add_edge(START, "validate_input")
    graph.add_edge("validate_input", "generate")
    graph.add_conditional_edges(
        "generate",
        route_after_generate,
        {"generate": "generate", "verify": "verify", END: END},
    )
    graph.add_conditional_edges("verify", route_after_verify, {"generate": "generate", END: END})
    return graph.compile(checkpointer=checkpointer)


def _failed_attempt(state: SessionPlanState, message: str) -> SessionPlanState:
    attempt = int(state.get("attempt", 1))
    limit = int(state.get("maximum_attempts", 2))
    trace = current_trace()
    if attempt < limit:
        if trace is not None:
            trace.add_step("session_plan_retry", status="retry", attempt=attempt, feedback=message[:300])
        return {"feedback": message, "attempt": attempt + 1, "status": "retry"}
    return {"status": "invalid", "error": message}


def run_session_plan_workflow(
    generator: Any,
    *,
    course: dict[str, Any],
    group: dict[str, Any],
    session: dict[str, Any],
    duration_minutes: int,
    focus: str | None,
    sources: list[dict[str, Any]],
    db: Any = None,
    group_id: str | None = None,
) -> dict[str, Any]:
    with trace_workflow(
        "session_planning",
        db=db,
        course_id=course.get("id"),
        group_id=group_id,
        status="answered",
    ) as trace:
        trace.record_generator(generator)
        graph = build_session_plan_graph(generator, checkpointer=new_checkpointer())
        state = graph.invoke(
            {
                "course": course,
                "group": group,
                "session": session,
                "focus": focus,
                "duration_minutes": duration_minutes,
                "sources": sources,
                "attempt": 1,
                "maximum_attempts": 2,
            },
            config={"configurable": {"thread_id": str(uuid.uuid4())}},
        )
        if state.get("status") == "retry":
            state["status"] = "invalid"
            state["error"] = state.get("feedback") or "Session plan failed validation."
        trace.status = state.get("status") or "answered"
        return {
            "status": state.get("status", "answered"),
            "group_id": group_id,
            "session_id": session.get("id"),
            "stable_id": session.get("stable_id"),
            "duration_minutes": duration_minutes,
            "total_minutes": state.get("total_minutes"),
            "plan": state.get("plan"),
            "citations": state.get("citations") or [],
            "references": state.get("references") or [],
            "warnings": state.get("warnings") or [],
            "error": state.get("error") or state.get("unavailable_reason"),
            "requires_approval": True,
            "notice": "This is a planning draft. Applying changes to the shared roadmap requires instructor approval.",
        }


__all__ = ["SessionPlanState", "build_session_plan_graph", "run_session_plan_workflow"]

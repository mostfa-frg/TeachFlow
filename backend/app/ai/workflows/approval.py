"""Human-in-the-loop approval gate built on LangGraph interrupts and checkpointing."""

from __future__ import annotations

import uuid
from typing import Any, Callable, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.ai.guardrails import GuardrailViolation


class ApprovalState(TypedDict, total=False):
    request: dict[str, Any]
    decision: bool | None
    note: str | None
    status: str
    result: dict[str, Any] | None


_checkpointer = MemorySaver()


def _approval_gate(state: ApprovalState) -> ApprovalState:
    answer = interrupt({"type": "approval_required", "request": state.get("request") or {}})
    if isinstance(answer, dict):
        return {"decision": bool(answer.get("approved")), "note": answer.get("note")}
    return {"decision": bool(answer), "note": None}


def _finalize(state: ApprovalState) -> ApprovalState:
    return {"status": "approved" if state.get("decision") else "rejected"}


def build_approval_graph():
    graph = StateGraph(ApprovalState)
    graph.add_node("approval_gate", _approval_gate)
    graph.add_node("finalize", _finalize)
    graph.add_edge(START, "approval_gate")
    graph.add_edge("approval_gate", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=_checkpointer)


_graph = build_approval_graph()


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


def request_approval(request: dict[str, Any]) -> dict[str, Any]:
    """Start an approval graph and pause at the interrupt until an instructor decides."""
    if not request.get("kind"):
        raise GuardrailViolation("invalid_approval", "An approval request needs a kind.")
    thread_id = str(uuid.uuid4())
    state = _graph.invoke({"request": request, "decision": None}, _config(thread_id))
    pending = state.get("__interrupt__") if isinstance(state, dict) else None
    payload = None
    if pending:
        first = pending[0]
        payload = getattr(first, "value", first)
    return {
        "thread_id": thread_id,
        "status": "awaiting_approval",
        "interrupt": payload,
        "request": request,
    }


def resolve_approval(thread_id: str, *, approved: bool, note: str | None = None) -> dict[str, Any] | None:
    """Resume a paused approval graph. Returns None when the thread is unknown or finished."""
    config = _config(thread_id)
    try:
        snapshot = _graph.get_state(config)
    except Exception:
        return None
    if not snapshot or not snapshot.values:
        return None
    if not snapshot.next:
        return {
            "thread_id": thread_id,
            "status": snapshot.values.get("status", "completed"),
            "decision": snapshot.values.get("decision"),
            "request": snapshot.values.get("request"),
            "already_resolved": True,
        }
    state = _graph.invoke(Command(resume={"approved": approved, "note": note}), config)
    return {
        "thread_id": thread_id,
        "status": state.get("status"),
        "decision": state.get("decision"),
        "request": state.get("request"),
        "note": state.get("note"),
    }


def approval_status(thread_id: str) -> dict[str, Any] | None:
    config = _config(thread_id)
    try:
        snapshot = _graph.get_state(config)
    except Exception:
        return None
    if not snapshot or not snapshot.values:
        return None
    return {
        "thread_id": thread_id,
        "status": snapshot.values.get("status", "awaiting_approval" if snapshot.next else "completed"),
        "request": snapshot.values.get("request"),
        "decision": snapshot.values.get("decision"),
    }


def clear_approvals() -> None:
    """Test helper to drop in-memory checkpoints."""
    global _graph, _checkpointer
    _checkpointer = MemorySaver()
    _graph = build_approval_graph()


apply_callback_type = Callable[[dict[str, Any], bool, str | None], dict[str, Any]]


__all__ = [
    "ApprovalState",
    "approval_status",
    "build_approval_graph",
    "clear_approvals",
    "request_approval",
    "resolve_approval",
]

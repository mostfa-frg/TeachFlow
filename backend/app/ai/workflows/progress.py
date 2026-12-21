"""Deterministic progress and alert workflow over approved roadmap facts."""

from __future__ import annotations

from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai.schemas import ProgressAnalysis
from app.ai.observability import record_guardrail, trace_workflow


class ProgressState(TypedDict, total=False):
    group: dict[str, Any]
    course: dict[str, Any]
    overview: dict[str, Any]
    as_of: str
    metrics: dict[str, Any]
    alerts: list[dict[str, Any]]
    recommendations: list[str]
    analysis: dict[str, Any] | None
    status: str
    summary: str
    upcoming: dict[str, Any] | None


def _as_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def build_progress_graph():
    def validate_input(state: ProgressState) -> ProgressState:
        overview = state.get("overview") or {}
        record_guardrail(
            {
                "guardrail": "progress_scope",
                "decision": "ok",
                "sessions": len(overview.get("sessions") or []),
            }
        )
        return {"status": "ready"}

    def analyze(state: ProgressState) -> ProgressState:
        overview = state.get("overview") or {}
        group = state.get("group") or {}
        rows = list(overview.get("sessions") or [])
        reminders = list(overview.get("reminders") or [])
        today = _as_date(state.get("as_of")) or date.today()
        total = len(rows)
        completed = sum(1 for row in rows if row.get("state") == "completed")
        in_progress = sum(1 for row in rows if row.get("state") == "in_progress")
        rate = round(completed / total, 4) if total else 0.0
        alerts: list[dict[str, Any]] = []
        recommendations: list[str] = []
        overdue: list[dict[str, Any]] = []
        for row in rows:
            state_value = row.get("state")
            target = _as_date(row.get("target_date"))
            if state_value != "completed" and target and target < today:
                days = (today - target).days
                overdue.append({**row, "days_overdue": days})
        for row in overdue:
            severity = "critical" if row["days_overdue"] >= 7 else "warning"
            alerts.append(
                {
                    "severity": severity,
                    "title": f"Session overdue: {row['title']}",
                    "detail": f"Target date {row['target_date']} passed {row['days_overdue']} day(s) ago and the session is still {row['state']}.",
                    "session_id": row.get("stable_id"),
                }
            )
            recommendations.append(
                f"Reschedule or update the benchmark date for '{row['title']}', or mark it complete if it was taught."
            )
        for reminder in reminders:
            alerts.append(
                {
                    "severity": "warning",
                    "title": f"Prerequisite pending for {reminder.get('session')}",
                    "detail": f"{reminder.get('missing')} must be completed before {reminder.get('session')}.",
                    "session_id": reminder.get("session_id"),
                }
            )
            recommendations.append(
                f"Complete '{reminder.get('missing')}' before starting '{reminder.get('session')}'."
            )
        upcoming = next((row for row in rows if row.get("state") != "completed"), None)
        if upcoming and upcoming.get("state") == "upcoming":
            target = _as_date(upcoming.get("target_date"))
            if target and 0 <= (target - today).days <= 7:
                alerts.append(
                    {
                        "severity": "info",
                        "title": f"Upcoming session: {upcoming['title']}",
                        "detail": f"Scheduled for {upcoming['target_date']}.",
                        "session_id": upcoming.get("stable_id"),
                    }
                )
        if not total:
            alerts.append(
                {
                    "severity": "info",
                    "title": "No approved roadmap",
                    "detail": "Approve a roadmap and set up a group to track progress and prerequisites.",
                    "session_id": None,
                }
            )
            recommendations.append("Approve a roadmap for this course to start tracking group progress.")
        elif completed == total:
            recommendations.append("All approved sessions are complete. Consider the next course module or a review session.")
        elif upcoming:
            recommendations.append(
                f"Prepare '{upcoming['title']}' next and check its prerequisite reminders before class."
            )
        summary = f"{group.get('name', 'Group')}: {completed} of {total} approved sessions complete"
        summary += f" ({round(rate * 100)}%)." if total else "."
        if overdue:
            summary += f" {len(overdue)} session(s) past their target date."
        if upcoming:
            summary += f" Next up: {upcoming['title']}."
        metrics = {
            "total_sessions": total,
            "completed": completed,
            "in_progress": in_progress,
            "upcoming": total - completed - in_progress,
            "completion_rate": rate,
            "overdue": len(overdue),
            "reminders": len(reminders),
            "archived": len(overview.get("archived") or []),
            "as_of": today.isoformat(),
        }
        return {
            "metrics": metrics,
            "alerts": alerts,
            "recommendations": recommendations[:10],
            "status": "analyzed",
            "summary": summary,
            "upcoming": upcoming,
        }

    def finalize(state: ProgressState) -> ProgressState:
        upcoming = state.get("upcoming") or {}
        analysis = ProgressAnalysis(
            summary=state.get("summary") or "Progress analyzed.",
            alerts=state.get("alerts") or [],
            recommendations=state.get("recommendations") or [],
            suggested_next_session_id=upcoming.get("stable_id"),
        )
        return {"analysis": analysis.model_dump(), "status": "ok"}

    graph = StateGraph(ProgressState)
    graph.add_node("validate_input", validate_input)
    graph.add_node("analyze", analyze)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "validate_input")
    graph.add_edge("validate_input", "analyze")
    graph.add_edge("analyze", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()


def run_progress_analysis_workflow(
    *,
    group: dict[str, Any],
    course: dict[str, Any],
    overview: dict[str, Any],
    db: Any = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    with trace_workflow(
        "progress_analysis",
        db=db,
        course_id=course.get("id"),
        group_id=group.get("id"),
        status="ok",
    ) as trace:
        graph = build_progress_graph()
        state = graph.invoke(
            {
                "group": group,
                "course": course,
                "overview": overview,
                "as_of": (as_of or date.today()).isoformat(),
            }
        )
        trace.add_step("progress_rules", status="ok", alerts=len(state.get("alerts") or []))
        analysis = state.get("analysis") or {}
        return {
            "status": state.get("status", "ok"),
            "group_id": group.get("id"),
            "course_id": course.get("id"),
            **analysis,
            "metrics": state.get("metrics") or {},
            "evidence": overview.get("sessions") or [],
            "reminders": overview.get("reminders") or [],
            "requires_approval": False,
        }


__all__ = ["ProgressState", "build_progress_graph", "run_progress_analysis_workflow"]

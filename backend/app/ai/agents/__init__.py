"""Specialized logical agents, each backed by an explicit LangGraph workflow."""

from __future__ import annotations

from typing import Any

from app.ai.workflows import (
    run_debrief_workflow,
    run_material_understanding,
    run_progress_analysis_workflow,
    run_roadmap_graph,
    run_session_plan_workflow,
    run_teaching_material_workflow,
)


class CourseUnderstandingAgent:
    name = "course_understanding"

    def run(self, generator: Any, *, course: dict[str, Any], material: dict[str, Any],
            sources: list[dict[str, Any]], db: Any = None) -> dict[str, Any]:
        return run_material_understanding(
            generator, course=course, material=material, sources=sources, db=db
        )


class RoadmapAgent:
    name = "roadmap"

    def run(self, generator: Any, context: dict[str, Any], *, known_material_ids: set[str],
            chunk_sources: dict[str, str]) -> Any:
        return run_roadmap_graph(
            generator, context, known_material_ids=known_material_ids, chunk_sources=chunk_sources
        )


class SessionPlanningAgent:
    name = "session_planning"

    def run(self, generator: Any, **kwargs: Any) -> dict[str, Any]:
        return run_session_plan_workflow(generator, **kwargs)


class SessionDebriefAgent:
    name = "session_debrief"

    def run(self, generator: Any, **kwargs: Any) -> Any:
        return run_debrief_workflow(generator, **kwargs)


class TeachingMaterialAgent:
    name = "teaching_material"

    def run(self, generator: Any, **kwargs: Any) -> Any:
        return run_teaching_material_workflow(generator, **kwargs)


class ProgressAlertAgent:
    name = "progress_alert"

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return run_progress_analysis_workflow(**kwargs)


__all__ = [
    "CourseUnderstandingAgent",
    "ProgressAlertAgent",
    "RoadmapAgent",
    "SessionDebriefAgent",
    "SessionPlanningAgent",
    "TeachingMaterialAgent",
]

"""API endpoints for AI workflows: understanding, planning, progress, approvals and status."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.ai.config import get_ai_settings
from app.ai.guardrails import GuardrailViolation, check_question
from app.ai.observability import langsmith_status, recent_runs, trace_workflow
from app.ai.workflows import (
    approval_status,
    request_approval,
    resolve_approval,
    run_material_understanding,
    run_progress_analysis_workflow,
    run_session_plan_workflow,
)
from app.api.v1.router import get_roadmap_generator
from app.db import get_db
from app.models import ApprovalEvent, Course, InstructorGroup, Material, MaterialChunk, RoadmapVersion, TeachingSession
from app.search_index import ranked_chunks
from app.workspace import group_overview, group_session

logger = logging.getLogger("teachflow.ai")
router = APIRouter(prefix="/api/v1")
STOP = set(
    "the a an is are do does how what which why when where about of to in at for from it its this my me our can tell and with".split()
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanRequest(Strict):
    focus: str | None = Field(default=None, max_length=600)
    duration_minutes: int | None = Field(default=None, ge=1, le=720)


class ApprovalRequestCreate(Strict):
    kind: Literal["session_description"]
    course_id: str
    group_id: str
    session_id: str
    description: str = Field(min_length=1, max_length=4000)


class ApprovalDecision(Strict):
    approved: bool
    note: str | None = Field(default=None, max_length=500)


def _source(ref: str, kind: str, label: str, text: str, *, course_id: str, **extra: Any) -> dict[str, Any]:
    data = {"ref": ref, "kind": kind, "label": label, "text": text[:1800], "course_id": course_id}
    data.update({key: value for key, value in extra.items() if value is not None})
    return data


def _material_sources(course_id: str, material: Material) -> list[dict[str, Any]]:
    sources = []
    for chunk in sorted(material.chunks, key=lambda item: item.position):
        if not chunk.text or not chunk.text.strip():
            continue
        sources.append(
            _source(
                "chunk:" + chunk.id,
                "material",
                f"{material.filename} · {chunk.locator}",
                chunk.text,
                course_id=course_id,
                chunk_id=chunk.id,
                locator=chunk.locator,
                section_title=chunk.section_title,
                page_number=chunk.page_number,
                content_type=chunk.content_type,
                speaker=chunk.speaker,
                start_ms=chunk.start_ms,
                end_ms=chunk.end_ms,
            )
        )
    return sources


def _session_sources(
    db: Session,
    course_id: str,
    session: TeachingSession,
    query: str,
) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(source: dict[str, Any]) -> None:
        if source["ref"] not in seen:
            seen.add(source["ref"])
            sources.append(source)

    support_ids = list(session.supporting_chunk_ids or [])
    if support_ids:
        rows = db.execute(
            select(MaterialChunk, Material.filename, Material.id)
            .join(Material, MaterialChunk.material_id == Material.id)
            .where(Material.course_id == course_id, MaterialChunk.id.in_(support_ids))
        ).all()
        by_id = {chunk.id: (chunk, filename, material_id) for chunk, filename, material_id in rows}
        for chunk_id in support_ids:
            if chunk_id not in by_id:
                continue
            chunk, filename, material_id = by_id[chunk_id]
            add(
                _source(
                    "chunk:" + chunk.id,
                    "material",
                    f"{filename} · {chunk.locator}",
                    chunk.text,
                    course_id=course_id,
                    chunk_id=chunk.id,
                    document_id=material_id,
                    locator=chunk.locator,
                    section_title=chunk.section_title,
                    page_number=chunk.page_number,
                    content_type=chunk.content_type,
                    speaker=chunk.speaker,
                    start_ms=chunk.start_ms,
                    end_ms=chunk.end_ms,
                )
            )
    if len(sources) >= 8:
        return sources[:10]
    hybrid_sources: list[dict[str, str]] = []
    try:
        if get_ai_settings().qdrant.enabled:
            from app.ai.retrieval.indexing import retrieve_hybrid_sources

            hybrid_sources, _ = retrieve_hybrid_sources(course_id, query)
    except Exception:
        logger.warning("Hybrid retrieval failed during session planning; using local index", exc_info=True)
        hybrid_sources = []
    if hybrid_sources:
        for source in hybrid_sources:
            add(_source(source["ref"], source["kind"], source["label"], source["text"], course_id=course_id))
    else:
        try:
            keys = ranked_chunks(db, course_id, query, STOP)
            if keys:
                rows = db.execute(
                    select(MaterialChunk, Material.filename, Material.id)
                    .join(Material, MaterialChunk.material_id == Material.id)
                    .where(Material.course_id == course_id, MaterialChunk.id.in_(keys))
                ).all()
                by_id = {chunk.id: (chunk, filename, material_id) for chunk, filename, material_id in rows}
                for chunk_id in keys:
                    if chunk_id not in by_id:
                        continue
                    chunk, filename, material_id = by_id[chunk_id]
                    add(
                        _source(
                            "chunk:" + chunk.id,
                            "material",
                            f"{filename} · {chunk.locator}",
                            chunk.text,
                            course_id=course_id,
                            chunk_id=chunk.id,
                            document_id=material_id,
                            locator=chunk.locator,
                            section_title=chunk.section_title,
                            page_number=chunk.page_number,
                            content_type=chunk.content_type,
                            speaker=chunk.speaker,
                            start_ms=chunk.start_ms,
                            end_ms=chunk.end_ms,
                        )
                    )
        except Exception:
            logger.warning("Local retrieval failed during session planning", exc_info=True)
    return sources[:10]


@router.post("/courses/{course_id}/materials/{material_id}/understand")
def understand_material(
    course_id: str,
    material_id: str,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    generator=Depends(get_roadmap_generator),
) -> dict[str, Any]:
    course = db.get(Course, course_id)
    material = db.scalar(
        select(Material)
        .where(Material.id == material_id, Material.course_id == course_id)
        .options(selectinload(Material.chunks))
    )
    if not course or not material:
        raise HTTPException(404, "Material not found for this course.")

    def execute() -> dict[str, Any]:
        sources = _material_sources(course_id, material)
        if not sources:
            return {
                "status": "insufficient",
                "material_id": material.id,
                "filename": material.filename,
                "understanding": None,
                "citations": [],
                "references": [],
                "warnings": ["This material has no extracted text to understand."],
                "error": None,
                "requires_approval": False,
            }
        material_info = {
            "id": material.id,
            "filename": material.filename,
            "status": material.status,
            "size_bytes": material.size_bytes,
            "chunk_count": len(material.chunks),
        }
        course_info = {
            "id": course.id,
            "name": course.name,
            "description": course.description,
            "learner_level": course.learner_level,
            "learning_goals": course.learning_goals,
        }
        try:
            result = run_material_understanding(
                generator, course=course_info, material=material_info, sources=sources, db=db
            )
        except GuardrailViolation as exc:
            raise HTTPException(422, exc.message) from exc
        if result["status"] == "invalid":
            raise HTTPException(
                502,
                "The provider response could not be validated. Retry the request or choose another model.",
            )
        return result

    if not idempotency_key:
        return execute()
    from app.ai.operations import run_idempotent

    payload = {
        "material_id": material.id,
        "status": material.status,
        "size_bytes": material.size_bytes,
        "chunk_count": len(material.chunks),
        "updated_at": material.updated_at.isoformat() if material.updated_at else None,
    }
    result, _, _ = run_idempotent(
        db,
        key=idempotency_key,
        kind="material_understanding",
        course_id=course_id,
        payload=payload,
        fn=execute,
    )
    return result


@router.post("/groups/{group_id}/sessions/{session_id}/plan")
def plan_session(
    group_id: str,
    session_id: str,
    request: PlanRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    generator=Depends(get_roadmap_generator),
) -> dict[str, Any]:
    body = request or PlanRequest()

    def execute() -> dict[str, Any]:
        group, session = group_session(db, group_id, session_id)
        course = db.get(Course, group.course_id)
        if not course:
            raise HTTPException(404, "Course not found.")
        if body.focus:
            try:
                check_question(body.focus)
            except GuardrailViolation as exc:
                raise HTTPException(422, exc.message) from exc
        duration = body.duration_minutes or group.session_duration_minutes or session.duration_minutes
        objectives = list(session.learning_objectives or session.topic.learning_objectives or [])
        query = " ".join(
            part
            for part in [
                session.title,
                session.description,
                session.topic.title,
                " ".join(objectives),
                body.focus or "",
            ]
            if part
        )
        sources = _session_sources(db, group.course_id, session, query)
        course_info = {
            "id": course.id,
            "name": course.name,
            "description": course.description,
            "learner_level": course.learner_level,
            "learning_goals": course.learning_goals,
        }
        group_info = {
            "id": group.id,
            "name": group.name,
            "weekday": group.weekday,
            "start_time": group.start_time,
            "schedule_description": group.schedule_description,
            "session_duration_minutes": group.session_duration_minutes,
        }
        session_info = {
            "id": session.id,
            "stable_id": session.stable_id,
            "title": session.title,
            "description": session.description,
            "topic_title": session.topic.title,
            "topic_description": session.topic.description,
            "learning_objectives": objectives,
            "duration_minutes": session.duration_minutes,
            "supporting_chunk_ids": list(session.supporting_chunk_ids or []),
        }
        result = run_session_plan_workflow(
            generator,
            course=course_info,
            group=group_info,
            session=session_info,
            duration_minutes=int(duration),
            focus=body.focus,
            sources=sources,
            db=db,
            group_id=group_id,
        )
        if result["status"] == "invalid":
            raise HTTPException(
                502,
                "The session plan could not be validated against the duration, objectives or supplied evidence. Retry the request.",
            )
        return result

    if not idempotency_key:
        return execute()
    from app.ai.operations import run_idempotent

    group = db.get(InstructorGroup, group_id)
    payload = {
        "group_id": group_id,
        "session_id": session_id,
        "focus": body.focus,
        "duration_minutes": body.duration_minutes,
    }
    result, _, _ = run_idempotent(
        db,
        key=idempotency_key,
        kind="session_plan",
        course_id=group.course_id if group else None,
        payload=payload,
        fn=execute,
    )
    return result


@router.get("/groups/{group_id}/progress-analysis")
def group_progress_analysis(
    group_id: str,
    as_of: date | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    group = db.get(InstructorGroup, group_id)
    if not group:
        raise HTTPException(404, "Group not found.")
    course = db.get(Course, group.course_id)
    if not course:
        raise HTTPException(404, "Course not found.")
    overview = group_overview(db, group.id)
    return run_progress_analysis_workflow(
        group={"id": group.id, "name": group.name, "course_id": group.course_id},
        course={"id": course.id, "name": course.name},
        overview=overview,
        db=db,
        as_of=as_of,
    )


def _apply_decision(db: Session, request_data: dict[str, Any], approved: bool) -> dict[str, Any]:
    group, session = group_session(db, request_data["group_id"], request_data["session_id"])
    if approved and request_data.get("kind") == "session_description":
        session.description = request_data["description"]
    state = "approved" if approved else "rejected"
    db.add(
        ApprovalEvent(
            course_id=group.course_id,
            entity_id=session.id,
            item="session_plan",
            state=state,
        )
    )
    db.commit()
    return {
        "applied": bool(approved),
        "session_id": session.id,
        "stable_id": session.stable_id,
        "description": session.description,
    }


@router.post("/approvals/requests", status_code=202)
def create_approval_request(request: ApprovalRequestCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    group, session = group_session(db, request.group_id, request.session_id)
    if group.course_id != request.course_id:
        raise HTTPException(404, "Session not found for this group.")
    description = request.description.strip()
    if not description:
        raise HTTPException(422, "Enter the proposed description before requesting approval.")
    payload = {
        "kind": request.kind,
        "course_id": group.course_id,
        "group_id": group.id,
        "session_id": session.id,
        "stable_id": session.stable_id,
        "title": session.title,
        "original": session.description,
        "description": description,
    }
    with trace_workflow("approval_request", db=db, course_id=group.course_id, group_id=group.id, status="awaiting_approval") as trace:
        response = request_approval(payload)
        trace.add_step("approval_interrupt", status="waiting", thread_id=response["thread_id"])
        trace.status = "awaiting_approval"
    return response


@router.get("/approvals/requests/{thread_id}")
def get_approval_request(thread_id: str) -> dict[str, Any]:
    status = approval_status(thread_id)
    if status is None:
        raise HTTPException(404, "Approval request not found.")
    return status


@router.post("/approvals/requests/{thread_id}/decision")
def decide_approval_request(
    thread_id: str,
    decision: ApprovalDecision,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    with trace_workflow("approval_decision", db=db) as trace:
        resolved = resolve_approval(thread_id, approved=decision.approved, note=decision.note)
        if resolved is None:
            trace.status = "not_found"
            raise HTTPException(404, "Approval request not found.")
        trace.course_id = (resolved.get("request") or {}).get("course_id")
        trace.group_id = (resolved.get("request") or {}).get("group_id")
        trace.add_step("approval_gate", status=resolved.get("status") or "ok", approved=decision.approved)
        if resolved.get("already_resolved"):
            trace.status = "already_resolved"
            return resolved
        resolved["applied"] = _apply_decision(db, resolved["request"], decision.approved)
        trace.status = resolved.get("status") or "completed"
    return resolved


@router.get("/ai/status")
def ai_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.ai.embeddings import get_embedding_service
    from app.ai.providers import LLMService
    from app.ai.retrieval.qdrant_store import QdrantVectorStore

    settings = get_ai_settings()
    service = LLMService()
    try:
        embedding = get_embedding_service(settings.embedding).health()
    except Exception as exc:
        embedding = {"available": False, "error": str(exc)[:200]}
    try:
        qdrant = QdrantVectorStore(settings.qdrant).health()
    except Exception as exc:
        qdrant = {"enabled": settings.qdrant.enabled, "reachable": False, "error": str(exc)[:200]}
    return {
        "llm": service.status(),
        "embedding": embedding,
        "qdrant": qdrant,
        "retrieval": {
            "top_k": settings.retrieval.top_k,
            "candidate_k": settings.retrieval.candidate_k,
            "rrf_k": settings.retrieval.rrf_k,
            "dense_enabled": settings.retrieval.dense_enabled,
            "sparse_enabled": settings.retrieval.sparse_enabled,
            "reranker_enabled": settings.retrieval.reranker_enabled,
            "adaptive_enabled": settings.retrieval.adaptive_enabled,
            "query_rewrite_enabled": settings.retrieval.query_rewrite_enabled,
            "query_expansion_enabled": settings.retrieval.query_expansion_enabled,
            "compression_enabled": settings.retrieval.compression_enabled,
            "max_context_tokens": settings.retrieval.max_context_tokens,
            "query_cache_enabled": settings.retrieval.query_cache_enabled,
            "min_score": settings.retrieval.min_score,
            "low_confidence_score": settings.retrieval.low_confidence_score,
        },
        "chunking": {
            "strategy": settings.chunking.strategy,
            "chunk_size": settings.chunking.chunk_size,
            "chunk_overlap": settings.chunking.chunk_overlap,
            "parent_child_retrieval": settings.chunking.parent_child_retrieval,
        },
        "guardrails": {
            "max_question_chars": settings.guardrails.max_question_chars,
            "block_prompt_injection": settings.guardrails.block_prompt_injection,
            "flagged_context_markers": settings.guardrails.flagged_context_markers,
        },
        "langsmith": langsmith_status(settings.observability),
        "workflows": [
            "material_understanding",
            "roadmap_generation",
            "session_planning",
            "session_debrief",
            "teaching_material",
            "progress_analysis",
            "approval_request",
            "approval_decision",
            "assistant_grounded",
            "assistant_conversation",
        ],
    }


@router.get("/ai/runs")
def ai_runs(
    workflow: str | None = None,
    limit: int = 20,
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return recent_runs(db, workflow=workflow, limit=limit)


@router.post("/courses/{course_id}/index-jobs", status_code=202)
def create_index_job(
    course_id: str,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.ai.jobs import enqueue_index_job

    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    return enqueue_index_job(db, course_id, idempotency_key)


@router.get("/ai/operations")
def ai_operations(
    kind: str | None = None,
    status: str | None = None,
    course_id: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    from app.ai.jobs import list_operations

    return list_operations(db, kind=kind, status=status, course_id=course_id, limit=limit)


@router.get("/ai/operations/{operation_id}")
def ai_operation(operation_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.ai.jobs import get_operation

    return get_operation(db, operation_id)


@router.post("/ai/operations/{operation_id}/cancel")
def cancel_ai_operation(operation_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.ai.jobs import request_cancel

    return request_cancel(db, operation_id)


@router.post("/ai/operations/{operation_id}/retry", status_code=202)
def retry_ai_operation(operation_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.ai.jobs import retry_operation

    return retry_operation(db, operation_id)


@router.get("/ai/evaluation/dashboard")
def ai_evaluation_dashboard(
    request: Request,
    date_from: date | None = None,
    date_to: date | None = None,
    workflow: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.ai.evaluation.dashboard import build_dashboard

    return build_dashboard(
        db,
        request=request,
        date_from=date_from,
        date_to=date_to,
        workflow=workflow,
        provider=provider,
        model=model,
    )


__all__ = ["router"]

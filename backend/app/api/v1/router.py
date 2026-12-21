"""Versioned API endpoints for courses, materials, roadmaps, and progress."""

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import anyio
import httpx
from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.ai.chunking import chunk_document, enrich_legacy_pairs, uses_legacy_chunking
from app.ai.config import get_ai_settings
from app.ai.retrieval.indexing import (
    delete_course_vectors,
    delete_material_vectors,
    index_material_best_effort,
)
from app.ingestion import CODE_TYPES, document_chunks, calendar_preview, index_legacy_exports
from app.graph import as_proposal, write_graph, preserve_legacy_fields
from app.db import get_db
from app.models import (
    AIOperation, ApprovalEvent, Course,
    GroupSessionProgress,
    InstructorGroup,
    Material, MaterialChunk,
    RoadmapVersion,
    TeachingSession,
    Topic,
    TopicDependency,
    now_utc,
)
from app.schemas import (
    CourseCreate,
    CourseOut,
    DependencyOut,
    GroupCreate,
    GroupOut,
    MaterialOut,
    ProgressOut,
    ProgressUpdate,
    RoadmapProposal,
    RoadmapVersionOut,
    SessionOut,
    TopicOut,
)
from app.providers import build_default_generator
from app.ai.observability import trace_workflow
from app.ai.workflows.roadmap import run_roadmap_graph
from app.services import (
    GeneratorNotConfigured,
    InvalidRoadmap,
    BatchOutputError,
    MaterialExtractionError,
    OpenAICompatibleRoadmapGenerator,
    RoadmapGenerator,
    extract_document,
    validate_roadmap,
    validate_chunk_references,
    provider_bad_request,
)

logger = logging.getLogger("teachflow")
router = APIRouter()
roadmap_generator: RoadmapGenerator = build_default_generator()
ALLOWED_TYPES = {
    ".pdf": {"application/pdf", "application/octet-stream"},
    ".txt": {"text/plain", "application/octet-stream"},
    ".md": {"text/markdown", "text/plain", "application/octet-stream"},
}
for extension in CODE_TYPES:
    ALLOWED_TYPES[extension] = {"application/octet-stream","text/plain","text/javascript","application/javascript",
                                "application/json","text/x-python","text/typescript","video/mp2t","text/x-java-source"}


@router.post("/api/v1/calendar/preview")
def preview_calendar(file: UploadFile = File(...)):
    body = file.file.read(512_001)
    if len(body) > 512_000:
        raise HTTPException(413, "Schedule exceeds 512 KB.")
    try:
        return calendar_preview(body.decode("utf-8-sig"), Path(file.filename or "").suffix.lower())
    except (UnicodeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


MAX_EXTRACTED_CHARS = 20_000
MAX_CONTEXT_CHARS = 100_000
MAX_CONTEXT_MATERIALS = 30


def get_roadmap_generator() -> RoadmapGenerator:
    """Dependency seam for provider configuration and deterministic tests."""
    return roadmap_generator


@router.get("/health", tags=["operations"])
def health() -> dict[str, str]:
    return {"status": "ok", "service": "teachflow-api"}


@router.get("/health/ready", tags=["operations"])
def readiness(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ready", "database": "connected"}


@router.post("/api/v1/courses", response_model=CourseOut, status_code=201, tags=["courses"])
def create_course(request: CourseCreate, db: Session = Depends(get_db)) -> Course:
    course = Course(**request.model_dump())
    db.add(course)
    db.commit()
    db.refresh(course)
    return course


@router.delete("/api/v1/courses/{course_id}", status_code=204, tags=["courses"])
def delete_course(course_id: str, db: Session = Depends(get_db)) -> None:
    course = db.scalar(
        select(Course).where(Course.id == course_id).options(selectinload(Course.materials))
    )
    if not course:
        raise HTTPException(404, "Course not found.")
    material_names = [
        name
        for material in course.materials
        for name in (material.storage_name, material.extracted_name)
        if name and Path(name).name == name
    ]
    db.delete(course)
    db.commit()
    delete_course_vectors(course_id)
    material_dir = settings.data_dir / "materials"
    for name in material_names:
        try:
            (material_dir / name).unlink(missing_ok=True)
        except OSError:
            logger.exception("Course deleted but material file cleanup failed")

@router.get("/api/v1/courses", response_model=list[CourseOut], tags=["courses"])
def list_courses(db: Session = Depends(get_db)) -> list[Course]:
    return list(db.scalars(select(Course).options(selectinload(Course.groups))).all())


@router.get("/api/v1/courses/{course_id}", response_model=CourseOut, tags=["courses"])
def get_course(course_id: str, db: Session = Depends(get_db)) -> Course:
    course = db.scalar(
        select(Course)
        .where(Course.id == course_id)
        .options(selectinload(Course.groups))
    )
    if not course:
        raise HTTPException(404, "Course not found.")
    return course


@router.put("/api/v1/courses/{course_id}", response_model=CourseOut, tags=["courses"])
def update_course(
    course_id: str, request: CourseCreate, db: Session = Depends(get_db)
) -> Course:
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "Course not found.")
    for key, value in request.model_dump().items():
        setattr(course, key, value)
    db.commit()
    return get_course(course_id, db)


@router.post(
    "/api/v1/courses/{course_id}/groups",
    response_model=GroupOut,
    status_code=201,
    tags=["groups"],
)
def create_group(
    course_id: str, request: GroupCreate, db: Session = Depends(get_db), setup: bool = False
) -> InstructorGroup:
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    group = InstructorGroup(course_id=course_id, **request.model_dump())
    db.add(group)
    try:
        db.flush()
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A group with this name already exists in the course.") from exc
    db.refresh(group)
    return group


@router.post("/api/v1/courses/{course_id}/progress-group", response_model=GroupOut)
def ensure_progress_group(course_id: str, db: Session = Depends(get_db)) -> InstructorGroup:
    """Provision a progress owner for an instructor who skipped group setup."""
    if db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    if not db.get(Course, course_id, with_for_update=True):
        raise HTTPException(404, "Course not found.")
    groups = db.scalars(select(InstructorGroup).where(InstructorGroup.course_id == course_id)).all()
    if len(groups) > 1:
        raise HTTPException(409, "Refresh the roadmap and select the group whose progress you want to update.")
    if groups:
        return groups[0]
    return create_group(course_id, GroupCreate(name="Course group"), db)


@router.get(
    "/api/v1/courses/{course_id}/groups",
    response_model=list[GroupOut],
    tags=["groups"],
)
def list_groups(course_id: str, db: Session = Depends(get_db)) -> list[InstructorGroup]:
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    return list(
        db.scalars(
            select(InstructorGroup)
            .where(InstructorGroup.course_id == course_id)
            .order_by(InstructorGroup.created_at)
        ).all()
    )


@router.delete(
    "/api/v1/courses/{course_id}/groups/{group_id}",
    status_code=204,
    tags=["groups"],
)
def delete_group(
    course_id: str, group_id: str, db: Session = Depends(get_db)
) -> None:
    group = db.get(InstructorGroup, group_id)
    if not group or group.course_id != course_id:
        raise HTTPException(404, "Group not found for this course.")
    db.delete(group)
    db.commit()

@router.put(
    "/api/v1/courses/{course_id}/groups/{group_id}",
    response_model=GroupOut,
    tags=["groups"],
)
def update_group(
    course_id: str,
    group_id: str,
    request: GroupCreate,
    db: Session = Depends(get_db),
) -> InstructorGroup:
    group = db.get(InstructorGroup, group_id)
    if not group or group.course_id != course_id:
        raise HTTPException(404, "Group not found for this course.")
    for key, value in request.model_dump().items():
        setattr(group, key, value)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A group with this name already exists in the course.") from exc
    db.refresh(group)
    return group


def _clean_filename(filename: str | None) -> str:
    name = Path((filename or "unnamed").replace("\\", "/")).name
    return re.sub(r"[\x00-\x1f\x7f]", "", name)[:255] or "unnamed"


def _has_pdf_signature(path: Path) -> bool:
    with path.open("rb") as stream:
        return stream.read(5) == b"%PDF-"


def _material_chunks(extracted: str, extension: str) -> list[MaterialChunk]:
    chunking = get_ai_settings().chunking
    if uses_legacy_chunking(chunking):
        pairs = list(document_chunks(extracted, extension, chunking.chunk_size))
        enriched = enrich_legacy_pairs(pairs, extracted, extension, chunking)
    else:
        drafts = chunk_document(extracted, extension, chunking)
        enriched = [(draft.locator, draft.text, draft.metadata()) for draft in drafts]
    return [
        MaterialChunk(position=index, locator=locator, text=part, **metadata)
        for index, (locator, part, metadata) in enumerate(enriched)
    ]


@router.post(
    "/api/v1/courses/{course_id}/materials",
    response_model=MaterialOut,
    status_code=201,
    tags=["materials"],
)
def upload_material(
    course_id: str,
    file: UploadFile = File(...),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> Material:
    from app.ai.operations import fingerprint, normalize_operation_key

    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    normalized_key = normalize_operation_key(idempotency_key) if idempotency_key is not None else ""
    filename = _clean_filename(file.filename)
    extension = Path(filename).suffix.lower()
    media_type = file.content_type
    storage_root = settings.data_dir / "materials"
    storage_root.mkdir(parents=True, exist_ok=True)
    ident = str(uuid4())
    storage_name = f"{ident}{extension if extension in ALLOWED_TYPES else '.bin'}"
    destination = storage_root / storage_name
    size = 0
    hasher = hashlib.sha256()
    try:
        with destination.open("wb") as output:
            while chunk := file.file.read(64 * 1024):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"File exceeds the {settings.max_upload_bytes}-byte upload limit.",
                    )
                output.write(chunk)
                hasher.update(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        file.file.close()
    content_digest = hasher.hexdigest()
    operation_row: AIOperation | None = None
    operation_fp: str | None = None
    if normalized_key:
        operation_fp = fingerprint(
            {"course_id": course_id, "filename": filename, "content_sha256": content_digest}
        )
        existing_operation = db.get(AIOperation, normalized_key)
        if existing_operation is not None:
            if (
                existing_operation.kind != "material_ingest"
                or existing_operation.course_id != course_id
                or existing_operation.fingerprint != operation_fp
            ):
                destination.unlink(missing_ok=True)
                raise HTTPException(409, "Idempotency-Key was already used for a different request.")
            if existing_operation.status == "completed":
                stored_id = (existing_operation.result or {}).get("material_id")
                stored = db.get(Material, stored_id) if stored_id else None
                if stored is not None and stored.course_id == course_id:
                    destination.unlink(missing_ok=True)
                    return stored
            elif existing_operation.status in {"queued", "running"}:
                destination.unlink(missing_ok=True)
                raise HTTPException(409, "An operation with this Idempotency-Key is already in progress.")
            existing_operation.status = "running"
            existing_operation.progress = 10
            existing_operation.message = "Extracting and indexing material"
            existing_operation.payload = {
                "filename": filename,
                "size_bytes": size,
                "content_sha256": content_digest,
            }
            existing_operation.attempts = (existing_operation.attempts or 0) + 1
            existing_operation.error = None
            existing_operation.finished_at = None
            existing_operation.cancel_requested = False
            existing_operation.started_at = now_utc()
            operation_row = existing_operation
        else:
            operation_row = AIOperation(
                id=normalized_key,
                kind="material_ingest",
                course_id=course_id,
                status="running",
                fingerprint=operation_fp,
                progress=10,
                message="Extracting and indexing material",
                payload={
                    "filename": filename,
                    "size_bytes": size,
                    "content_sha256": content_digest,
                },
                attempts=1,
                cancel_requested=False,
                started_at=now_utc(),
            )
            db.add(operation_row)
        db.commit()

    content_type_ok = extension in ALLOWED_TYPES and (
        not media_type or media_type in ALLOWED_TYPES[extension]
    )
    extracted_name: str | None = None
    error_message: str | None = None
    if not content_type_ok:
        destination.unlink(missing_ok=True)
        storage_name = f"rejected-{ident}"
        processing_state = "unsupported"
        error_message = "Unsupported format. Export DOCX or PPTX to text or a text-based PDF. TXT, Markdown and supported source files are also accepted."
    elif size == 0:
        destination.unlink(missing_ok=True)
        processing_state = "empty"
        error_message = "The uploaded file is empty."
    elif extension == ".pdf" and _has_pdf_signature(destination) is False:
        destination.unlink(missing_ok=True)
        storage_name = f"rejected-{ident}"
        processing_state = "failed"
        error_message = "The uploaded file is not a valid PDF."
    else:
        try:
            extracted, partial = extract_document(destination, extension)
            if not extracted.strip():
                processing_state = "empty"
                error_message = "No extractable text was found in this file."
                destination.unlink(missing_ok=True)
            else:
                extracted_name = f"{ident}.extracted.txt"
                extracted_path = storage_root / extracted_name
                extracted_path.write_text(extracted, encoding="utf-8")
                processing_state = "partial" if partial else "processed"
                if partial:
                    error_message = "PDF extraction was partial; some pages may be missing."
        except (MaterialExtractionError, OSError, ValueError) as exc:
            destination.unlink(missing_ok=True)
            storage_name = f"rejected-{ident}"
            processing_state = "failed"
            error_message = str(exc)[:500]
        except Exception:
            logger.exception("Unexpected document extraction failure (material_id=%s)", ident)
            destination.unlink(missing_ok=True)
            storage_name = f"rejected-{ident}"
            processing_state = "failed"
            error_message = "Document extraction failed unexpectedly."

    if processing_state == "failed" and extracted_name:
        (storage_root / extracted_name).unlink(missing_ok=True)
        extracted_name = None

    material = Material(
        id=ident,
        course_id=course_id,
        filename=filename,
        media_type=media_type,
        size_bytes=size,
        storage_name=storage_name,
        extracted_name=extracted_name,
        status=processing_state,
        error_message=error_message,
    )
    try:
        if extracted_name:
            material.chunks = _material_chunks(extracted, extension)
        db.add(material)
        if operation_row is not None:
            operation_row.status = "completed"
            operation_row.progress = 100
            operation_row.message = "Material processed"
            operation_row.result = {
                "material_id": material.id,
                "course_id": course_id,
                "status": material.status,
                "chunks": len(material.chunks),
            }
            operation_row.finished_at = now_utc()
            db.add(operation_row)
        db.commit()
    except Exception as exc:
        db.rollback()
        if normalized_key:
            try:
                failed = db.get(AIOperation, normalized_key)
                if failed is not None:
                    failed.status = "failed"
                    failed.error = f"{type(exc).__name__}: {exc}"[:500]
                    failed.finished_at = now_utc()
                    db.commit()
            except Exception:
                db.rollback()
        destination.unlink(missing_ok=True)
        if extracted_name:
            (storage_root / extracted_name).unlink(missing_ok=True)
        raise
    db.refresh(material)
    if material.chunks:
        index_material_best_effort(material)
    return material


@router.delete(
    "/api/v1/courses/{course_id}/materials/{material_id}",
    status_code=204,
    tags=["materials"],
)
def delete_material(
    course_id: str, material_id: str, db: Session = Depends(get_db)
) -> None:
    material = db.get(Material, material_id)
    if not material or material.course_id != course_id:
        raise HTTPException(404, "Material not found for this course.")
    material_dir = settings.data_dir / "materials"
    stored_names = (material.storage_name, material.extracted_name)
    db.delete(material)
    db.commit()
    delete_material_vectors(course_id, material_id)
    for storage_name in stored_names:
        if storage_name and Path(storage_name).name == storage_name:
            try:
                (material_dir / storage_name).unlink(missing_ok=True)
            except OSError as exc:
                logger.exception("Material file cleanup failed after metadata deletion")
                raise HTTPException(
                    500,
                    "Material metadata was removed, but stored-file cleanup failed.",
                ) from exc


@router.get(
    "/api/v1/courses/{course_id}/materials",
    response_model=list[MaterialOut],
    tags=["materials"],
)
def list_materials(course_id: str, db: Session = Depends(get_db)) -> list[Material]:
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    index_legacy_exports(db,course_id,settings.data_dir / "materials")
    return list(
        db.scalars(
            select(Material)
            .where(Material.course_id == course_id)
            .order_by(Material.created_at)
        ).all()
    )


def _roadmap_response(version: RoadmapVersion) -> RoadmapVersionOut:
    topics = sorted(version.topics, key=lambda item: item.sort_order)
    sessions = sorted(version.sessions, key=lambda item: item.sort_order)
    session_ids = {s.id: s.stable_id for s in sessions}
    by_internal_id = {topic.id: topic.stable_id for topic in topics}
    return RoadmapVersionOut(
        id=version.id,
        course_id=version.course_id,
        version_number=version.version_number,
        state=version.state,
        warnings=version.warnings,
        approved_at=version.approved_at,
        topics=[TopicOut.model_validate(topic) for topic in topics],
        sessions=[SessionOut.model_validate(session) for session in sessions],
        session_edges=[dict(from_session_id=session_ids[e.from_session_id], to_session_id=session_ids[e.to_session_id],
                            edge_type=e.edge_type, note=e.note) for e in version.session_edges],
        dependencies=[
            DependencyOut(
                prerequisite_topic_id=by_internal_id[edge.prerequisite_topic_id],
                dependent_topic_id=by_internal_id[edge.dependent_topic_id],
            )
            for edge in version.dependencies
        ],
    )


def _get_roadmap(db: Session, roadmap_id: str) -> RoadmapVersion:
    roadmap = db.scalar(
        select(RoadmapVersion)
        .where(RoadmapVersion.id == roadmap_id)
        .options(
            selectinload(RoadmapVersion.topics),
            selectinload(RoadmapVersion.sessions).selectinload(TeachingSession.member_topics),
            selectinload(RoadmapVersion.session_edges),
            selectinload(RoadmapVersion.dependencies),
        )
    )
    if not roadmap:
        raise HTTPException(404, "Roadmap version not found.")
    return roadmap


@router.post(
    "/api/v1/courses/{course_id}/roadmaps/generate",
    response_model=RoadmapVersionOut,
    status_code=201,
    tags=["roadmaps"],
)
def generate_roadmap(
    course_id: str,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    generator: RoadmapGenerator = Depends(get_roadmap_generator),
) -> RoadmapVersionOut:
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "Course not found.")
    if idempotency_key:
        if len(idempotency_key) > 120:
            raise HTTPException(400, "Idempotency-Key cannot exceed 120 characters.")
        existing = db.scalar(
            select(RoadmapVersion).where(
                RoadmapVersion.course_id == course_id,
                RoadmapVersion.idempotency_key == idempotency_key,
            )
        )
        if existing:
            return _roadmap_response(_get_roadmap(db, existing.id))
    index_legacy_exports(db,course_id,settings.data_dir / "materials")
    full_evidence = getattr(generator, "full_evidence", False)
    material_records = list(
        db.scalars(
            select(Material).where(
                Material.course_id == course_id,
                Material.status.in_(("processed", "partial")),
                Material.extracted_name.is_not(None),
            )
            .order_by(Material.created_at.desc())
            .limit(None if full_evidence else MAX_CONTEXT_MATERIALS + 1)
        ).all()
    )
    material_context, chunk_context, context_warnings = [], [], []
    context_chars = 0
    for material in material_records[:None if full_evidence else MAX_CONTEXT_MATERIALS]:
        remaining = min(MAX_EXTRACTED_CHARS, MAX_CONTEXT_CHARS-context_chars)
        has_text = False
        for chunk in material.chunks:
            text = chunk.text if full_evidence else chunk.text[:remaining]
            if text:
                chunk_context.append(dict(id=chunk.id, material_id=material.id, locator=chunk.locator, text=text))
                has_text = True
                context_chars += len(text)
                remaining -= len(text)
            if len(text) < len(chunk.text):
                context_warnings.append(f"{material.filename}: the generation context limit omitted some text.")
                break
        if has_text:
            material_context.append(dict(id=material.id, filename=material.filename))
    groups = list(
        db.scalars(select(InstructorGroup).where(InstructorGroup.course_id == course_id)).all()
    )
    context: dict[str, object] = {
        "course": {
            "name": course.name,
            "description": course.description,
            "learner_level": course.learner_level,
            "learning_goals": course.learning_goals,
        },
        "groups": [
            {
                "name": group.name,
                "schedule_description": group.schedule_description,
                "weekday": group.weekday, "start_time": group.start_time,
                "start_date": group.start_date.isoformat() if group.start_date else None,
                "session_duration_minutes": group.session_duration_minutes,
            }
            for group in groups
        ],
        "materials": material_context,
        "chunks": chunk_context,
        "instructions": (
            "Ground topics in supplied material. Mark inferred topics. Use material "
            "ids only from the supplied materials. Topic dependencies form a DAG."
        ),
    }
    from app.services import roadmap_calls, ROADMAP_CALL_LIMIT
    budget = roadmap_calls.set(iter(range(ROADMAP_CALL_LIMIT)))
    try:
        with trace_workflow("roadmap_generation", db=db, course_id=course_id) as trace:
            trace.record_generator(generator)
            trace.add_step(
                "validate_roadmap_input",
                status="ok",
                materials=len(material_context),
                chunks=len(chunk_context),
            )
            known_material_ids = {material["id"] for material in material_context}
            proposal: RoadmapProposal = run_roadmap_graph(
                generator,
                context,
                known_material_ids=known_material_ids,
                chunk_sources={c["id"]: c["material_id"] for c in chunk_context},
            )

            required_warnings = list(context_warnings)
            if material_context:
                ungrounded = [s.title for s in proposal.sessions if not s.supporting_chunk_ids]
                if ungrounded:
                    required_warnings.append("No material citation for these proposed sessions: " + ", ".join(ungrounded) + ". Review them as inferences.")
            if not material_context:
                required_warnings.append(
                    "No extracted teaching materials were available; verify coverage manually."
                )
            if not groups:
                required_warnings.append(
                    "No instructor groups were provided; confirm session timing after setup."
                )
            if any(material.status == "partial" for material in material_records):
                required_warnings.append(
                    "At least one material was only partially extracted; confirm omitted pages."
                )
            if not full_evidence and len(material_records) > MAX_CONTEXT_MATERIALS:
                required_warnings.append(
                    f"Only the {MAX_CONTEXT_MATERIALS} most recently processed materials were included."
                )
            proposal.warnings = (required_warnings + proposal.warnings)[:30]
            trace.add_step(
                "verify_roadmap_evidence",
                status="ok",
                sessions=len(proposal.sessions),
                warnings=len(proposal.warnings),
            )
    except GeneratorNotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except InvalidRoadmap as exc:
        raise HTTPException(502, f"Roadmap proposal was rejected: {exc}") from exc
    except httpx.HTTPStatusError as exc:
        upstream_status = exc.response.status_code
        guidance = {
            400: (
                "check the model name, API style, and structured-output support"
            ),
            401: "check that LLM_API_KEY is a valid key for the configured provider",
            403: "check that the API key and project can access this model",
            404: "check the provider base URL and model name",
            413: "the roadmap request exceeds the provider size limit after automatic size handling. Your uploads are saved. Shorten the course description or learning goals, or lower ROADMAP_BATCH_BYTES and restart TeachFlow",
            429: "the provider rate limit or quota was reached. Keep your uploads and retry after the provider limit resets",
        }.get(upstream_status, "check the provider status and configuration")
        if upstream_status == 400:
            category = provider_bad_request(exc.response)
            guidance = {
                "invalid_json": "the model failed to produce valid roadmap JSON after a correction attempt. Retry generation or choose another JSON-capable model",
                "model": "the provider rejected the configured model. Check LLM_MODEL against the models enabled for your account and restart TeachFlow",
                "context": "the provider context window was exceeded. Shorten course goals or lower ROADMAP_BATCH_BYTES and restart TeachFlow",
                "format": "this model or endpoint rejected JSON object mode. Select a JSON-capable model and verify LLM_API_STYLE",
                "unknown": "the provider rejected the request without a recognized reason. Check the model and API style; your course and uploads are saved",
            }[category]
            logger.warning("Roadmap provider HTTP 400 category=%s", category)
        retry_after = exc.response.headers.get("Retry-After", "")
        if upstream_status == 429 and retry_after.isdigit() and len(retry_after) < 8:
            guidance += f" (retry after {retry_after} seconds)"
        logger.warning(
            "Roadmap provider rejected the request: upstream_status=%s",
            upstream_status,
        )
        raise HTTPException(
            502,
            f"AI provider returned HTTP {upstream_status}: {guidance}.",
        ) from exc
    except httpx.ReadTimeout as exc:
        raise HTTPException(504, "The provider timed out while returning the roadmap.") from exc
    except httpx.HTTPError as exc:
        logger.warning("Roadmap provider request failed: %s", type(exc).__name__)
        raise HTTPException(
            502,
            "The configured AI provider could not be reached. Check LLM_BASE_URL "
            "and network connectivity.",
        ) from exc

    finally:
        roadmap_calls.reset(budget)

    previous = db.scalar(
        select(RoadmapVersion.version_number)
        .where(RoadmapVersion.course_id == course_id)
        .order_by(RoadmapVersion.version_number.desc())
    )
    roadmap = RoadmapVersion(
        course_id=course_id,
        version_number=(previous or 0) + 1,
        state="draft",
        warnings=proposal.warnings,
        idempotency_key=idempotency_key,
    )
    try:
        db.add(roadmap)
        db.flush()
        write_graph(db, roadmap, proposal)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idempotency_key:
            winner = db.scalar(select(RoadmapVersion).filter_by(course_id=course_id, idempotency_key=idempotency_key))
            if winner:
                return _roadmap_response(winner)
        raise HTTPException(409, "Another version was saved. Retry generation.") from exc
    return _roadmap_response(_get_roadmap(db, roadmap.id))


@router.get(
    "/api/v1/courses/{course_id}/roadmaps/approved",
    response_model=RoadmapVersionOut,
    tags=["roadmaps"],
)
def get_approved_course_roadmap(
    course_id: str, db: Session = Depends(get_db)
) -> RoadmapVersionOut:
    """Return the active approved roadmap for a course, if one exists."""
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    roadmap = db.scalar(
        select(RoadmapVersion)
        .where(
            RoadmapVersion.course_id == course_id,
            RoadmapVersion.state == "approved",
        )
        .order_by(RoadmapVersion.version_number.desc())
    )
    if not roadmap:
        raise HTTPException(404, "No approved roadmap exists for this course.")
    return _roadmap_response(_get_roadmap(db, roadmap.id))


@router.post(
    "/api/v1/courses/{course_id}/roadmaps/draft-from-approved",
    response_model=RoadmapVersionOut,
    status_code=201,
    tags=["roadmaps"],
)
def create_draft_from_approved(course_id: str, db: Session = Depends(get_db)) -> RoadmapVersionOut:
    """Create an editable draft copied from the current approved roadmap."""
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    source = db.scalar(
        select(RoadmapVersion).where(RoadmapVersion.course_id == course_id, RoadmapVersion.state == "approved")
        .order_by(RoadmapVersion.version_number.desc())
        .options(selectinload(RoadmapVersion.topics), selectinload(RoadmapVersion.sessions), selectinload(RoadmapVersion.dependencies))
    )
    if not source:
        raise HTTPException(404, "No approved roadmap exists for this course.")
    latest = db.scalar(select(RoadmapVersion.version_number).where(RoadmapVersion.course_id == course_id).order_by(RoadmapVersion.version_number.desc()).limit(1)) or source.version_number
    draft = RoadmapVersion(course_id=course_id, version_number=latest + 1, state="draft", warnings=list(source.warnings or []))
    try:
        db.add(draft)
        db.flush()
        write_graph(db, draft, as_proposal(_roadmap_response(source)))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Another version was saved. Retry opening the draft.") from exc
    return _roadmap_response(_get_roadmap(db, draft.id))


@router.get(
    "/api/v1/roadmaps/{roadmap_id}",
    response_model=RoadmapVersionOut,
    tags=["roadmaps"],
)
def get_roadmap(roadmap_id: str, db: Session = Depends(get_db)) -> RoadmapVersionOut:
    return _roadmap_response(_get_roadmap(db, roadmap_id))


@router.put(
    "/api/v1/roadmaps/{roadmap_id}",
    response_model=RoadmapVersionOut,
    tags=["roadmaps"],
)
def edit_roadmap(
    roadmap_id: str, proposal: RoadmapProposal, db: Session = Depends(get_db)
) -> RoadmapVersionOut:
    if db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    roadmap = _get_roadmap(db, roadmap_id)
    if roadmap.state != "draft":
        raise HTTPException(409, "Only draft roadmaps can be edited.")
    course_material_ids = set(
        db.scalars(
            select(Material.id).where(
                Material.course_id == roadmap.course_id,
                Material.status.in_(("processed", "partial")),
            )
        ).all()
    )
    try:
        preserve_legacy_fields(proposal,as_proposal(_roadmap_response(roadmap)))
        validate_roadmap(proposal, course_material_ids)
        validate_chunk_references(proposal, dict(db.execute(select(MaterialChunk.id, MaterialChunk.material_id)
                                  .where(MaterialChunk.material_id.in_(course_material_ids))).all()))
    except InvalidRoadmap as exc:
        raise HTTPException(422, str(exc)) from exc
    db.query(TopicDependency).filter_by(roadmap_version_id=roadmap.id).delete()
    db.query(TeachingSession).filter_by(roadmap_version_id=roadmap.id).delete()
    db.query(Topic).filter_by(roadmap_version_id=roadmap.id).delete()
    roadmap.warnings = proposal.warnings
    try:
        write_graph(db, roadmap, proposal)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            422,
            "The roadmap contains conflicting session sequence indexes or identifiers.",
        ) from exc
    db.expire_all()
    return _roadmap_response(_get_roadmap(db, roadmap.id))


def progress_impact(db, roadmap):
    current = {s.stable_id: s for s in roadmap.sessions}
    rows = db.scalars(select(GroupSessionProgress).join(TeachingSession).join(RoadmapVersion)
                      .where(RoadmapVersion.course_id == roadmap.course_id, RoadmapVersion.state == "approved")
                      .order_by(GroupSessionProgress.id))
    impact = []
    for row in rows:
        old = row.session
        new = current.get(old.stable_id)
        goals = old.learning_objectives or old.topic.learning_objectives
        next_goals = (new.learning_objectives or new.topic.learning_objectives) if new else None
        if new is None or goals != next_goals:
            impact.append(dict(group=row.group.name, group_id=row.group_id, title=old.title,
                               session_id=old.id, state=row.state, completed=row.completed_objective_indexes,
                               old_goals=goals, new_goals=next_goals,
                               reason="Objectives changed" if new else "Session removed"))
    token = hashlib.sha256(json.dumps([roadmap.id, impact],sort_keys=True).encode()).hexdigest()
    return dict(impact=impact, token=token)


@router.get("/api/v1/roadmaps/{roadmap_id}/approval-preview")
def approval_preview(roadmap_id: str, db: Session = Depends(get_db)):
    return progress_impact(db, _get_roadmap(db, roadmap_id))


@router.post(
    "/api/v1/roadmaps/{roadmap_id}/approve",
    response_model=RoadmapVersionOut,
    tags=["roadmaps"],
)
def approve_roadmap(roadmap_id: str, confirmation: str | None = None, db: Session = Depends(get_db)) -> RoadmapVersionOut:
    if db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    roadmap = _get_roadmap(db, roadmap_id)
    if roadmap.state != "draft":
        raise HTTPException(409, "Only draft roadmaps can be approved.")
    db.scalar(
        select(Course)
        .where(Course.id == roadmap.course_id)
        .with_for_update()
    )
    approved = db.scalars(
        select(RoadmapVersion)
        .where(
            RoadmapVersion.course_id == roadmap.course_id,
            RoadmapVersion.state == "approved",
        )
        .with_for_update()
        .options(
            selectinload(RoadmapVersion.sessions).selectinload(TeachingSession.topic),
        )
    ).all()

    preview = progress_impact(db, roadmap)
    if preview["impact"] and confirmation != preview["token"]:
        raise HTTPException(409, "Review the current progress impact before approving.")
    # Keep group progress attached to unchanged sessions when a new roadmap
    # version is approved. Stable IDs are the cross-version identity contract.
    new_sessions = {session.stable_id: session for session in roadmap.sessions}
    for previous in approved:
        for old_session in previous.sessions:
            new_session = new_sessions.get(old_session.stable_id)
            if new_session is None:
                continue
            rows = db.scalars(
                select(GroupSessionProgress).where(
                    GroupSessionProgress.session_id == old_session.id
                )
            ).all()
            old_goals = old_session.learning_objectives or old_session.topic.learning_objectives or []
            new_goals = new_session.learning_objectives or new_session.topic.learning_objectives or []
            for progress in rows:
                # Preserve objective indexes only when the goal list is exactly
                # unchanged. If goals changed, keep the session identity but
                # require the instructor to review progress for the new goals.
                if old_goals != new_goals:
                    db.add(GroupSessionProgress(group_id=progress.group_id, session_id=new_session.id, state="upcoming"))
                    continue
                progress.session_id = new_session.id
        previous.state = "superseded"
    db.flush()
    roadmap.state = "approved"
    db.add(ApprovalEvent(course_id=roadmap.course_id,entity_id=roadmap.id,item="roadmap",state="approved"))
    roadmap.approved_at = datetime.now(timezone.utc)
    db.commit()
    return _roadmap_response(_get_roadmap(db, roadmap.id))


@router.put(
    "/api/v1/groups/{group_id}/sessions/{session_id}/progress",
    response_model=ProgressOut,
    tags=["progress"],
)
def update_group_progress(
    group_id: str,
    session_id: str,
    request: ProgressUpdate,
    db: Session = Depends(get_db),
) -> GroupSessionProgress:
    if db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    group = db.get(InstructorGroup, group_id)
    session = db.get(TeachingSession, session_id)
    roadmap = db.get(RoadmapVersion, session.roadmap_version_id) if session else None
    if not group or not session or not roadmap or group.course_id != roadmap.course_id:
        raise HTTPException(404, "Group or session not found for this course.")
    if roadmap.state != "approved":
        raise HTTPException(409, "Progress can only be recorded for an approved roadmap.")
    objectives = session.learning_objectives or session.topic.learning_objectives or []
    indexes = request.completed_objective_indexes
    if indexes is None and request.state is None:
        raise HTTPException(422, "Provide a state or completed objective indexes.")
    if indexes is not None:
        if any(index >= len(objectives) for index in indexes):
            raise HTTPException(422, "A completed objective index is outside this session's goals.")
        state_value = "upcoming" if not indexes else ("completed" if len(indexes) == len(objectives) else "in_progress")
    else:
        state_value = request.state
    progress = db.scalar(
        select(GroupSessionProgress).where(
            GroupSessionProgress.group_id == group_id,
            GroupSessionProgress.session_id == session_id,
        )
    )
    if progress is None:
        progress = GroupSessionProgress(
            group_id=group_id, session_id=session_id, state=state_value
        )
        db.add(progress)
    if indexes is not None:
        progress.completed_objective_indexes = indexes
    elif state_value == "completed":
        progress.completed_objective_indexes = list(range(len(objectives)))
    elif state_value == "upcoming":
        progress.completed_objective_indexes = []
    progress.state = state_value
    progress.completed_at = datetime.now(timezone.utc) if state_value == "completed" else None
    db.commit()
    db.refresh(progress)
    return progress


@router.get(
    "/api/v1/groups/{group_id}/progress",
    response_model=list[ProgressOut],
    tags=["progress"],
)
def list_group_progress(
    group_id: str, db: Session = Depends(get_db)
) -> list[GroupSessionProgress]:
    if not db.get(InstructorGroup, group_id):
        raise HTTPException(404, "Group not found.")
    active_session_ids = select(TeachingSession.id).join(
        RoadmapVersion, TeachingSession.roadmap_version_id == RoadmapVersion.id
    ).where(RoadmapVersion.state == "approved")
    return list(
        db.scalars(
            select(GroupSessionProgress)
            .where(
                GroupSessionProgress.group_id == group_id,
                GroupSessionProgress.session_id.in_(active_session_ids),
            )
            .order_by(GroupSessionProgress.created_at)
        ).all()
    )

@router.get("/api/v1/courses/{course_id}/roadmaps")
def versions(course_id: str, db: Session = Depends(get_db)):
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    rows = db.scalars(select(RoadmapVersion).filter_by(course_id=course_id).order_by(RoadmapVersion.version_number.desc()))
    return [dict(id=r.id, version_number=r.version_number, state=r.state, approved_at=r.approved_at) for r in rows]


@router.get("/api/v1/roadmaps/{roadmap_id}/diff/{other_id}")
def diff_versions(roadmap_id: str, other_id: str, db: Session = Depends(get_db)):
    first, second = (_get_roadmap(db, key) for key in (roadmap_id, other_id))
    if first.course_id != second.course_id:
        raise HTTPException(422, "Versions must belong to the same course.")
    a, b = (as_proposal(_roadmap_response(row)) for row in (first, second))

    def changes(before, after, key):
        left, right = ({key(x): x for x in items} for items in (before, after))
        return dict(added=[right[k] for k in sorted(right.keys()-left.keys())],
                    removed=[left[k] for k in sorted(left.keys()-right.keys())],
                    changed=[dict(before=left[k], after=right[k]) for k in sorted(right.keys() & left.keys()) if left[k] != right[k]])

    def ordered_sessions(plan):
        return [dict(session.model_dump(), sort_order=position) for position, session in enumerate(plan.sessions)]

    return dict(sessions=changes(ordered_sessions(a), ordered_sessions(b), lambda s: s["id"]),
                links=changes(a.session_edges, b.session_edges, lambda e: (e.from_session_id, e.to_session_id, e.edge_type)))

@router.delete("/api/v1/roadmaps/{roadmap_id}", status_code=204)
def discard_roadmap(roadmap_id: str, db: Session = Depends(get_db)):
    draft = _get_roadmap(db, roadmap_id)
    if draft.state != "draft":
        raise HTTPException(409, "Only a draft roadmap can be discarded.")
    db.add(ApprovalEvent(course_id=draft.course_id, entity_id=draft.id, item="roadmap", state="discarded"))
    db.delete(draft)
    db.commit()

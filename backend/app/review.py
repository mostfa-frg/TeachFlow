"""Local transcript evidence, editable proposals and explicit approval transitions."""

import os
from pathlib import Path
from typing import Literal

import httpx
import anyio
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1.router import get_roadmap_generator
from app.db import get_db
from app.models import (
    ApprovalEvent,
    DeletedTranscriptImport,
    FollowUp,
    InstructorGroup,
    SessionReview,
    UpdateFinding,
    TeachingSession,
)
from app.subtitles import SUBTITLE_FORMATS, cues, decode_transcript
from app.services import GeneratorNotConfigured, InvalidRoadmap
from app.ai.workflows.common import WorkflowOutputError
from app.ai.workflows.debrief import run_debrief_workflow
from app.ai.workflows.teaching_material import run_teaching_material_workflow
from app.workspace import group_session

router = APIRouter(prefix="/api/v1")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(Strict):
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, gt=0)
    occurrence: int = Field(default=1, ge=1, le=100000)
    snippet: str = Field(min_length=1, max_length=2000)


class Finding(Strict):
    reason: str = Field(default="", max_length=600)
    objective_index: int = Field(ge=0)
    status: Literal["covered", "partial", "not observed", "unclear"]
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence] = Field(max_length=10)


class GeneratedFinding(Finding):
    reason: str = Field(min_length=1, max_length=600, pattern=r"\S")


class GeneratedCoverage(Strict):
    findings: list[GeneratedFinding] = Field(max_length=20)


class Coverage(Strict):
    findings: list[Finding] = Field(max_length=20)


class PackageDraft(Strict):
    summary: str = Field(min_length=1, max_length=5000)
    recap: str = Field(min_length=1, max_length=5000)
    homework: str = Field(min_length=1, max_length=5000)
    group_message: str = Field(min_length=1, max_length=5000)


class ItemEdit(Strict):
    text: str = Field(max_length=5000)
    approve: bool = False


def begin_edit(db):
    # Serialize decisions before reading the current JSON fields in SQLite.
    if db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))


def get_record(db, model, key):
    row = db.get(model, key)
    if not row:
        raise HTTPException(404, "Record not found.")
    return row


def objectives(session):
    return session.learning_objectives or session.topic.learning_objectives


def verify_findings(result, goals, transcript):
    if sorted(f.objective_index for f in result.findings) != list(range(len(goals))):
        raise ValueError("Include one finding per planned objective.")
    for f in result.findings:
        if not f.evidence and f.status in ("covered", "partial"):
            raise ValueError("Coverage requires a transcript excerpt.")
        for evidence in f.evidence:
            if (
                evidence.start is None or evidence.end is None or evidence.end > len(transcript)
                or transcript[evidence.start : evidence.end] != evidence.snippet
            ):
                raise ValueError(
                    "Evidence must match the transcript at the specified character offsets."
                )
    return [
        f.model_dump() for f in sorted(result.findings, key=lambda f: f.objective_index)
    ]


def review_json(row, db):
    session = db.get(TeachingSession, row.session_id)
    return dict(
        id=row.id,
        group_id=row.group_id,
        session_id=row.session_id,
        created_at=row.created_at,
        title=session.title,
        objectives=objectives(session),
        filename=row.filename,
        transcript=row.transcript,
        cues=cues(row.transcript) if Path(row.filename).suffix.lower() in SUBTITLE_FORMATS else [],
        mode=row.mode,
        findings=row.findings,
        state=row.state,
    )


def package_json(row):
    return dict(
        id=row.id,
        review_id=row.review_id,
        created_at=row.created_at,
        mode=row.mode,
        state=row.state,
        items=row.items,
    )


def log_change(db, review, entity, item, state):
    course = db.get(InstructorGroup, review.group_id).course_id
    db.add(ApprovalEvent(course_id=course, entity_id=entity, item=item, state=state))


def structured(generator, context, schema, instructions):
    try:
        answer = anyio.run(generator.generate_structured, context, schema, instructions)
        return schema.model_validate(answer)
    except GeneratorNotConfigured:
        return None
    except (httpx.HTTPError, InvalidRoadmap, ValidationError) as exc:
        raise HTTPException(
            502, "Provider response unavailable or invalid. Retry the request."
        ) from exc


@router.post("/groups/{group_id}/sessions/{session_id}/reviews", status_code=201)
def upload_review(
    group_id: str,
    session_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    generator=Depends(get_roadmap_generator),
):
    _, session = group_session(db, group_id, session_id)
    filename = Path(file.filename or "").name
    transcript = decode_transcript(filename, file.file.read(100_001))
    lookup = select(SessionReview).filter_by(
        group_id=group_id, session_id=session_id, transcript=transcript
    ).order_by(SessionReview.created_at, SessionReview.id).limit(1)

    def existing_response(row):
        return {**review_json(row, db), "notice": "This transcript already has a review. Opened the existing review."}

    existing = db.scalar(lookup)
    if existing:
        return existing_response(existing)
    generated = None
    notice = ""
    goals = objectives(session)
    try:
        generated = run_debrief_workflow(
            generator,
            objectives=goals,
            transcript=transcript,
            schema=GeneratedCoverage,
            db=db,
            group_id=group_id,
            session_id=session_id,
        )
    except WorkflowOutputError as exc:
        notice = "The provider could not supply valid findings. Review the transcript in this manual draft."


    # Serialize the final check and write after the potentially slow network call.
    db.rollback()
    begin_edit(db)
    existing = db.scalar(lookup)
    if existing:
        return existing_response(existing)
    try:
        row = save_transcript(db, group_id, session, filename, transcript, generated)
    except HTTPException as exc:
        if exc.status_code != 502 or generated is None:
            raise
        row = save_transcript(db, group_id, session, filename, transcript)
        notice = "The proposed findings did not match the session objectives. Review this manual draft."
    return {**review_json(row, db), "notice": notice}


def save_transcript(db, group_id, session, filename, transcript, generated=None, import_key=None):
    goals = objectives(session)
    if generated:
        for finding in generated.findings:
            located = []
            for quote in finding.evidence:
                start = -len(quote.snippet)
                for _ in range(quote.occurrence):
                    start = transcript.find(quote.snippet, start + len(quote.snippet))
                    if start < 0:
                        break
                if start >= 0:
                    quote.start, quote.end = start, start + len(quote.snippet)
                    located.append(quote)
            finding.evidence = located
            if not located and finding.status in ("covered", "partial"):
                finding.status, finding.confidence = "unclear", 0
                finding.reason = "The proposed quote could not be located in the transcript."
    result = generated or Coverage(
        findings=[
            Finding(objective_index=i, status="unclear", confidence=0, evidence=[])
            for i in range(len(goals))
        ]
    )
    try:
        findings = verify_findings(result, goals, transcript)
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    row = SessionReview(
        group_id=group_id,
        session_id=session.id,
        import_key=import_key,
        filename=filename[:255],
        transcript=transcript,
        findings=findings,
        mode="ai" if generated else "manual",
    )
    db.add(row)
    db.flush()
    log_change(db, row, row.id, "review", "draft")
    db.commit()
    return row


@router.get("/reviews/{key}")
def get_review(key: str, db: Session = Depends(get_db)):
    return review_json(get_record(db, SessionReview, key), db)


@router.put("/reviews/{key}")
def update_review(key: str, payload: Coverage, db: Session = Depends(get_db)):
    begin_edit(db)
    row = get_record(db, SessionReview, key)
    if row.state != "draft":
        raise HTTPException(409, "This review is already approved.")
    try:
        row.findings = verify_findings(
            payload, objectives(db.get(TeachingSession, row.session_id)), row.transcript
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    log_change(db, row, key, "review", "edited")
    db.commit()
    return review_json(row, db)


@router.post("/reviews/{key}/approve")
def approve_review(key: str, confirmed: Coverage, db: Session = Depends(get_db)):
    begin_edit(db)
    row = get_record(db, SessionReview, key)
    if confirmed != Coverage(findings=row.findings):
        raise HTTPException(409, "Confirm every current finding before approving.")
    if row.state == "draft":
        row.state = "approved"
        log_change(db, row, key, "review", "approved")
        db.commit()
    return review_json(row, db)


@router.post("/reviews/{key}/package")
def create_package(
    key: str, db: Session = Depends(get_db), generator=Depends(get_roadmap_generator)
):
    row = get_record(db, SessionReview, key)
    if row.state != "approved":
        raise HTTPException(409, "Approve the review before drafting follow-up.")
    existing = db.scalar(select(FollowUp).filter_by(review_id=key))
    if existing:
        return package_json(existing)
    approved_findings = row.findings
    generated = None
    if not row.import_key:
        session = db.get(TeachingSession, row.session_id)
        try:
            generated = run_teaching_material_workflow(
                generator,
                session=session.title,
                objectives=objectives(session),
                findings=row.findings,
                schema=PackageDraft,
                db=db,
                group_id=row.group_id,
            )
        except WorkflowOutputError as exc:
            raise HTTPException(
                502, "Provider response unavailable or invalid. Retry the request."
            ) from exc
    db.rollback()
    begin_edit(db)
    row = get_record(db, SessionReview, key)
    if row.state != "approved" or row.findings != approved_findings:
        raise HTTPException(409, "The review changed while drafting. Recheck the findings.")
    existing = db.scalar(select(FollowUp).filter_by(review_id=key))
    if existing:
        return package_json(existing)
    values = (
        generated.model_dump()
        if generated
        else dict.fromkeys(PackageDraft.model_fields, "")
    )
    package = FollowUp(
        review_id=key,
        mode="ai" if generated else "manual",
        items={k: dict(text=v, state="draft") for k, v in values.items()},
    )
    db.add(package)
    try:
        db.flush()
        log_change(db, row, package.id, "package", "draft")
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(FollowUp).filter_by(review_id=key))
        if not existing:
            raise
        return package_json(existing)
    return package_json(package)


@router.get("/packages/{key}")
def get_package(key: str, db: Session = Depends(get_db)):
    return package_json(get_record(db, FollowUp, key))


@router.put("/packages/{key}/items/{item}")
def edit_item(key: str, item: str, request: ItemEdit, db: Session = Depends(get_db)):
    begin_edit(db)
    row = get_record(db, FollowUp, key)
    if item not in row.items:
        raise HTTPException(404, "Unknown package item.")
    if row.items[item]["state"] == "approved":
        if request.approve and request.text == row.items[item]["text"]:
            return package_json(row)
        raise HTTPException(409, "This item is already approved.")
    if request.approve and not request.text.strip():
        raise HTTPException(422, "Enter a draft before approving it.")
    review = db.get(SessionReview, row.review_id)
    if review.state != "approved":
        raise HTTPException(409, "Approve the reopened review before editing its package.")
    state = "approved" if request.approve else "draft"
    row.items = {**row.items, item: dict(text=request.text, state=state)}
    log_change(db, review, key, item, "approved" if request.approve else "edited")
    if all(v["state"] == "approved" for v in row.items.values()):
        row.state = "approved"
        log_change(db, review, key, "package", "approved")
    db.commit()
    return package_json(row)


def transcript_folder(db, group_id, session_id, prepare=False):
    group, session = group_session(db, group_id, session_id)
    setting = os.getenv("TRANSCRIPT_WATCH_DIR")
    info = dict(group=group.name, session=session.title, path=None, state="disabled")
    if not setting:
        if prepare:
            raise HTTPException(409, "Set TRANSCRIPT_WATCH_DIR and restart TeachFlow first.")
        return info
    root = Path(setting).resolve()
    if not root.is_dir():
        if prepare:
            raise HTTPException(409, "Create the configured transcript inbox first.")
        return dict(info, state="missing", path=str(root))
    folder = root
    for part in (group.id, session.id):
        folder = folder / part
        if folder.resolve() != folder or (folder.exists() and not folder.is_dir()):
            raise HTTPException(409, "The session inbox must use regular folders.")
        if prepare:
            try:
                folder.mkdir(exist_ok=True)
            except OSError as exc:
                raise HTTPException(409, "TeachFlow could not create the folder. Check inbox write permissions.") from exc
    return dict(info, path=str(folder), state="ready" if folder.is_dir() else "unprepared")


@router.get("/groups/{group_id}/sessions/{session_id}/transcript-folder")
def folder_status(group_id: str, session_id: str, db: Session = Depends(get_db)):
    return transcript_folder(db, group_id, session_id)


@router.post("/groups/{group_id}/sessions/{session_id}/transcript-folder")
def prepare_folder(group_id: str, session_id: str, db: Session = Depends(get_db)):
    return transcript_folder(db, group_id, session_id, prepare=True)


@router.get("/groups/{group_id}/sessions/{session_id}/reviews")
def session_reviews(group_id: str, session_id: str, db: Session = Depends(get_db)):
    group_session(db, group_id, session_id)
    rows = db.scalars(
        select(SessionReview)
        .filter_by(group_id=group_id, session_id=session_id)
        .order_by(SessionReview.created_at.desc())
    )
    return [dict(id=r.id, state=r.state, filename=r.filename) for r in rows]


@router.get("/courses/{course_id}/history")
def history(course_id: str, db: Session = Depends(get_db)):
    rows = db.scalars(
        select(ApprovalEvent)
        .filter_by(course_id=course_id)
        .order_by(ApprovalEvent.timestamp)
    )
    events = [
        dict(id=r.entity_id, item=r.item, state=r.state, timestamp=r.timestamp)
        for r in rows
    ]
    for row in db.scalars(select(UpdateFinding).where(
        UpdateFinding.course_id == course_id, UpdateFinding.decided_at.is_not(None)
    )):
        events.append(dict(id=row.id, item="Update: " + row.title, state=row.state,
                           timestamp=row.decided_at, evidence=row.evidence, source_url=row.source_url,
                           fetched_at=row.fetched_at))
    return sorted(events, key=lambda event: event["timestamp"].isoformat())


def reopen_package_items(bundle):
    bundle.items = {key:dict(item, state="draft") for key,item in bundle.items.items()}
    bundle.state = "draft"


@router.post("/packages/{key}/reopen")
def reopen_package(key: str, db: Session = Depends(get_db)):
    begin_edit(db)
    bundle = get_record(db, FollowUp, key)
    reopen_package_items(bundle)
    log_change(db, db.get(SessionReview,bundle.review_id), key, "package", "reopened")
    db.commit()
    return package_json(bundle)


@router.post("/reviews/{key}/reopen")
def reopen_review(key: str, db: Session = Depends(get_db)):
    begin_edit(db)
    review = get_record(db, SessionReview, key)
    bundle = db.scalar(select(FollowUp).filter_by(review_id=key))
    if bundle:
        reopen_package_items(bundle)
        log_change(db, review, bundle.id, "package", "reopened")
    review.state = "draft"
    log_change(db, review, key, "review", "reopened")
    db.commit()
    return review_json(review, db)


@router.delete("/packages/{key}", status_code=204)
def delete_package(key: str, db: Session = Depends(get_db)):
    begin_edit(db)
    bundle = get_record(db, FollowUp, key)
    log_change(db, db.get(SessionReview,bundle.review_id), key, "package", "deleted")
    db.delete(bundle)
    db.commit()


@router.delete("/reviews/{key}", status_code=204)
def delete_review(key: str, db: Session = Depends(get_db)):
    begin_edit(db)
    review = get_record(db, SessionReview, key)
    if review.import_key:
        db.add(DeletedTranscriptImport(import_key=review.import_key, group_id=review.group_id))
    log_change(db, review, key, "review", "deleted")
    db.delete(review)
    db.commit()

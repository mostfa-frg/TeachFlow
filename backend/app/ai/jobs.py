"""Durable in-process background AI operations backed by the existing database.

Long-running work (bulk indexing, embedding backfills) runs on a bounded
ThreadPoolExecutor and reports progress through ``ai_operations`` rows. No
external queue is required for the single-process TeachFlow deployment; stale
rows are marked interrupted on startup and can be retried safely.
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from typing import Any, Callable
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.operations import (
    ACTIVE_STATUSES,
    fingerprint,
    normalize_operation_key,
    operation_info,
)
from app.db import SessionLocal
from app.models import AIOperation, now_utc

logger = logging.getLogger("teachflow.ai.jobs")

_lock = Lock()
_active: set[str] = set()
_executor: ThreadPoolExecutor | None = None


class JobCancelled(Exception):
    """Raised cooperatively inside a running job when cancellation is requested."""


class JobContext:
    def __init__(self, operation_id: str, sessions: Callable[[], Session] | None = None) -> None:
        self.operation_id = operation_id
        self._sessions = sessions or SessionLocal

    def progress(self, percent: int, message: str = "") -> None:
        self.check_cancelled()
        with self._sessions() as db:
            row = db.get(AIOperation, self.operation_id)
            if row is None:
                return
            row.progress = max(0, min(100, int(percent)))
            if message:
                row.message = str(message)[:500]
            db.commit()

    def _cancel_requested(self) -> bool:
        with self._sessions() as db:
            row = db.get(AIOperation, self.operation_id)
            return bool(row and row.cancel_requested)

    def check_cancelled(self) -> None:
        if self._cancel_requested():
            raise JobCancelled()

    def cancelled(self) -> bool:
        return self._cancel_requested()


def _max_workers() -> int:
    try:
        value = int(os.getenv("AI_JOBS_MAX_WORKERS", "2") or 2)
    except ValueError:
        value = 2
    return max(1, min(8, value))


def get_executor() -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=_max_workers(), thread_name_prefix="teachflow-job"
            )
        return _executor


def _safe_error(exc: BaseException) -> str:
    if isinstance(exc, HTTPException):
        return str(exc.detail)[:500]
    return f"{type(exc).__name__}: {exc}"[:500]


def _run_bulk_index(course_id: str, context: JobContext) -> dict[str, Any]:
    from app.ai.observability import trace_workflow
    from app.ai.retrieval.indexing import backfill_course

    with SessionLocal() as db:
        context.check_cancelled()

        def report(position: int, total: int, message: str) -> None:
            percent = 5 if not total else 5 + int(90 * position / total)
            context.progress(percent, message)

        with trace_workflow("bulk_index", db=db, course_id=course_id, request_id=context.operation_id) as trace:
            result = backfill_course(db, course_id, progress_callback=report)
            trace.add_step(
                "bulk_index",
                status="ok",
                documents=result.get("documents"),
                chunks_indexed=result.get("chunks_indexed"),
            )
        context.check_cancelled()
        return result


RUNNERS: dict[str, Callable[[str | None, dict[str, Any], JobContext], dict[str, Any]]] = {}


def register_runner(kind: str, runner: Callable[[str | None, dict[str, Any], JobContext], dict[str, Any]]) -> None:
    RUNNERS[kind] = runner


def _runner_for(kind: str, course_id: str | None, payload: dict[str, Any]) -> Callable[[JobContext], dict[str, Any]]:
    if kind == "bulk_index":
        if not course_id:
            raise HTTPException(409, "Bulk indexing requires a course.")
        return lambda context: _run_bulk_index(course_id, context)
    runner = RUNNERS.get(kind)
    if runner is None:
        raise HTTPException(409, f"Unsupported operation kind: {kind}.")
    return lambda context: runner(course_id, payload, context)


def _finish(operation_id: str, status: str, *, message: str = "", result: Any = None, error: str | None = None) -> None:
    with SessionLocal() as db:
        row = db.get(AIOperation, operation_id)
        if row is None:
            return
        row.status = status
        row.finished_at = now_utc()
        if message:
            row.message = message[:500]
        if result is not None:
            row.result = result
        if error is not None:
            row.error = error[:500]
        if status == "completed":
            row.progress = 100
        db.commit()


def execute_operation(operation_id: str, runner: Callable[[JobContext], dict[str, Any]]) -> None:
    """Worker entrypoint; exposed for deterministic tests and crash recovery."""
    try:
        with SessionLocal() as db:
            row = db.get(AIOperation, operation_id)
            if row is None:
                return
            if row.status in {"cancelled", "completed"}:
                return
            if row.cancel_requested:
                row.status = "cancelled"
                row.finished_at = now_utc()
                row.message = "Cancelled before start"
                db.commit()
                return
            row.status = "running"
            row.attempts = (row.attempts or 0) + 1
            row.started_at = now_utc()
            row.finished_at = None
            row.error = None
            row.message = "Running"
            row.progress = max(row.progress or 0, 1)
            db.commit()
        context = JobContext(operation_id)
        try:
            result = runner(context)
        except JobCancelled:
            _finish(operation_id, "cancelled", message="Cancelled by request")
        except Exception as exc:
            logger.exception("AI operation %s failed", operation_id)
            _finish(operation_id, "failed", message="Operation failed", error=_safe_error(exc))
        else:
            _finish(
                operation_id,
                "completed",
                message="Completed",
                result=result if isinstance(result, dict) else {"value": result},
            )
    finally:
        with _lock:
            _active.discard(operation_id)


def submit_operation(operation_id: str, *, kind: str, course_id: str | None, payload: dict[str, Any]) -> bool:
    runner = _runner_for(kind, course_id, payload)
    with _lock:
        if operation_id in _active:
            return False
        _active.add(operation_id)
        executor = get_executor()
    try:
        executor.submit(execute_operation, operation_id, runner)
    except Exception:
        with _lock:
            _active.discard(operation_id)
        raise
    return True


def enqueue_operation(
    db: Session,
    *,
    kind: str,
    course_id: str | None,
    payload: dict[str, Any] | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """Create (or replay) an operation and submit it to the worker pool."""
    payload = dict(payload or {})
    normalized = normalize_operation_key(key)
    fp = fingerprint({"kind": kind, "course_id": course_id, "payload": payload})
    operation_id = normalized or f"{kind}:{uuid4().hex}"
    # Validate the runner kind before persisting so unsupported requests fail fast.
    _runner_for(kind, course_id, payload)
    row = db.get(AIOperation, operation_id)
    if row is not None:
        if row.kind != kind or row.course_id != course_id or row.fingerprint != fp:
            raise HTTPException(409, "Idempotency-Key was already used for a different request.")
        if row.status == "completed":
            return {**operation_info(row), "replayed": True}
        with _lock:
            running = operation_id in _active
        if running or row.status in ACTIVE_STATUSES:
            return {**operation_info(row), "replayed": True}
        row.status = "queued"
        row.progress = 0
        row.message = "Waiting to retry"
        row.error = None
        row.result = None
        row.cancel_requested = False
        row.finished_at = None
        db.commit()
    else:
        row = AIOperation(
            id=operation_id,
            kind=kind,
            course_id=course_id,
            status="queued",
            fingerprint=fp,
            progress=0,
            message="Waiting to start",
            payload=payload,
            attempts=0,
            cancel_requested=False,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.get(AIOperation, operation_id)
            if existing is None:
                raise
            return {**operation_info(existing), "replayed": True}
    submit_operation(operation_id, kind=kind, course_id=course_id, payload=payload)
    db.refresh(row)
    return {**operation_info(row), "replayed": False}


def enqueue_index_job(db: Session, course_id: str, key: str | None = None) -> dict[str, Any]:
    return enqueue_operation(db, kind="bulk_index", course_id=course_id, payload={"course_id": course_id}, key=key)


def get_operation(db: Session, operation_id: str) -> dict[str, Any]:
    row = db.get(AIOperation, operation_id)
    if row is None:
        raise HTTPException(404, "Operation not found.")
    return operation_info(row)


def list_operations(
    db: Session,
    *,
    kind: str | None = None,
    status: str | None = None,
    course_id: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    statement = select(AIOperation).order_by(AIOperation.created_at.desc()).limit(max(1, min(200, limit)))
    if kind:
        statement = statement.where(AIOperation.kind == kind)
    if status:
        statement = statement.where(AIOperation.status == status)
    if course_id:
        statement = statement.where(AIOperation.course_id == course_id)
    return [operation_info(row) for row in db.scalars(statement).all()]


def request_cancel(db: Session, operation_id: str) -> dict[str, Any]:
    row = db.get(AIOperation, operation_id)
    if row is None:
        raise HTTPException(404, "Operation not found.")
    if row.status in {"completed", "failed", "cancelled"}:
        return operation_info(row)
    if row.status in {"queued", "interrupted"}:
        row.status = "cancelled"
        row.cancel_requested = True
        row.finished_at = now_utc()
        row.message = "Cancelled before start"
        db.commit()
        return operation_info(row)
    row.cancel_requested = True
    row.message = "Cancellation requested"
    db.commit()
    return operation_info(row)


def retry_operation(db: Session, operation_id: str) -> dict[str, Any]:
    row = db.get(AIOperation, operation_id)
    if row is None:
        raise HTTPException(404, "Operation not found.")
    if row.status == "completed":
        return {**operation_info(row), "replayed": True}
    with _lock:
        if operation_id in _active:
            raise HTTPException(409, "Operation is already running.")
    _runner_for(row.kind, row.course_id, row.payload or {})
    row.status = "queued"
    row.progress = 0
    row.message = "Waiting to retry"
    row.error = None
    row.cancel_requested = False
    row.finished_at = None
    db.commit()
    submit_operation(operation_id, kind=row.kind, course_id=row.course_id, payload=row.payload or {})
    db.refresh(row)
    return {**operation_info(row), "replayed": False}


def interrupt_stale_operations() -> int:
    """Mark jobs left queued/running by a previous process as interrupted."""
    message = "TeachFlow restarted. Retry this operation to continue safely."
    with SessionLocal.begin() as db:
        if not inspect(db.connection()).has_table("ai_operations"):
            return 0
        result = db.execute(
            update(AIOperation)
            .where(AIOperation.status.in_(["queued", "running"]))
            .values(
                status="interrupted",
                message=message,
                cancel_requested=False,
                finished_at=now_utc(),
            )
        )
        return int(result.rowcount or 0)


def reset_jobs_for_tests() -> None:
    """Release in-memory tracking between tests."""
    with _lock:
        _active.clear()


__all__ = [
    "JobCancelled",
    "JobContext",
    "enqueue_index_job",
    "enqueue_operation",
    "execute_operation",
    "get_executor",
    "get_operation",
    "interrupt_stale_operations",
    "list_operations",
    "register_runner",
    "request_cancel",
    "reset_jobs_for_tests",
    "retry_operation",
    "submit_operation",
]

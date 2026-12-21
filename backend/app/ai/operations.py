"""Idempotent operation tracking for side-effecting AI and ingestion actions."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import AIOperation, now_utc

OPERATION_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")
ACTIVE_STATUSES = {"queued", "running"}
RETRYABLE_STATUSES = {"failed", "interrupted", "cancelled"}
TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def normalize_operation_key(value: str | None, *, required: bool = False) -> str:
    if value is None:
        if required:
            raise HTTPException(400, "Idempotency-Key header is required.")
        return ""
    key = value.strip()
    if not key:
        raise HTTPException(400, "Idempotency-Key cannot be empty.")
    if not OPERATION_KEY_RE.match(key):
        raise HTTPException(
            400,
            "Idempotency-Key must be 1-120 characters of letters, digits, dot, underscore, colon or hyphen.",
        )
    return key


def fingerprint(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def operation_info(row: AIOperation) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "course_id": row.course_id,
        "status": row.status,
        "progress": row.progress or 0,
        "message": row.message or "",
        "result": row.result,
        "error": row.error,
        "attempts": row.attempts or 0,
        "cancel_requested": bool(row.cancel_requested),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def _mark_failed(db: Session, key: str, message: str) -> None:
    row = db.get(AIOperation, key)
    if row is None:
        return
    row.status = "failed"
    row.error = message[:500]
    row.message = "Operation failed"
    row.finished_at = now_utc()
    try:
        db.commit()
    except Exception:  # pragma: no cover - telemetry must not mask the original failure
        db.rollback()


def run_idempotent(
    db: Session,
    *,
    key: str | None,
    kind: str,
    course_id: str | None,
    payload: Any,
    fn: Callable[[], Any],
) -> tuple[Any, dict[str, Any], bool]:
    """Run ``fn`` at most once per Idempotency-Key and replay stored results.

    Returns ``(result, operation, replayed)``. A key reused with a different kind,
    course or payload is rejected instead of silently returning stale data.
    """
    normalized = normalize_operation_key(key)
    if not normalized:
        return fn(), {}, False
    fp = fingerprint({"kind": kind, "course_id": course_id, "payload": payload})
    row = db.get(AIOperation, normalized)
    if row is not None:
        if row.kind != kind or row.course_id != course_id or row.fingerprint != fp:
            raise HTTPException(409, "Idempotency-Key was already used for a different request.")
        if row.status == "completed":
            return row.result, operation_info(row), True
        if row.status in ACTIVE_STATUSES:
            raise HTTPException(409, "An operation with this Idempotency-Key is already in progress.")
        row.status = "running"
        row.attempts = (row.attempts or 0) + 1
        row.error = None
        row.finished_at = None
        row.cancel_requested = False
        row.started_at = now_utc()
    else:
        row = AIOperation(
            id=normalized,
            kind=kind,
            course_id=course_id,
            status="running",
            fingerprint=fp,
            progress=0,
            message="Running",
            payload={"course_id": course_id},
            attempts=1,
            started_at=now_utc(),
        )
        db.add(row)
    db.commit()
    try:
        result = fn()
    except HTTPException as exc:
        db.rollback()
        _mark_failed(db, normalized, str(exc.detail))
        raise
    except Exception as exc:
        db.rollback()
        _mark_failed(db, normalized, f"{type(exc).__name__}: {exc}")
        raise
    if not isinstance(result, dict):
        result = {"value": result}
    row = db.get(AIOperation, normalized)
    if row is None:
        row = AIOperation(
            id=normalized,
            kind=kind,
            course_id=course_id,
            status="running",
            fingerprint=fp,
            attempts=1,
            started_at=now_utc(),
        )
        db.add(row)
    row.status = "completed"
    row.progress = 100
    row.message = "Completed"
    row.result = result
    row.error = None
    row.finished_at = now_utc()
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result, operation_info(row), False


__all__ = [
    "ACTIVE_STATUSES",
    "OPERATION_KEY_RE",
    "RETRYABLE_STATUSES",
    "TERMINAL_STATUSES",
    "fingerprint",
    "normalize_operation_key",
    "operation_info",
    "run_idempotent",
]

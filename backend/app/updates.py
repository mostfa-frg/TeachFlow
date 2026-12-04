"""Course-scoped orchestration. The only proposal destination is update_findings."""
import hashlib
import re
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Course, UpdateFinding, now_utc

router = APIRouter(prefix="/api/v1/courses/{course_id}")
class Decision(BaseModel):
    state: Literal["accepted", "dismissed"]


def public_client():
    return httpx.AsyncClient(timeout=6, trust_env=False, limits=httpx.Limits(max_connections=4))


def view(row):
    return {k: getattr(row, k) for k in ("id", "kind", "title", "evidence", "source_url", "fetched_at", "state", "proposal", "decided_at")}


def save_findings(db, course_id, mode, rows, warnings):
    created = 0
    # Upsert only new observations. Rechecking a source preserves a previous decision.
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgres_insert
    results = []
    seen = set()
    for row in rows:
        identity = [mode, row.pop("key")]
        digest = hashlib.sha256("\0".join(identity).encode()).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        statement = insert(UpdateFinding).values(course_id=course_id, fingerprint=digest, **row)
        created += db.execute(statement.on_conflict_do_nothing(index_elements=["course_id", "fingerprint"])).rowcount
        saved = db.scalar(select(UpdateFinding).filter_by(course_id=course_id, fingerprint=digest))
        results.append(dict(row, id=saved.id, state=saved.state))
    db.commit()
    return dict(findings=results, warnings=warnings, created=created)


@router.get("/updates")
def list_findings(course_id: str, db: Session = Depends(get_db)):
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    from app.preferences import instructor_interests

    # Older findings predate interest labels. Prefer the most specific literal match.
    interests = sorted(instructor_interests(db), key=len, reverse=True)
    patterns = [(name, re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.I)) for name in interests]
    findings = []
    for row in db.scalars(select(UpdateFinding).filter_by(course_id=course_id)
                          .order_by(UpdateFinding.fetched_at.desc())):
        finding = view(row)
        proposal = row.proposal or {}
        if "interest" in proposal and proposal["interest"]:
            finding["interest"] = proposal["interest"]
        else:
            description = " ".join((row.title, row.evidence or "", proposal.get("content") or ""))
            finding["interest"] = next((name for name, pattern in patterns if pattern.search(description)), None)
        findings.append(finding)
    return findings


@router.put("/updates/{finding_id}")
def decide(course_id: str, finding_id: str, decision: Decision, db: Session = Depends(get_db)):
    query = db.query(UpdateFinding).filter_by(course_id=course_id, id=finding_id)
    changed = query.filter_by(state="pending").update({"state": decision.state, "decided_at": now_utc()})
    row = query.one_or_none()
    if not row:
        raise HTTPException(404, "Finding not found in this course.")
    if row.state != decision.state:
        raise HTTPException(409, "This finding has already been reviewed.")
    if changed and decision.state == "accepted" and row.proposal:
        from app.suggestions import apply_small_edit
        apply_small_edit(db,row)
    db.commit()
    return view(row)

"""Course-scoped orchestration. The only proposal destination is update_findings."""
import hashlib
import os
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
from app.discovery import collect, local_targets
from app.models import Course, UpdateFinding, now_utc

router = APIRouter(prefix="/api/v1/courses/{course_id}")
Mode = Literal["tracker", "scout"]


class Run(BaseModel):
    mode: Mode


class Decision(BaseModel):
    state: Literal["accepted", "dismissed"]


def intent(question):
    q = question.casefold().replace("’", "'")
    if re.search(r"\b(scout|discover|recommend|find|new)\b.*\b(open.source|libraries|frameworks|tools)\b", q):
        return "scout"
    if re.search(r"what(?:'s| is|’s|s) new|\b(latest|newest|deprecat\w*|breaking changes?|check for updates|track releases|new versions?|release notes)\b", q):
        return "tracker"
    return None


def public_client():
    return httpx.AsyncClient(timeout=6, trust_env=False, limits=httpx.Limits(max_connections=4))


def view(row):
    return {k: getattr(row, k) for k in ("id", "kind", "title", "evidence", "source_url", "fetched_at", "state")}


async def run_tools(db, course_id, mode):
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    if os.getenv("COURSE_UPDATES_ENABLED", "").lower() != "true":
        return dict(findings=[], warnings=["Public update checks are disabled. The owner can enable them after approving D2."], created=0)
    packages, queries = local_targets(db, course_id)
    if not (packages if mode == "tracker" else queries):
        return dict(findings=[], warnings=["No supported technology or topic matched this course."], created=0)
    async with public_client() as client:
        rows, warnings = await collect(mode, packages, queries, client)
    return save_findings(db, course_id, mode, rows, warnings)


def save_findings(db, course_id, mode, rows, warnings):
    created = 0
    # Upsert only new observations. Rechecking a source preserves a previous decision.
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgres_insert
    results = []
    seen = set()
    for row in rows:
        identity = [mode, row.pop("key")]
        if mode == "tracker":
            identity.extend([row["source_url"], row["evidence"]])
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


@router.post("/updates/run")
async def scan(course_id: str, payload: Run, db: Session = Depends(get_db)):
    return await run_tools(db, course_id, payload.mode)


@router.get("/updates")
def list_findings(course_id: str, db: Session = Depends(get_db)):
    if not db.get(Course, course_id):
        raise HTTPException(404, "Course not found.")
    return [view(row) for row in db.scalars(select(UpdateFinding).filter_by(course_id=course_id)
                                           .order_by(UpdateFinding.fetched_at.desc()))]


@router.put("/updates/{finding_id}")
def decide(course_id: str, finding_id: str, decision: Decision, db: Session = Depends(get_db)):
    query = db.query(UpdateFinding).filter_by(course_id=course_id, id=finding_id)
    query.filter_by(state="pending").update({"state": decision.state, "decided_at": now_utc()})
    row = query.one_or_none()
    if not row:
        raise HTTPException(404, "Finding not found in this course.")
    if row.state != decision.state:
        raise HTTPException(409, "This finding has already been reviewed.")
    db.commit()
    return view(row)


async def chat_updates(db, course_id, mode):
    result = await run_tools(db, course_id, mode)
    info = [f"{result['created']} new proposals added to Approvals."] if result["findings"] else ["No verified findings returned."]
    info.extend(result["warnings"])
    refs = [dict(label=f"{r['title']} · fetched {r['fetched_at']}", text=r["evidence"], url=r["source_url"])
            for r in result["findings"]]
    return dict(status="partial" if result["warnings"] else "answered", tool=mode, title="Course technology updates",
                answer=" ".join(info), references=refs)

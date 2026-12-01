"""Durable event-driven resource discovery for a course's public focus topics."""
import asyncio
import logging
import os
import re
import time

from fastapi import Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import updates
from app.db import SessionLocal, get_db
from app.discovery import CATALOG, TOPICS, collect
from app.models import Course, DiscoveryEvent, RoadmapVersion, TeachingSession, UpdateFinding
from app.schemas import DiscoveryFocus

log = logging.getLogger("teachflow")
# Only recognized public terms may be derived from a private session title.
VOCAB = [".net", "asp.net core", "minimal apis", "xunit", "entity framework core",
         "c#", "testing", *TOPICS, *(tech.name for tech in CATALOG)]


def enabled():
    return os.getenv("FOCUS_DISCOVERY_ENABLED", os.getenv("COURSE_UPDATES_ENABLED", "true")).lower() == "true"


def enqueue(db, course_id, event_id, title=""):
    if not db.get(Course, course_id).focus_topics:
        return
    terms = [word for word in VOCAB if re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", title, re.I)]
    db.add(DiscoveryEvent(id=event_id, course_id=course_id, session_terms=terms, available_at=time.time()))


def first_session_title(db, course_id):
    return db.scalar(select(TeachingSession.title).join(RoadmapVersion)
                     .where(RoadmapVersion.course_id == course_id, RoadmapVersion.state == "approved")
                     .order_by(TeachingSession.sort_order, TeachingSession.sequence_index, TeachingSession.id).limit(1))


async def process_one(factory=SessionLocal):
    if not enabled():
        return False
    with factory() as db:
        now = time.time()
        ready = (DiscoveryEvent.state.in_(["queued", "running"]), DiscoveryEvent.available_at <= now)
        key = db.scalar(select(DiscoveryEvent.id).where(*ready).order_by(DiscoveryEvent.available_at).limit(1))
        if not key:
            return False
        claimed = db.execute(update(DiscoveryEvent).where(DiscoveryEvent.id == key, *ready)
                             .values(state="running", attempts=DiscoveryEvent.attempts + 1, available_at=now + 180))
        db.commit()
        if not claimed.rowcount:
            return False
        event = db.get(DiscoveryEvent, key)
        topics = db.get(Course, event.course_id).focus_topics
        queries = [f'"{topic}"' for topic in topics]
        for topic in topics:
            more = [word for word in event.session_terms if word not in topic][:2]
            if more:
                queries.append(" ".join(f'"{word}"' for word in [topic, *more]))
        db.commit()
        async with updates.public_client() as client:
            rows, warnings = await collect("scout", [], queries, client, focus_search=True)
        report = updates.save_findings(db, event.course_id, "scout", rows, warnings)
        event.checked_at = time.time()
        count = len(report["findings"])
        event.message = " ".join(warnings) if warnings else (
            f"Found {count} matching resources." if count else "No matching resources found."
        )
        event.state = "queued" if warnings and event.attempts < 3 else "partial" if warnings else "done"
        event.available_at = time.time() + (60 * event.attempts if event.state == "queued" else 0)
        db.commit()
        return True


async def worker():
    while True:
        try:
            if await process_one():
                continue
        except Exception:
            log.exception("Could not complete a discovery event")
        await asyncio.sleep(3)


@updates.router.put("/discovery/focus")
def set_focus(course_id: str, payload: DiscoveryFocus, db: Session = Depends(get_db)):
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "Course not found.")
    course.focus_topics = payload.focus_topics
    db.commit()
    return payload


@updates.router.get("/discovery")
def widget(course_id: str, db: Session = Depends(get_db)):
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "Course not found.")
    event = db.scalar(select(DiscoveryEvent).filter_by(course_id=course_id)
                      .order_by(DiscoveryEvent.available_at.desc()).limit(1))
    last_run = db.scalar(select(DiscoveryEvent).filter_by(course_id=course_id)
                         .where(DiscoveryEvent.checked_at.is_not(None))
                         .order_by(DiscoveryEvent.checked_at.desc()).limit(1))
    findings = db.scalars(select(UpdateFinding).filter_by(course_id=course_id, kind="scout")
                          .where(UpdateFinding.state != "dismissed").order_by(UpdateFinding.fetched_at.desc()).limit(8))
    return dict(focus_topics=course.focus_topics, state=event.state if enabled() and event else
                "waiting" if enabled() else "disabled", message=event.message if event else "",
                last_run=dict(at=last_run.checked_at, message=last_run.message) if last_run else None,
                findings=[updates.view(row) for row in findings])

"""Delegated Teams sync. The supported single FastAPI process serializes per-owner writes."""

import asyncio
import hashlib
import logging
import os
from datetime import UTC, datetime, time
from threading import RLock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from app import msgraph, review
from app.api.v1.router import get_roadmap_generator
from app.db import SessionLocal, engine, get_db, principal
from app.models import DeletedTranscriptImport, InstructorGroup, SessionReview
from app.subtitles import decode_transcript
from app.workspace import group_overview, group_session

router = APIRouter(prefix="/api/v1/meetings")
DB = Depends(get_db)
GENERATOR = Depends(get_roadmap_generator)
locks = [RLock() for _ in range(64)]


def owner():
    return principal.get()["id"]


def lock():
    return locks[hash(owner()) % len(locks)]


def run(db, sql, **args):
    return db.execute(text(sql), args)


def zone(name):
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(
            422, "Use an IANA time zone such as Africa/Cairo."
        ) from None


def match(group, rows, started, tz):
    if not group.start_time or started.tzinfo is None:
        return None
    possible = []
    for row in rows:
        if not row["scheduled"] or row["target_date"] != row["scheduled"]:
            continue
        local = datetime.combine(
            row["scheduled"], time.fromisoformat(group.start_time), zone(tz)
        )
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            continue
        minutes = (started.astimezone(UTC) - local.astimezone(UTC)).total_seconds() / 60
        if -15 <= minutes <= min(group.session_duration_minutes or 30, 45):
            possible.append(row)
    if len(possible) == 1 and possible[0]["state"] != "completed":
        return possible[0]["session_id"]


def sessions(db, gid):
    return group_overview(db, gid)["sessions"]


@router.get("")
def status(db=DB):
    account = (
        run(
            db,
            "SELECT secret IS NOT NULL AS connected,checked,message FROM public.teams_connections WHERE owner=:uid",
            uid=owner(),
        )
        .mappings()
        .first()
    )
    links = dict(run(db, "SELECT group_id,zone FROM teams_links").all())
    groups = [
        {
            "id": g.id,
            "course": g.course_id,
            "name": g.course.name + " · " + g.name,
            "zone": links.get(g.id),
            "sessions": sessions(db, g.id),
        }
        for g in db.scalars(select(InstructorGroup))
    ]
    events = (
        run(
            db,
            """SELECT e.id,e.group_id,e.started,e.status,r.id AS review_id FROM teams_events e
      LEFT JOIN session_reviews r ON r.id=e.review_id WHERE e.status='pending' OR r.state='draft' ORDER BY started DESC""",
        )
        .mappings()
        .all()
    )
    return {
        "configured": msgraph.configured(),
        "capture": bool(os.getenv("TF_WHISPER_MODEL")),
        "account": account,
        "groups": groups,
        "events": events,
    }


def fingerprint(request, state):
    return hashlib.sha256(
        (request.cookies["tf_session"] + ":" + state).encode()
    ).hexdigest()


@router.post("/connect")
def connect(request: Request, db=DB):
    url, state, verifier = msgraph.authorization()
    run(
        db,
        """INSERT INTO public.teams_connections(owner,state,verifier,expires)
    VALUES(:uid,:s,:v,now()+interval '10 minutes') ON CONFLICT(owner) DO UPDATE SET
    state=excluded.state,verifier=excluded.verifier,expires=excluded.expires""",
        uid=owner(),
        s=fingerprint(request, state),
        v=verifier,
    )
    db.commit()
    return {"url": url}


class Callback(BaseModel):
    code: str = Field(min_length=1, max_length=8192)
    state: str = Field(min_length=1, max_length=150)


@router.post("/callback")
def callback(data: Callback, request: Request, db=DB):
    with lock():
        verifier = run(
            db,
            """UPDATE public.teams_connections SET state=NULL WHERE owner=:uid AND state=:s
        AND expires>now() AND secret IS NULL RETURNING verifier""",
            uid=owner(),
            s=fingerprint(request, data.state),
        ).scalar()
        db.commit()
        if not verifier:
            raise HTTPException(
                409, "Sign-in expired or already connected. Check Teams settings."
            )
        _, secret = msgraph.exchange(
            grant_type="authorization_code",
            code=data.code,
            code_verifier=verifier,
            redirect_uri=os.environ["TEAMS_REDIRECT_URI"],
        )
        run(
            db,
            "UPDATE public.teams_connections SET secret=:secret,verifier=NULL,message=NULL WHERE owner=:uid",
            uid=owner(),
            secret=secret,
        )
        db.commit()
        return {"connected": True}


@router.post("/disconnect")
def disconnect(db=DB):
    with lock():
        run(db, "DELETE FROM teams_links")
        run(db, "DELETE FROM public.teams_connections WHERE owner=:uid", uid=owner())
        db.commit()
        return {"connected": False}


def graph(db):
    secret = run(
        db, "SELECT secret FROM public.teams_connections WHERE owner=:uid", uid=owner()
    ).scalar()
    db.rollback()
    if not secret:
        raise HTTPException(409, "Connect Microsoft Teams first.")
    token, new = msgraph.refresh(secret)
    run(
        db,
        "UPDATE public.teams_connections SET secret=:secret WHERE owner=:uid",
        uid=owner(),
        secret=new,
    )
    db.commit()
    return msgraph.Graph(token)


class Link(BaseModel):
    url: str = Field(min_length=1, max_length=4096)
    zone: str = Field(max_length=100)
    consent: bool = False


@router.post("/groups/{gid}/link")
def link(gid: str, data: Link, db=DB):
    if not data.consent:
        raise HTTPException(
            422, "Confirm permission to import transcripts and analyze them."
        )
    zone(data.zone)
    with lock():
        if not db.get(InstructorGroup, gid):
            raise HTTPException(404, "Group not found.")
        meeting = graph(db).resolve(data.url.strip())
        inserted = run(
            db,
            "INSERT INTO teams_links(group_id,meeting,zone) VALUES(:gid,:meeting,:tz) ON CONFLICT DO NOTHING RETURNING group_id",
            gid=gid,
            meeting=meeting,
            tz=data.zone,
        ).scalar()
        if not inserted:
            raise HTTPException(409, "Meeting or group already linked. Unlink first.")
        db.commit()
        return {"linked": True}


@router.post("/groups/{gid}/unlink")
def unlink(gid: str, db=DB):
    with lock():
        run(db, "DELETE FROM teams_links WHERE group_id=:gid", gid=gid)
        db.commit()
        return {"linked": False}


def import_event(db, client, event, sid, generator):
    gid = event.group_id
    group_session(db, gid, sid)
    existing = db.scalar(select(SessionReview.id).filter_by(import_key=event.id))
    deleted = db.get(DeletedTranscriptImport, event.id)
    db.rollback()
    if not existing and not deleted:
        name = (
            "Teams · "
            + event.started.astimezone(UTC).strftime("%Y-%m-%d %H-%M UTC")
            + ".vtt"
        )
        transcript = decode_transcript(
            name, client.content(event.meeting, event.transcript), limit=224_000
        )
        existing = review.analyze(db, gid, sid, name, transcript, generator, event.id)[
            "id"
        ]
    run(
        db,
        "UPDATE teams_events SET status='processed',review_id=:rid WHERE id=:id",
        rid=existing,
        id=event.id,
    )
    db.commit()
    return {"review": existing}


class Choice(BaseModel):
    session: str | None = None


@router.post("/events/{key}")
def assign(key: str, data: Choice, db=DB, generator=GENERATOR):
    with lock():
        event = run(
            db,
            "SELECT e.*,l.meeting FROM teams_events e JOIN teams_links l USING(group_id) WHERE e.id=:id AND e.status='pending'",
            id=key,
        ).first()
        if not event:
            raise HTTPException(404, "No pending meeting.")
        if not data.session:
            run(db, "UPDATE teams_events SET status='ignored' WHERE id=:id", id=key)
            db.commit()
            return {"ignored": True}
        return import_event(db, graph(db), event, data.session, generator)


def discover(db, link, item):
    started = datetime.fromisoformat(item["createdDateTime"])
    if started < link.linked:
        return None
    key = hashlib.sha256((link.meeting + "|" + item["id"]).encode()).hexdigest()
    event = run(
        db,
        """INSERT INTO teams_events(id,group_id,transcript,started)
        VALUES(:id,:gid,:transcript,:started) ON CONFLICT DO NOTHING RETURNING *,CAST(:meeting AS text) AS meeting""",
        id=key,
        gid=link.group_id,
        transcript=item["id"],
        started=started,
        meeting=link.meeting,
    ).first()
    db.commit()
    return event


def sync(db, generator):
    with lock():
        links = run(db, "SELECT * FROM teams_links").all()
        db.rollback()
        imported = 0
        failures = []
        try:
            client = graph(db) if links else None
            for link in links:
                try:
                    for item in client.transcripts(link.meeting):
                        event = discover(db, link, item)
                        if not event:
                            continue
                        sid = match(
                            db.get(InstructorGroup, link.group_id),
                            sessions(db, link.group_id),
                            event.started,
                            link.zone,
                        )
                        db.rollback()
                        if sid:
                            try:
                                import_event(db, client, event, sid, generator)
                                imported += 1
                            except HTTPException as exc:
                                db.rollback()
                                failures.append(exc.detail)
                except HTTPException as exc:
                    db.rollback()
                    failures.append(exc.detail)
        except HTTPException as exc:
            failures.append(exc.detail)
        run(
            db,
            "UPDATE public.teams_connections SET checked=now(),message=:msg WHERE owner=:uid",
            uid=owner(),
            msg=failures[0] if failures else f"{imported} new debriefs on last sync.",
        )
        db.commit()
        return {"imported": imported, "errors": failures}


@router.post("/sync")
def manual(db=DB, generator=GENERATOR):
    return sync(db, generator)


def poll_once():
    with engine.connect() as conn:
        ids = conn.scalars(
            text(
                "SELECT owner FROM public.teams_connections WHERE secret IS NOT NULL AND (checked IS NULL OR checked<now()-interval '5 minutes')"
            )
        ).all()
    for uid in ids:
        token = principal.set({"id": str(uid)})
        try:
            with SessionLocal() as db:
                sync(db, get_roadmap_generator())
        except Exception:  # noqa: BLE001 - one unavailable account must not stop the polling loop
            logging.getLogger("teachflow").warning(
                "Teams sync interrupted. Check provider configuration."
            )
        finally:
            principal.reset(token)


async def poll(stop):
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except TimeoutError:
            try:
                await asyncio.to_thread(poll_once)
            except Exception:  # noqa: BLE001 - one unavailable account must not stop the polling loop
                logging.getLogger("teachflow").warning(
                    "Teams sync unavailable. Retrying."
                )


class CaptureDraft(BaseModel):
    transcript: str = Field(min_length=1, max_length=224000)


@router.post("/groups/{gid}/sessions/{sid}/capture")
def submit_capture(gid: str, sid: str, data: CaptureDraft, db=DB, generator=GENERATOR):
    name = "TeachFlow Capture.vtt"
    transcript = decode_transcript(name, data.transcript.encode("utf-8"), limit=224000)
    return review.analyze(db, gid, sid, name, transcript, generator)


class MatchRequest(BaseModel):
    started: datetime
    zone: str = Field(max_length=100)


@router.post("/groups/{gid}/match")
def capture_match(gid: str, data: MatchRequest, db=DB):
    zone(data.zone)
    rows = sessions(db, gid)
    return {
        "session": match(db.get(InstructorGroup, gid), rows, data.started, data.zone)
    }

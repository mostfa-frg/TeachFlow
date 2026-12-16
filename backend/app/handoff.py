"""Recipient-bound, one-time copies of the current approved group plan."""

import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import models as m
from app.db import get_db, principal

router = APIRouter(prefix="/api/v1")
order = [
    m.Course,
    m.InstructorGroup,
    m.RoadmapVersion,
    m.Topic,
    m.TeachingSession,
    m.SessionTopic,
    m.SessionEdge,
    m.TopicDependency,
    m.GroupSessionProgress,
    m.Benchmark,
]


def snapshot(db, group):
    plan = db.scalar(
        select(m.RoadmapVersion).filter_by(course_id=group.course_id, state="approved")
    )
    if not plan:
        raise HTTPException(409, "Approve a roadmap before handing off this group.")
    ids = [s.id for s in plan.sessions]
    queries = [
        m.Course.id == group.course_id,
        m.InstructorGroup.id == group.id,
        m.RoadmapVersion.id == plan.id,
        m.Topic.roadmap_version_id == plan.id,
        m.TeachingSession.roadmap_version_id == plan.id,
        m.SessionTopic.session_id.in_(ids),
        m.SessionEdge.roadmap_version_id == plan.id,
        m.TopicDependency.roadmap_version_id == plan.id,
        (m.GroupSessionProgress.group_id == group.id)
        & m.GroupSessionProgress.session_id.in_(ids),
        m.Benchmark.group_id == group.id,
    ]
    data = {}
    for model, condition in zip(order, queries, strict=True):
        rows = []
        for row in db.execute(select(model.__table__).where(condition)).mappings():
            rows.append(
                {
                    k: v
                    for k, v in row.items()
                    if k
                    not in {
                        "supporting_chunk_ids",
                        "supporting_material_ids",
                        "support_note",
                        "warnings",
                        "created_at",
                        "updated_at",
                        "idempotency_key",
                        "focus_topics",
                    }
                }
            )
        data[model.__tablename__] = rows
    return jsonable_encoder(data)


def restore(db, data):
    from datetime import date, datetime

    from sqlalchemy import Date, DateTime

    ids = {
        row["id"]: str(uuid4()) for rows in data.values() for row in rows if "id" in row
    }
    for model in order:
        table = model.__table__
        for row in data[table.name]:
            for k, v in row.items():
                col = table.c[k]
                if v is None:
                    continue
                if k == "id" or col.foreign_keys:
                    row[k] = ids[v]
                elif isinstance(col.type, DateTime):
                    row[k] = datetime.fromisoformat(v)
                elif isinstance(col.type, Date):
                    row[k] = date.fromisoformat(v)
            db.execute(table.insert().values(**row))
    return data["courses"][0]["id"]


@router.post("/groups/{group_id}/handoff", status_code=201)
def send(group_id: str, recipient: UUID, db: Annotated[Session, Depends(get_db)]):
    sender = principal.get()["id"]
    group = db.get(m.InstructorGroup, group_id)
    if not group:
        raise HTTPException(404, "Group not found.")
    if sender == str(recipient) or not db.scalar(
        text("SELECT id FROM public.accounts WHERE id=:uid"), {"uid": recipient}
    ):
        raise HTTPException(422, "Enter another instructor’s profile ID.")
    key = uuid4()
    db.execute(
        text("""INSERT INTO public.handoffs(id,sender,recipient,payload)
      VALUES(:key,:sender,:recipient,CAST(:data AS jsonb))"""),
        {
            "key": key,
            "sender": sender,
            "recipient": recipient,
            "data": json.dumps(snapshot(db, group)),
        },
    )
    db.commit()
    return {"id": key}


@router.get("/handoffs")
def inbox(db: Annotated[Session, Depends(get_db)]):
    return (
        db.execute(
            text("""SELECT id,sender,recipient, payload->'courses'->0->>'name' AS course,
       payload->'instructor_groups'->0->>'name' AS name FROM public.handoffs
       WHERE :uid IN (sender,recipient) AND decision='pending' ORDER BY created DESC"""),
            {"uid": principal.get()["id"]},
        )
        .mappings()
        .all()
    )


@router.post("/handoffs/{key}/{decision}")
def decide(key: UUID, decision: str, db: Annotated[Session, Depends(get_db)]):
    row = db.execute(
        text(
            "SELECT * FROM public.handoffs WHERE id=:key AND decision='pending' FOR UPDATE"
        ),
        {"key": key},
    ).first()
    role = "sender" if decision == "cancel" else "recipient"
    if (
        not row
        or decision not in {"accept", "decline", "cancel"}
        or str(getattr(row, role)) != principal.get()["id"]
    ):
        raise HTTPException(404, "No matching pending handoff.")
    course = restore(db, row.payload) if decision == "accept" else None
    db.execute(
        text("UPDATE public.handoffs SET payload=NULL,decision=:action WHERE id=:key"),
        {"action": decision, "key": key},
    )
    db.commit()
    return {"course_id": course}

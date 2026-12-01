import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from app.models import AIRun, PlanningJob
from app.planning import Planner, SourceOutline
from app.schemas import RoadmapProposal
from test_api import sample_proposal


def test_resume_keeps_completed_outline_and_records_timeout():
    rows=[]
    db=SimpleNamespace(add=rows.append,commit=lambda:None)
    job=PlanningJob(id="job",checkpoints={})
    client=SimpleNamespace(config=SimpleNamespace(llm_model="test"),last_tokens=None)
    client.generate_structured=AsyncMock(side_effect=[
        SourceOutline(outline="Teach loops.",chunk_ids=["c1"]),httpx.ReadTimeout("slow"),
        RoadmapProposal.model_validate(sample_proposal())])
    planner=Planner(db,job,SimpleNamespace(clients={"primary":client}))
    context={"chunks":[dict(material_id="m1",id="c1",text="Loops")]}
    with pytest.raises(HTTPException,match="ReadTimeout"):
        asyncio.run(planner.generate(context))
    assert asyncio.run(planner.generate(context)).sessions
    assert all(isinstance(row,AIRun) for row in rows)
    assert [row.stage for row in rows]==["Outline 1 of 1","Course outline","Course outline"]


def test_startup_interrupts_queued_and_running_jobs_only(client, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from app.db import get_db
    from app.main import app
    from app import planning
    from test_api import create_course
    course=create_course(client)["id"]
    dependency=app.dependency_overrides[get_db]()
    db=next(dependency)
    try:
        for state in ("queued","running","done","failed"):
            db.add(PlanningJob(id=state,course_id=course,status=state,message=state,checkpoints={"keep":1}))
        db.commit()
        monkeypatch.setattr(planning,"SessionLocal",sessionmaker(bind=db.bind))
        planning.interrupt_stale_jobs()
        db.expire_all()
        for state in ("queued","running","done","failed"):
            row=db.get(PlanningJob,state)
            assert row.status==("interrupted" if state in ("queued","running") else state)
            assert row.checkpoints=={"keep":1}
    finally:
        dependency.close()

"""Durable generation for the single-process local instructor workspace."""
import logging
import hashlib
from app.core.config import settings
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from types import SimpleNamespace

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.api.v1 import router as domain
from sqlalchemy import inspect, select, update

from app.db import SessionLocal
from app.models import AIRun, Course, PlanningJob
from app.providers import PROVIDER_ERRORS, FallbackGenerator, SharedGenerator, can_fall_back
from app.roadmap_batches import passage_batches
from app.schemas import RoadmapProposal
from app.services import InvalidRoadmap, GeneratorNotConfigured, validate_chunk_references, validate_roadmap

router = APIRouter(prefix="/api/v1/courses")
worker = ThreadPoolExecutor(max_workers=1)
lock = Lock()
active = set()


class SourceOutline(BaseModel):
    outline: str = Field(min_length=1, max_length=1800)
    chunk_ids: list[str] = Field(min_length=1, max_length=16)


class Planner:
    full_evidence = True

    def __init__(self, db, job, shared):
        self.db, self.job, self.clients = db, job, list(shared.clients.items())

    async def call(self, stage, context, schema, prompt, validate):
        if not self.clients:
            raise GeneratorNotConfigured("Configure a roadmap provider in .env.")
        for index, (provider, client) in enumerate(self.clients):
            start = time.monotonic()
            outcome = "ok"
            try:
                value = await client.generate_structured(context, schema, prompt)
                validate(value)
                return value
            except PROVIDER_ERRORS as exc:
                outcome = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    outcome += f" HTTP {exc.response.status_code}"
                if index == len(self.clients)-1 or not can_fall_back(exc):
                    raise HTTPException(502, f"{stage}: {provider} ({client.config.llm_model}) failed with {outcome}. Completed outlines are saved.") from exc
            finally:
                self.db.add(AIRun(job_id=self.job.id, stage=stage, provider=provider,
                    model=client.config.llm_model, latency_ms=int(1000*(time.monotonic()-start)),
                    tokens=client.last_tokens, outcome=outcome))
                self.db.commit()

    async def generate(self, context):
        groups = {}
        for chunk in context["chunks"]:
            groups.setdefault(chunk["material_id"], []).append(chunk)
        sources = {c["id"]: c["material_id"] for c in context["chunks"]}
        batches = [batch for chunks in groups.values() for batch in passage_batches(chunks, settings.roadmap_batch_bytes)]
        outlines = []
        for i, batch in enumerate(batches, 1):
            key = hashlib.sha256(json.dumps(batch, sort_keys=True).encode()).hexdigest()
            stage = f"Outline {i} of {len(batches)}"
            self.job.message = stage
            self.db.commit()
            outline = self.job.checkpoints.get(key)
            if outline is None:
                ids = {c["id"] for c in batch}
                def verify(value):
                    if set(value.chunk_ids)-ids:
                        raise InvalidRoadmap("Unknown source citation.")
                result = await self.call(stage, {"passages":batch}, SourceOutline,
                    "Summarize teachable concepts, concrete objectives and prerequisites. Cite only supplied passage IDs.", verify)
                outline = dict(material_id=batch[0]["material_id"], **result.model_dump())
                self.job.checkpoints = {**self.job.checkpoints, key:outline}
                self.db.commit()
            outlines.append(outline)
        level = 0
        while len(outlines) > 4:
            level += 1
            reduced = []
            for start in range(0, len(outlines), 4):
                children = outlines[start:start + 4]
                if len(children) == 1:
                    reduced.extend(children)
                    continue
                key = "reduce:" + hashlib.sha256(json.dumps(children, sort_keys=True).encode()).hexdigest()
                summary = self.job.checkpoints.get(key)
                if summary is None:
                    allowed = {cid for child in children for cid in child["chunk_ids"]}
                    def verify_summary(value):
                        if set(value.chunk_ids) - allowed:
                            raise InvalidRoadmap("Unknown citation in combined outline.")
                    stage = f"Combining outline level {level}, section {start // 4 + 1}"
                    self.job.message = stage
                    self.db.commit()
                    result = await self.call(stage, {"outlines": children}, SourceOutline,
                        "Merge these outlines. Preserve concepts, objectives and prerequisites. Cite representative supplied chunk IDs.", verify_summary)
                    summary = dict(**result.model_dump(), chunk_materials={cid: sources[cid] for cid in result.chunk_ids})
                    self.job.checkpoints = {**self.job.checkpoints, key: summary}
                    self.db.commit()
                reduced.append(summary)
            outlines = reduced
        self.job.message = "Building one course outline from the saved material outlines"
        self.db.commit()
        def verify_plan(plan):
            assigned = {tid for session in plan.sessions for tid in [session.topic_id, *session.topic_ids]}
            if any(t.id not in assigned for t in plan.topics):
                raise InvalidRoadmap("A topic has no planned session.")
            validate_roadmap(plan, set(sources.values()))
            validate_chunk_references(plan, sources)
        inputs = {k:v for k,v in context.items() if k!="chunks"}
        return await self.call("Course outline", dict(inputs, outlines=outlines), RoadmapProposal,
            "Build one concise course outline with topics and sessions. Merge overlapping topics. "
            "Sequence cross-material prerequisites. Give each session an observable objective and cite the supplied chunk and material IDs. "
            "Cover every topic with a session. Use short stable IDs. Return the draft for instructor review.", verify_plan)


def interrupt_stale_jobs():
    with SessionLocal.begin() as db:
        if inspect(db.connection()).has_table("planning_jobs"):
            db.execute(update(PlanningJob).where(PlanningJob.status.in_(["queued","running"])).values(
                status="interrupted", message="TeachFlow restarted. Resume this job to continue from its checkpoints."))


def info(job):
    return dict(id=job.id, status=job.status, message=job.message, roadmap_id=job.roadmap_id)


def run(key, generator):
    try:
        with SessionLocal() as db:
            job = db.get(PlanningJob,key)
            if not job:
                return
            try:
                job.status="running"
                db.commit()
                if isinstance(generator, SharedGenerator):
                    # Per-job clients isolate telemetry and keep the preferred model stable.
                    generator = Planner(db, job, SharedGenerator({k:c.config for k,c in generator.clients.items()}))
                elif isinstance(generator, FallbackGenerator):
                    generator = Planner(db, job, SimpleNamespace(clients={"primary": generator}))
                result = domain.generate_roadmap(job.course_id, key, db, generator)
                job.status, job.roadmap_id, job.message = "done",result.id,"Ready for review"
            except Exception as exc:
                logging.getLogger(__name__).exception("Planning job %s failed", job.id)
                db.rollback()
                job.status = "failed"
                job.message = exc.detail if isinstance(exc, HTTPException) else "Generation interrupted. Resume the job to retry."
            db.commit()
    finally:
        with lock:
            active.discard(key)


@router.post("/{course}/planning-jobs", status_code=202)
def enqueue(course:str, key:str=Header(alias="Idempotency-Key",min_length=1,max_length=120), generator=Depends(domain.get_roadmap_generator)):
    with lock, SessionLocal() as db:
        if not db.get(Course,course):
            raise HTTPException(404,"Course not found.")
        job=db.get(PlanningJob,key)
        if job and job.course_id!=course:
            raise HTTPException(409,"Generation key belongs to another course.")
        if not job:
            job=PlanningJob(id=key,course_id=course,status="queued",message="Waiting to start")
            db.add(job)
        if job.status!="done" and key not in active:
            job.status="queued"
            db.commit()
            active.add(key)
            worker.submit(run,key,generator)
        return info(job)


@router.get("/{course}/planning-jobs/{key}")
def status(course:str,key:str):
    with SessionLocal() as db:
        job=db.get(PlanningJob,key)
        if not job or job.course_id!=course:
            raise HTTPException(404,"Generation job not found.")
        return info(job)


@router.get("/{course}/planning-jobs/{key}/attempts")
def attempts(course:str,key:str):
    with SessionLocal() as db:
        job=db.get(PlanningJob,key)
        if not job or job.course_id!=course:
            raise HTTPException(404,"Generation job not found.")
        rows=db.scalars(select(AIRun).where(AIRun.job_id==key))
        return [dict(stage=r.stage,provider=r.provider,model=r.model,outcome=r.outcome,
                     latency_ms=r.latency_ms,tokens=r.tokens) for r in rows]

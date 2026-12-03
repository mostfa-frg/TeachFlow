"""Synthetic, explicitly marked replay app. Production startup never imports this module."""

import json
import os
from pathlib import Path

from app.api.v1.router import get_roadmap_generator
from app.main import app
from app.schemas import RoadmapProposal
from material_outline import outline
from app.services import InvalidRoadmap

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def recorded(name):
    return json.loads(
        (EXAMPLES / "responses" / (name + ".json")).read_text(encoding="utf-8")
    )


class Replay:
    async def generate(self, context):
        if os.environ.get("TEACHFLOW_OUTLINE") == "1":
            return outline(context)
        data = recorded("roadmap")
        files = {m["filename"]: m["id"] for m in context["materials"]}
        for session in data["sessions"]:
            material = files.get(session.pop("source_filename"))
            session["supporting_material_ids"] = [material] if material else []
            session["supporting_chunk_ids"] = [
                c["id"] for c in context["chunks"] if c["material_id"] == material
            ][:1]
        return RoadmapProposal.model_validate(data)

    async def generate_structured(self, context, schema, instructions):
        if schema.__name__ == "Proposals":
            sessions = context["course"]["sessions"]
            if not sessions:
                return schema(proposals=[])
            return schema(proposals=[dict(action="append_content",session_id=sessions[0]["id"],
                title="Trace one worked example",reason="Connect the session goal to an observable task.",
                content="Ask the group to trace the example before running it.",source=next(iter(context["sources"])))])
        if schema.__name__ == "ConversationReply":
            quote = recorded("assistant")["citations"][0]["quote"]
            source = next((s for s in context["sources"] if quote in s["text"]), None)
            if context["question"].strip().lower() == "what is a loop?" and source:
                return schema(title="Explaining loops", answer=quote, citations=[dict(ref=source["ref"], quote=quote)])
            return schema(answer="This is the offline demo. Ask for a group briefing here, or start the normal app with your model configured for open-ended discussion and session revisions.")
        if schema.__name__ == "TeachingReply":
            return schema(answer="Recorded demo reply: Start a lesson with one observable goal, model a worked example, then ask learners to apply it independently. For live replies to your own prompts, use the configured app.")
        if schema.__name__ == "GeneratedCoverage":
            return schema.model_validate(recorded("review"))
        if schema.__name__ == "PackageDraft":
            return schema.model_validate(recorded("package"))
        if schema.__name__ == "Answer":
            answer = recorded("assistant")
            quote = answer["citations"][0]["quote"]
            source = next(
                (
                    s
                    for s in context["sources"]
                    if s["kind"] == "material" and quote in s["text"]
                ),
                None,
            )
            if not source:
                return schema(sufficient=False, citations=[])
            answer["citations"][0]["ref"] = source["ref"]
            return schema.model_validate(answer)
        raise InvalidRoadmap("Unknown fixture type.")


app.dependency_overrides[get_roadmap_generator] = Replay


@app.middleware("http")
async def label_replay(request, call_next):
    response = await call_next(request)
    response.headers["X-TeachFlow-Run"] = os.environ.get(
        "TEACHFLOW_REPLAY_RUN", "manual"
    )
    if os.environ.get("TEACHFLOW_OUTLINE") == "1":
        response.headers["X-TeachFlow-Roadmap"] = "offline-outline"
    response.headers["X-TeachFlow-Demo"] = "recorded"
    return response

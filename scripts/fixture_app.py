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


DEMO_QUESTIONS = {
    "what is a loop?": "A loop repeats a block of code for each item in a sequence.",
    "how do i trace a loop?": "Trace three iterations and record the output.",
    "what is a function?": "A function accepts arguments and returns a value.",
    "suggest a coding exercise": "Write a function that totals a list using a loop.",
    "how should i test the exercise?": "Check the result for an empty list and for two positive integers.",
}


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
        if schema.__name__ in {"ConversationReply", "TeachingReply"}:
            question = context["question"].strip().casefold()
            quote = DEMO_QUESTIONS.get(question)
            if quote is None:
                return schema(answer="Recorded demo questions:\n" + "\n".join(DEMO_QUESTIONS))
            if schema.__name__ == "ConversationReply":
                citations = [dict(ref=s["ref"], quote=quote) for s in context["sources"] if quote in s["text"]]
                return schema(answer=quote, citations=citations[:1])
            return schema(answer=quote)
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

from uuid import uuid4

from contextlib import contextmanager

import pytest

from app.db import get_db
from app.main import app
from app.api.v1 import router
from app.transcript_inbox import Inbox
from test_graph import setup_graph
from test_reviews import Manual


class DisallowProvider:
    async def generate_structured(self, *args):
        pytest.fail("Subtitle and folder review workflows must stay local")


@pytest.fixture
def transcript_route(client, monkeypatch):
    course, _, version = setup_graph(client, monkeypatch)
    session = client.post(f"/api/v1/roadmaps/{version}/approve").json()["sessions"][0]["id"]
    group = client.post(f"/api/v1/courses/{course}/groups", json={"name": "Saturday"}).json()["id"]
    monkeypatch.setattr(router, "roadmap_generator", Manual())
    return f"/api/v1/groups/{group}/sessions/{session}/reviews", group, session, course


@pytest.mark.parametrize(("extension", "subtitle", "start"), [
    ("vtt", "WEBVTT\n\nintro\n00:01.000 --> 00:04.000 align:start\nشرح Functions\n", "00:01.000"),
    ("srt", "1\r\n00:00:01,000 --> 00:00:04,000\r\nشرح Functions\r\n", "00:00:01,000"),
])
def test_upload_and_review_timestamp_offsets(client, transcript_route, extension, subtitle, start, monkeypatch):
    calls = []
    class SubtitleProvider:
        async def generate_structured(self, context, schema, instructions):
            calls.append(schema.__name__)
            if schema.__name__ == "GeneratedCoverage":
                return {"findings": [dict(objective_index=i,status="unclear",confidence=0,reason="No objective was demonstrated.",evidence=[]) for i in range(len(context["objectives"]))]}
            return dict.fromkeys(schema.model_fields, "Practice functions")
    monkeypatch.setattr(router, "roadmap_generator", SubtitleProvider())
    url, _, _, _ = transcript_route
    response = client.post(url, files={"file": (f"lesson.{extension}", subtitle)})
    assert response.status_code == 201, response.text
    review = response.json()
    assert review["transcript"] == subtitle and len(review["cues"]) == 1
    cue = review["cues"][0]
    assert cue["start_time"] == start
    assert subtitle[cue["start"]:cue["end"]] == "شرح Functions"
    review_url = "/api/v1/reviews/" + review["id"]
    assert client.get(review_url).json()["cues"] == [cue]
    client.post(review_url + "/approve",json={"findings":review["findings"]}).raise_for_status()
    assert client.post(review_url + "/package").json()["mode"] == "ai"
    assert calls == ["GeneratedCoverage", "PackageDraft"]
    assert client.post(url, files={"file": (f"invalid.{extension}", "just text")}).status_code == 422
    assert client.post(url, files={"file": (f"large.{extension}", b"a" * 100_001)}).status_code == 413


def test_inbox_waits_for_stable_file_deduplicates_and_stays_local(
    client, monkeypatch, tmp_path, transcript_route
):
    url, group, session, course = transcript_route

    monkeypatch.setattr(router, "roadmap_generator", DisallowProvider())
    sessions = contextmanager(app.dependency_overrides[get_db])
    folder = tmp_path / group / session
    endpoint = url.removesuffix("/reviews") + "/transcript-folder"
    monkeypatch.delenv("TRANSCRIPT_WATCH_DIR", raising=False)
    assert client.get(endpoint).json()["state"] == "disabled"
    assert client.post(endpoint).status_code == 409
    monkeypatch.setenv("TRANSCRIPT_WATCH_DIR", str(tmp_path))
    assert client.get(endpoint).json()["state"] == "unprepared"
    for _ in range(2):
        info = client.post(endpoint).json()
        assert info["state"] == "ready" and info["path"] == str(folder)
    source = folder / "lesson.vtt"
    source.write_text("WEBVTT\n\n00:01.000 --> 00:04.000\nFunctions\n", encoding="utf-8")
    (folder / "bad.srt").write_text("invalid")
    unrelated = tmp_path / str(uuid4()) / session
    unrelated.mkdir(parents=True)
    (unrelated / "wrong.vtt").write_bytes(source.read_bytes())
    try:
        (folder / "linked.vtt").symlink_to(source)
    except OSError:
        pass  # Windows may disable symlink creation for the current user.
    inbox = Inbox(tmp_path, sessions)
    inbox.scan()
    assert client.get(url).json() == []
    inbox.scan()
    reviews = client.get(url).json()
    assert len(reviews) == 1 and reviews[0]["filename"] == "lesson.vtt"
    review = client.get("/api/v1/reviews/" + reviews[0]["id"]).json()
    assert review["mode"] == "manual" and review["state"] == "draft"
    assert len(client.get(f"/api/v1/courses/{course}/approvals").json()) == 1

    inbox = Inbox(tmp_path, sessions)
    inbox.scan()
    inbox.scan()
    assert len(client.get(url).json()) == 1
    source.write_bytes(source.read_bytes().replace(b"Functions", b"Functions accept arguments"))
    inbox.scan()
    assert len(client.get(url).json()) == 1
    inbox.scan()
    latest = client.get(url).json()[0]
    assert latest["id"] != review["id"]
    client.delete("/api/v1/reviews/"+latest["id"]).raise_for_status()
    restarted = Inbox(tmp_path,sessions)
    restarted.scan()
    restarted.scan()
    assert [row["id"] for row in client.get(url).json()] == [review["id"]]

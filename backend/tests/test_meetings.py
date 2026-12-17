import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from app import meetings, msgraph
from app.db import hosted
from app.main import app
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from test_graph import setup_graph


def test_match_is_conservative():
    group = SimpleNamespace(start_time="10:00", session_duration_minutes=90)
    start = datetime(2026, 1, 8, 8, 10, tzinfo=UTC)
    session = {
        "scheduled": start.date(),
        "target_date": start.date(),
        "session_id": "abc",
        "state": "upcoming",
    }
    assert meetings.match(group, [session], start, "Africa/Cairo") == "abc"
    assert meetings.match(group, [session, session], start, "Africa/Cairo") is None
    assert (
        meetings.match(group, [session], start + timedelta(hours=2), "Africa/Cairo")
        is None
    )
    assert (
        meetings.match(group, [dict(session, state="completed")], start, "Africa/Cairo")
        is None
    )
    assert (
        meetings.match(group, [dict(session, scheduled=None)], start, "Africa/Cairo")
        is None
    )
    assert (
        meetings.match(
            group,
            [dict(session, target_date=start.date() + timedelta(days=1))],
            start,
            "Africa/Cairo",
        )
        is None
    )


def test_graph_paths_and_pagination(monkeypatch):
    graph = msgraph.Graph("fake")
    calls = []

    def read(url, params=None, vtt=False):
        calls.append((url, params, vtt))
        return {
            "value": [{"id": "m/1"}],
            **(
                {"@odata.nextLink": msgraph.GRAPH + "next"}
                if url.endswith("/transcripts")
                else {}
            ),
        }

    monkeypatch.setattr(graph, "get", read)
    link = "https://teams.microsoft.com/meet/123?p=ABC"
    assert graph.resolve(link) == "m/1"
    assert calls[0][1] == {"$filter": f"JoinWebUrl eq '{link}'"}
    assert len(list(graph.transcripts("m/1"))) == 2
    graph.content("m/1", "t+a")
    assert calls[-1] == (
        msgraph.GRAPH + "me/onlineMeetings/m%2F1/transcripts/t%2Ba/content",
        None,
        True,
    )


@pytest.mark.skipif(
    not hosted or os.getenv("TF_TEST_PG") != "1", reason="Disposable PG only"
)
def test_teams_workflow(monkeypatch):
    from app.api.v1 import router
    from test_browser import BrowserProvider, proposal

    for k, v in {
        "CLIENT_ID": "fixture",
        "CLIENT_SECRET": "fixture",
        "TOKEN_KEY": Fernet.generate_key().decode(),
        "REDIRECT_URI": "https://testserver/account",
    }.items():
        monkeypatch.setenv("TEAMS_" + k, v)
    monkeypatch.setenv("TEACHFLOW_INVITE", "fixture")
    monkeypatch.setattr(
        msgraph,
        "exchange",
        lambda **args: ("test", msgraph.vault().encrypt(b"test").decode()),
    )
    monkeypatch.setattr(msgraph.Graph, "resolve", lambda self, url: "meeting")
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    first = tomorrow.replace(hour=10, minute=5)
    events = [
        {"id": "a", "createdDateTime": first.isoformat()},
        {"id": "b", "createdDateTime": (first + timedelta(hours=5)).isoformat()},
        {"id": "old", "createdDateTime": (first - timedelta(days=5)).isoformat()},
    ]
    monkeypatch.setattr(msgraph.Graph, "transcripts", lambda self, meeting: events)
    downloads = []

    def content(self, m, t):
        downloads.append(t)
        return f"WEBVTT\n\n00:00:00.000 --> 00:00:08.000\nA practical exercise {t}".encode()

    monkeypatch.setattr(msgraph.Graph, "content", content)
    base = "/api/v1/meetings"
    with (
        TestClient(app, base_url="https://testserver") as a,
        TestClient(app, base_url="https://testserver") as b,
    ):
        for c in (a, b):
            c.headers["X-TeachFlow"] = "account"
            c.headers["X-TeachFlow"] = (
                c.post(
                    "/auth/register",
                    json={
                        "email": uuid4().hex + "@example.org",
                        "password": "ExamplePassword123!",
                        "invite": "fixture",
                    },
                )
                .raise_for_status()
                .json()["id"]
            )
        assert (
            a.post(
                base + "/transcribe",
                content=b"test",
                headers={"content-type": "audio/webm"},
            ).status_code
            == 422
        )
        cid, _, version = setup_graph(a, monkeypatch)
        plan = (
            a.post("/api/v1/roadmaps/" + version + "/approve").raise_for_status().json()
        )
        monkeypatch.setattr(router, "roadmap_generator", BrowserProvider(proposal()))
        g = (
            a.post(
                "/api/v1/courses/" + cid + "/groups",
                json={
                    "name": "Intro",
                    "start_date": tomorrow.date().isoformat(),
                    "weekday": tomorrow.strftime("%A"),
                    "start_time": "10:00",
                    "session_duration_minutes": 90,
                },
            )
            .raise_for_status()
            .json()["id"]
        )
        state = parse_qs(
            urlsplit(a.post(base + "/connect").raise_for_status().json()["url"]).query
        )["state"][0]
        auth = {"code": "fixture", "state": state}
        assert b.post(base + "/callback", json=auth).status_code == 409
        a.post(base + "/callback", json=auth).raise_for_status()
        assert a.post(base + "/callback", json=auth).status_code == 409
        link = base + "/groups/" + g + "/link"
        params = {"url": "https://teams.microsoft.com/meet/123", "zone": "UTC"}
        assert a.post(link, json=params).status_code == 422
        a.post(link, json=dict(params, consent=True)).raise_for_status()
        meetings.poll_once()
        assert downloads == ["a"]
        assert a.post(base + "/sync").json()["imported"] == 0
        assert downloads == ["a"]
        assert not b.get(base).json()["groups"]
        items = a.get(base).raise_for_status().json()["events"]
        pending = [row for row in items if row["status"] == "pending"]
        assert len(pending) == 1 and len(items) == 2
        event = base + "/events/" + pending[0]["id"]
        choice = {"session": plan["sessions"][1]["id"]}
        assert b.post(event, json=choice).status_code == 404
        review = a.post(event, json=choice).raise_for_status().json()["review"]
        assert downloads == ["a", "b"]
        path = "/api/v1/reviews/" + review
        record = a.get(path).json()
        assert record["mode"] == "ai" and record["state"] == "draft"
        assert b.get(path).status_code == 404
        assert a.post(path + "/package").status_code == 409
        a.post(
            path + "/approve", json={"findings": record["findings"]}
        ).raise_for_status()
        assert a.post(path + "/package").json()["mode"] == "ai"
        a.post(base + "/disconnect").raise_for_status()
        assert a.get(base).json()["account"] is None


def test_long_lesson_verifies_offsets_in_later_excerpt():
    from app.lesson_analysis import assess

    class Provider:
        async def generate_structured(self, context, schema, instructions):
            late = "second section" in context["transcript"]
            quote = "Apply the formula." if late else "Fabricated quote"
            return schema(
                findings=[
                    {
                        "objective_index": 0,
                        "reason": "An example was shown.",
                        "status": "covered",
                        "confidence": 0.9,
                        "evidence": [{"snippet": quote}],
                    }
                ]
            )

    transcript = (
        "Apply the formula. " + "x" * 33100 + " second section. Apply the formula."
    )
    result = assess(transcript, ["Use the formula"], Provider())
    assert result.findings[0].evidence[0].occurrence == 2
    assert (
        assess("A different lesson", ["Use the formula"], Provider()).findings[0].status
        == "unclear"
    )


def test_graph_refresh_rotation_and_origin(monkeypatch):
    from fastapi import HTTPException

    for key, value in {
        "CLIENT_ID": "fixture",
        "CLIENT_SECRET": "fixture",
        "TOKEN_KEY": Fernet.generate_key().decode(),
        "REDIRECT_URI": "https://testserver/account",
    }.items():
        monkeypatch.setenv("TEAMS_" + key, value)

    def exchange(url, data, timeout):
        assert url == msgraph.AUTH + "token"
        assert data["grant_type"] == "refresh_token"
        assert data["refresh_token"] == "old"
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"access_token": "access", "refresh_token": "rotated"},
        )

    monkeypatch.setattr(msgraph.httpx, "post", exchange)
    token, secret = msgraph.refresh(msgraph.vault().encrypt(b"old").decode())
    assert token == "access"
    assert msgraph.vault().decrypt(secret.encode()) == b"rotated"
    with pytest.raises(HTTPException):
        msgraph.Graph(token).get("https://example.org/next")


def test_transcription_needs_permission():
    from app.capture import router
    from fastapi import FastAPI

    isolated = FastAPI()
    isolated.include_router(router)
    client = TestClient(isolated)
    assert (
        client.post(
            "/api/v1/meetings/transcribe",
            content=b"bad",
            headers={"content-type": "audio/webm"},
        ).status_code
        == 422
    )

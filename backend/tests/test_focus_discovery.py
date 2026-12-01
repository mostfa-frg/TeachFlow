import asyncio

import httpx
from sqlalchemy.orm import sessionmaker

from app import focus_discovery, updates
from app.db import get_db
from app.main import app
from test_graph import setup_graph


def test_setup_and_later_groups_trigger_without_click(client, monkeypatch):
    course, proposal, roadmap = setup_graph(client, monkeypatch)
    base = f"/api/v1/courses/{course}"
    monkeypatch.setenv("FOCUS_DISCOVERY_ENABLED", "true")
    requested = []

    def public(request):
        query = request.url.params["q"]
        requested.append(query)
        assert "private" not in query and "cohort" not in query
        return httpx.Response(200, json={"items": [
            {"full_name": "example/lesson", "license": {"spdx_id": "MIT"}, "topics": ["examples"]}
        ]})

    monkeypatch.setattr(updates, "public_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(public)))
    session = app.dependency_overrides[get_db]()
    db = next(session)
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    run = lambda: asyncio.run(focus_discovery.process_one(factory))
    try:
        client.put(base + "/discovery/focus", json={"focus_topics": [".NET", "digital art"]}).raise_for_status()
        for group in ("Cohort A", "Cohort B"):
            client.post(base + "/groups?setup=true", json={"name": group}).raise_for_status()
        assert not run()
        proposal["sessions"][0]["title"] = "Private introduction to ASP.NET Core"
        client.put(f"/api/v1/roadmaps/{roadmap}", json=proposal).raise_for_status()
        client.post(f"/api/v1/roadmaps/{roadmap}/approve").raise_for_status()
        assert run() and not run()
        assert any('".net"' in q and '"asp.net core"' in q for q in requested)
        assert any('"digital art"' in q for q in requested)
        result = client.get(base + "/discovery").json()
        assert result["state"] == "done"
        assert result["last_run"]["at"] > 0 and "matching resources" in result["last_run"]["message"]
        assert [row["source_url"] for row in result["findings"]] == ["https://github.com/example/lesson"]
        client.post(base + "/groups", json={"name": "Cohort C"}).raise_for_status()
        assert run() and not run()
        assert client.post(base + "/groups", json={"name": "Cohort C"}).status_code == 409
        assert not run()
    finally:
        session.close()


def test_group_before_session_and_legacy_course_update(client):
    course = client.post("/api/v1/courses", json={"name": "Studio", "focus_topics": ["Drawing"]}).json()["id"]
    base = f"/api/v1/courses/{course}"
    client.put(base, json={"name": "Studio 2"}).raise_for_status()
    assert client.get(base).json()["focus_topics"] == ["drawing"]
    assert client.put(base + "/discovery/focus", json={"focus_topics": ["https://private"]}).status_code == 422
    client.post(base + "/groups", json={"name": "A"}).raise_for_status()
    assert client.get(base + "/discovery").json()["state"] == "queued"

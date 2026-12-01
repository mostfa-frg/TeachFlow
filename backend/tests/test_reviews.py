from app.api.v1 import router
from app.services import GeneratorNotConfigured
from test_graph import setup_graph


class Manual:
    async def generate_structured(self, *args):
        raise GeneratorNotConfigured()


def test_transcript_evidence_and_individual_approval(client, monkeypatch):
    course, _, rid = setup_graph(client, monkeypatch)
    s = client.post(f"/api/v1/roadmaps/{rid}/approve").json()["sessions"][0]
    url = f"/api/v1/courses/{course}"
    group = client.post(url + "/groups", json={"name": "Saturday"}).json()["id"]
    monkeypatch.setattr(router, "roadmap_generator", Manual())
    route = f"/api/v1/groups/{group}/sessions/{s['id']}/reviews"
    assert client.post(route, files={"file": ("sample.md", "")}).status_code == 422
    review = client.post(
        route, files={"file": ("sample.md", "Functions accept arguments.")}
    ).json()
    assert review["mode"] == "manual" and review["findings"][0]["evidence"] == []
    duplicate = client.post(route, files={"file": ("renamed.md", "Functions accept arguments.")}).json()
    assert duplicate["id"] == review["id"] and "existing review" in duplicate["notice"]
    path = "/api/v1/reviews/" + review["id"]
    assert client.post(path + "/package").status_code == 409
    finding = dict(
        objective_index=0,
        status="covered",
        confidence=0.9,
        evidence=[dict(start=0, end=9, snippet="Functions")],
    )
    assert (
        client.put(path, json={"findings": [dict(finding, evidence=[])]}).status_code
        == 422
    )
    assert (
        client.put(
            path,
            json={
                "findings": [
                    dict(finding, evidence=[dict(start=1, end=9, snippet="Functions")])
                ]
            },
        ).status_code
        == 422
    )
    client.put(path, json={"findings": [finding]}).raise_for_status()
    assert client.get(url + "/approvals").json()[0]["kind"] == "review"
    assert client.post(path + "/approve").status_code == 422
    assert client.post(path + "/approve", json={"findings":[]}).status_code == 409
    client.post(path + "/approve", json={"findings":[finding]}).raise_for_status()
    package = client.post(path + "/package").json()
    assert package["mode"] == "manual" and all(
        v["text"] == "" for v in package["items"].values()
    )
    assert client.get(url + "/approvals").json()[0]["kind"] == "package"
    for key in package["items"]:
        target = f"/api/v1/packages/{package['id']}/items/{key}"
        assert client.put(target, json={"text": "", "approve": True}).status_code == 422
        edited = client.put(target, json={"text": "Instructor draft", "approve": False}).json()
        assert edited["items"][key]["state"] == "draft"
        saved = client.put(
            target, json={"text": "Instructor draft", "approve": True}
        ).json()
    assert saved["state"] == "approved" and client.get(url + "/approvals").json() == []
    assert (
        len(
            [r for r in client.get(url + "/history").json() if r["state"] == "approved"]
        )
        == 7
    )


def test_invalid_provider_findings_open_manual_draft(client, monkeypatch):
    class MissingObjectives:
        async def generate_structured(self, *args):
            return {"findings": []}

    course, _, roadmap = setup_graph(client, monkeypatch)
    session = client.post(f"/api/v1/roadmaps/{roadmap}/approve").json()["sessions"][0]
    group = client.post(f"/api/v1/courses/{course}/groups", json={"name": "Monday"}).json()
    monkeypatch.setattr(router, "roadmap_generator", MissingObjectives())
    response = client.post(f"/api/v1/groups/{group['id']}/sessions/{session['id']}/reviews",
                           files={"file": ("session.txt", "Today we discussed arguments.")})
    response.raise_for_status()
    result = response.json()
    assert result["mode"] == "manual" and result["state"] == "draft" and result["notice"]
    assert all(item["status"] == "unclear" for item in result["findings"])

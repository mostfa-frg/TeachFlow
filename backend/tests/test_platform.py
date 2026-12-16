from uuid import uuid4
import os
from fastapi.testclient import TestClient
import pytest
from app.main import app
from app import search_index
from app.db import hosted
from test_graph import setup_graph


@pytest.mark.skipif(
    not hosted or os.getenv("TF_TEST_PG") != "1",
    reason="Use a disposable PostgreSQL database",
)
def test_instructor_boundary_vector_search_and_handoff(monkeypatch, tmp_path):
    from app.api.v1 import router
    from dataclasses import replace

    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    monkeypatch.setenv("TEACHFLOW_INVITE", "registration-test")
    monkeypatch.setenv("TEACHFLOW_EMBEDDING_MODEL", "fake-model")
    monkeypatch.setenv("TEACHFLOW_RERANKER", "")

    class Vector(list):
        def tolist(self):
            return list(self)

    class Model:
        def encode(self, body, normalize_embeddings):
            if isinstance(body, list):
                return [Vector([1, 0]) for _ in body]
            return Vector([1, 0])

    monkeypatch.setattr(search_index, "encoder", lambda path: Model())
    with (
        TestClient(app, base_url="https://testserver") as a,
        TestClient(app, base_url="https://testserver") as b,
    ):

        def register(c):
            c.headers["X-TeachFlow"] = "account"
            auth = dict(
                email=uuid4().hex + "@example.org",
                password="test passphrase 314159",
                invite="registration-test",
            )
            assert c.get("/api/v1/courses").status_code == 401
            uid = c.post("/auth/register", json=auth).raise_for_status().json()["id"]
            c.headers["X-TeachFlow"] = uid
            c.post(
                "/auth/profile",
                json=dict(
                    name="Tutor",
                    subject="ML",
                    language="Arabic",
                    level="mixed",
                    style="Examples",
                ),
            ).raise_for_status()
            return uid, auth

        first, _ = register(a)
        second, credentials = register(b)
        cid, _, version = setup_graph(a, monkeypatch)
        plan = (
            a.post("/api/v1/roadmaps/" + version + "/approve").raise_for_status().json()
        )
        root = "/api/v1/courses/" + cid
        gid = a.post(root + "/groups", json={"name": "Friday"}).json()["id"]
        a.post(root + "/groups", json={"name": "Other"}).raise_for_status()
        a.put(
            "/api/v1/groups/"
            + gid
            + "/sessions/"
            + plan["sessions"][0]["id"]
            + "/progress",
            json={"state": "completed"},
        ).raise_for_status()
        a.post(
            root + "/materials",
            files={"file": ("cars.txt", "Automobile", "text/plain")},
        ).raise_for_status()
        assert b.get(root).status_code == 404
        assert b.get("/api/v1/groups/" + gid + "/overview").status_code == 404
        assert b.get(root, headers={"X-TeachFlow": first}).status_code == 403
        assert (
            b.post(
                "/api/v1/courses",
                headers={"Origin": "https://invalid.example"},
                json={"name": "x"},
            ).status_code
            == 403
        )

        class Answer:
            async def generate_structured(self, context, schema, instructions):
                assert context["preferences"]["language"] == "Arabic"
                return schema(
                    answer="ok",
                    citations=[
                        dict(ref=s["ref"], quote=s["text"])
                        for s in context["sources"]
                        if s["kind"] == "material"
                    ],
                )

        monkeypatch.setattr(router, "roadmap_generator", Answer())
        for q in ["vehicle", "Automobile"]:
            assert (
                a.post("/api/v1/assistant", json=dict(question=q)).json()["references"][
                    0
                ]["text"]
                == "Automobile"
            )
            assert not b.post("/api/v1/assistant", json=dict(question=q)).json()[
                "references"
            ]
        key = (
            a.post(f"/api/v1/groups/{gid}/handoff?recipient={second}")
            .raise_for_status()
            .json()["id"]
        )
        url = f"/api/v1/handoffs/{key}/accept"
        assert a.post(url).status_code == 404
        assert b.get("/api/v1/handoffs").json()[0]["name"] == "Friday"
        copy = b.post(url).raise_for_status().json()["course_id"]
        assert b.post(url).status_code == 404
        groups = b.get("/api/v1/courses/" + copy + "/groups").json()
        assert [g["name"] for g in groups] == ["Friday"]
        assert (
            b.get("/api/v1/groups/" + groups[0]["id"] + "/progress").json()[0]["state"]
            == "completed"
        )
        assert not b.get("/api/v1/courses/" + copy + "/materials").json()
        assert b.get("/api/v1/courses/" + copy + "/roadmaps/approved").json()[
            "session_edges"
        ]
        b.post("/auth/logout").raise_for_status()
        assert b.get("/auth/me").status_code == 401
        b.post("/auth/login", json=credentials).raise_for_status()
        assert b.get("/auth/me").json()["id"] == second

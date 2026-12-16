import os
from uuid import uuid4

import pytest
from app import search_index
from app.db import hosted
from app.main import app
from fastapi.testclient import TestClient
from test_graph import setup_graph


@pytest.mark.skipif(
    not hosted or os.getenv("TF_TEST_PG") != "1",
    reason="Use a disposable PostgreSQL database",
)
def test_instructor_boundary_vector_search_and_handoff(monkeypatch, tmp_path):
    from dataclasses import replace

    from app.api.v1 import router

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
            auth = {
                "email": uuid4().hex + "@example.org",
                "password": "test passphrase 314159",
                "invite": "registration-test",
            }
            assert c.get("/api/v1/courses").status_code == 401
            uid = c.post("/auth/register", json=auth).raise_for_status().json()["id"]
            c.headers["X-TeachFlow"] = uid
            c.post(
                "/auth/profile",
                json={
                    "name": "Tutor",
                    "subject": "ML",
                    "language": "Arabic",
                    "level": "mixed",
                    "style": "Examples",
                },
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
        overview = a.get(f"/api/v1/groups/{gid}/overview").raise_for_status().json()
        assert overview["sessions"][0]["state"] == "completed"
        assert "completed_objective_indexes" in overview["sessions"][0]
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
                        {"ref": s["ref"], "quote": s["text"]}
                        for s in context["sources"]
                        if s["kind"] == "material"
                    ],
                )

        monkeypatch.setattr(router, "roadmap_generator", Answer())
        for q in ["vehicle", "Automobile"]:
            assert (
                a.post("/api/v1/assistant", json={"question": q}).json()["references"][
                    0
                ]["text"]
                == "Automobile"
            )
            assert not b.post("/api/v1/assistant", json={"question": q}).json()[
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


@pytest.mark.skipif(
    not hosted or os.getenv("TF_TEST_PG") != "1",
    reason="Use a disposable PostgreSQL database",
)
def test_import_is_read_only_and_refuses_nonempty(tmp_path, monkeypatch):
    from dataclasses import replace
    from uuid import UUID

    from app import import_sqlite, models
    from app.db import Base
    from sqlalchemy import create_engine

    monkeypatch.setattr(
        import_sqlite,
        "settings",
        replace(import_sqlite.settings, data_dir=tmp_path / "dest"),
    )
    monkeypatch.setenv("TEACHFLOW_INVITE", "registration-test")
    path = tmp_path / "old.db"
    source = create_engine("sqlite:///" + str(path))
    Base.metadata.create_all(source)
    with source.begin() as conn:
        cid = str(uuid4())
        conn.execute(
            models.Course.__table__.insert().values(id=cid, name="Existing course")
        )
        conn.execute(
            models.Material.__table__.insert().values(
                course_id=cid,
                filename="file.txt",
                storage_name="file.txt",
                extracted_name="extracted.txt",
                size_bytes=5,
                status="processed",
            )
        )
    source.dispose()
    (tmp_path / "materials").mkdir()
    (tmp_path / "materials" / "file.txt").write_text("hello")
    (tmp_path / "materials" / "extracted.txt").write_text("hello")
    before = path.read_bytes()
    with TestClient(app, base_url="https://testserver") as c:
        c.headers["X-TeachFlow"] = "account"
        uid = c.post(
            "/auth/register",
            json={
                "email": uuid4().hex + "@example.org",
                "password": "test-password123",
                "invite": "registration-test",
            },
        ).json()["id"]
        c.headers["X-TeachFlow"] = uid
        import_sqlite.run(path, UUID(uid))
        assert c.get("/api/v1/courses/" + cid).json()["name"] == "Existing course"
        chunks = c.get(f"/api/v1/courses/{cid}/materials").json()[0]["chunks"]
        assert len(chunks) == 1 and chunks[0]["locator"] == "Chars 0–5"
        with pytest.raises(ValueError, match="empty"):
            import_sqlite.run(path, UUID(uid))
        assert path.read_bytes() == before
        assert next((tmp_path / "dest").rglob("file.txt")).read_text() == "hello"

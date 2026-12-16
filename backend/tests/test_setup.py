from dataclasses import replace

from app.api.v1 import router
from app.ingestion import document_chunks
from test_api import StubGenerator, create_course, sample_proposal


def test_calendar_is_editable_preview_with_row_errors(client):
    csv = "name,weekday,start_time,duration_minutes,start_date\nSat,Saturday,09:30,45,2026-11-28\nBad,Someday,08:00,10,broken"
    preview = client.post(
        "/api/v1/calendar/preview", files={"file": ("test.csv", csv)}
    ).json()
    assert len(preview["groups"]) == 1 and preview["errors"][0]["row"] == 3
    data = dict(preview["groups"][0], start_time="11:30")
    course = create_course(client)["id"]
    url = f"/api/v1/courses/{course}/groups"
    assert client.get(url).json() == []
    assert client.post(url, json=data).is_success
    assert client.get(url).json()[0]["start_time"] == "11:30"


def test_ics_weekly_and_bad_event(client):
    body = "BEGIN:VEVENT\nSUMMARY:Lab\nDTSTART:20261128T093000\nDTEND:20261128T101500\nRRULE:FREQ=WEEKLY;BYDAY=SA,MO\nEND:VEVENT\nBEGIN:VEVENT\nSUMMARY:Broken\nEND:VEVENT"
    result = client.post(
        "/api/v1/calendar/preview", files={"file": ("schedule.ics", body)}
    ).json()
    assert [r["weekday"] for r in result["groups"]] == ["Saturday", "Monday"]
    assert [r["start_date"] for r in result["groups"]] == ["2026-11-28", "2026-11-30"]
    assert result["errors"][0]["row"] == 7


def test_chunk_locations():
    assert list(document_chunks("alpha\fbeta", ".pdf"))[1] == (
        "Page 2, chars 0–4",
        "beta",
    )
    assert list(document_chunks("# Intro\nLoops\n# End\n", ".md"))[0] == (
        "Intro, lines 1–2",
        "# Intro\nLoops\n",
    )
    assert list(document_chunks("abc", ".py")) == [("Chars 0–3", "abc")]


def test_code_citations_and_visible_truncation(client, monkeypatch, tmp_path):
    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    monkeypatch.setattr(router, "MAX_EXTRACTED_CHARS", 5)
    course = create_course(client)["id"]
    base = f"/api/v1/courses/{course}"
    m = client.post(
        base + "/materials", files={"file": ("sample.py", "print(123)", "text/plain")}
    ).json()
    chunk = m["chunks"][0]["id"]
    data = sample_proposal(m["id"])
    data["sessions"][0]["supporting_chunk_ids"] = [chunk]
    generator = StubGenerator(data)
    monkeypatch.setattr(router, "roadmap_generator", generator)
    result = client.post(base + "/roadmaps/generate").json()
    assert result["sessions"][0]["supporting_chunk_ids"] == [chunk]
    assert generator.context["chunks"][0]["text"] == "print"
    assert any("omitted" in warning for warning in result["warnings"])
    data["sessions"][0]["supporting_chunk_ids"] = ["missing"]
    assert client.put("/api/v1/roadmaps/" + result["id"], json=data).status_code == 422


def test_unsupported_recurrence_does_not_create_weekly_schedule(client):
    body = "BEGIN:VEVENT\nSUMMARY:Class\nDTSTART:20261128T093000\nDTEND:20261128T103000\nRRULE:FREQ=MONTHLY\nEND:VEVENT"
    preview = client.post(
        "/api/v1/calendar/preview", files={"file": ("schedule.ics", body)}
    ).json()
    assert preview["groups"] == [] and preview["errors"][0]["row"] == 1


def test_old_material_exports_are_indexed_once(client, monkeypatch, tmp_path):
    from app.db import get_db
    from app.main import app
    from app.models import MaterialChunk
    from sqlalchemy import delete

    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    course = create_course(client)["id"]
    path = f"/api/v1/courses/{course}/materials"
    client.post(
        path, files={"file": ("old.txt", "A saved legacy export.", "text/plain")}
    ).raise_for_status()
    dependency = app.dependency_overrides[get_db]()
    db = next(dependency)
    from app.import_sqlite import recover_exports

    db.execute(delete(MaterialChunk))
    recover_exports(db, tmp_path / "materials")
    recover_exports(db, tmp_path / "materials")
    db.commit()
    dependency.close()
    refs = client.get(path).json()[0]["chunks"]
    assert len(refs) == 1 and refs[0]["locator"] == "Chars 0–22"
    assert client.get(path).json()[0]["chunks"] == refs


def test_each_cited_material_has_a_located_chunk(client, monkeypatch, tmp_path):
    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    course = create_course(client)["id"]
    materials = f"/api/v1/courses/{course}/materials"
    short = client.post(materials, files={"file": ("brief.txt", "Functions.", "text/plain")}).json()
    long = client.post(materials, files={"file": ("notes.md", "# One\nFunctions.\n# Two\nLoops.", "text/plain")}).json()
    proposal = sample_proposal(short["id"])
    monkeypatch.setattr(router, "roadmap_generator", StubGenerator(proposal))
    draft = client.post(f"/api/v1/courses/{course}/roadmaps/generate").json()["id"]
    session = proposal["sessions"][0]
    session["supporting_material_ids"] = [short["id"], long["id"]]
    session["supporting_chunk_ids"] = [short["chunks"][0]["id"]]
    url = "/api/v1/roadmaps/" + draft
    assert client.put(url, json=proposal).status_code == 422
    # For a legacy reference to a one-chunk file, the locator is unambiguous.
    session["supporting_chunk_ids"] = [long["chunks"][1]["id"]]
    saved = client.put(url, json=proposal)
    saved.raise_for_status()
    expected = {long["chunks"][1]["id"], short["chunks"][0]["id"]}
    assert set(saved.json()["sessions"][0]["supporting_chunk_ids"]) == expected
    client.post(url + "/approve").raise_for_status()
    assert set(client.get(url).json()["sessions"][0]["supporting_chunk_ids"]) == expected

def test_markdown_fenced_headings_and_overlapping_passages():
    body = "# Lesson\n" + "A paragraph. " * 140 + "\n```python\n# inside code\nprint(1)\n```\n"
    chunks = list(document_chunks(body, ".md"))
    assert all(label.startswith("Lesson") for label, _ in chunks)
    assert sum("```python\n# inside code\nprint(1)\n```" in part for _,part in chunks) == 1
    assert chunks[0][1][-200:] == chunks[1][1][:200]


def test_semantic_and_arabic_retrieval_with_lexical_fallback(client, monkeypatch, tmp_path):
    from contextlib import contextmanager
    from app import search_index
    from app.db import get_db
    from app.main import app
    class Vector(list):
        def tolist(self):
            return list(self)
    class Encoder:
        def encode(self,value,normalize_embeddings):
            return Vector([1,0] if value in ("automobile","vehicle") else [0,1])
    monkeypatch.setattr(search_index,"encoder",lambda path: Encoder())
    monkeypatch.setattr(router,"settings",replace(router.settings,data_dir=tmp_path))
    course=create_course(client)["id"]
    path=f"/api/v1/courses/{course}/materials"
    for term in ["automobile","إِدَارَة"]:
        client.post(path,files={"file":("term.txt",term)}).raise_for_status()
    rows=client.get(path).json()
    with contextmanager(app.dependency_overrides[get_db])() as db:
        ids=search_index.ranked_chunks(db,course,"vehicle",set())
        assert len(ids)==1
        monkeypatch.setattr(search_index,"encoder",lambda path:None)
        arabic=search_index.ranked_chunks(db,course,"ادارة",set())
        assert len(arabic)==1 and arabic!=ids
        assert search_index.ranked_chunks(db,"other","ادارة",set())==[]
    assert len(rows)==2


def test_chunk_failure_cleans_original_and_extracted_files(client, monkeypatch, tmp_path):
    import pytest
    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    def fail(*args):
        raise RuntimeError("Simulated chunk failure")
    monkeypatch.setattr(router,"document_chunks",fail)
    course=create_course(client)["id"]
    endpoint=f"/api/v1/courses/{course}/materials"
    with pytest.raises(RuntimeError,match="Simulated chunk failure"):
        client.post(endpoint,files={"file":("test.txt","Hello")})
    assert not list((tmp_path/"materials").iterdir())
    assert client.get(endpoint).json()==[]

"""Opt-in end-to-end bilingual smoke evaluation using real local weights."""

import os
from dataclasses import replace
from uuid import uuid4

import pytest
from app.api.v1 import router
from app.db import hosted
from app.main import app
from fastapi.testclient import TestClient


@pytest.mark.skipif(
    not hosted or os.getenv("TF_TEST_MODELS") != "1",
    reason="Needs disposable PostgreSQL and both local models",
)
def test_bilingual_search(monkeypatch, tmp_path):
    assert os.environ["TEACHFLOW_EMBEDDING_MODEL"] and os.environ["TEACHFLOW_RERANKER"]
    monkeypatch.setenv("TEACHFLOW_INVITE", "invite")
    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    with TestClient(app, base_url="https://testserver") as c:
        c.headers["X-TeachFlow"] = "account"
        result = c.post(
            "/auth/register",
            json={
                "email": uuid4().hex + "@example.com",
                "password": "temporary-test-123",
                "invite": "invite",
            },
        ).raise_for_status()
        c.headers["X-TeachFlow"] = result.json()["id"]
        inputs = [
            (
                "ml.md",
                "# Regularization\nDropout randomly disables neural network units to reduce overfitting during training.",
            ),
            (
                "db.txt",
                "A database index accelerates SQL queries at the expense of disk space and extra writes.",
            ),
            (
                "app.py",
                "def factorial(n):\n    return n * factorial(n - 1) if n else 1",
            ),
            (
                "vision.txt",
                "تستخدم الشبكات الالتفافية لاستخراج السمات من الصور وتصنيفها.",
            ),
        ]
        for name, body in inputs:
            key = c.post("/api/v1/courses", json={"name": name}).json()["id"]
            c.post(
                f"/api/v1/courses/{key}/materials",
                files={"file": (name, body, "text/plain")},
            ).raise_for_status()

        class Local:
            async def generate_structured(self, context, schema, instructions):
                first = next(s for s in context["sources"] if s["kind"] == "material")
                return schema(answer=first["label"])

        monkeypatch.setattr(router, "roadmap_generator", Local())
        checks = [
            ("How does dropout prevent overfitting?", "ml.md"),
            ("كيف يمكن تسريع استعلامات قاعدة البيانات؟", "db.txt"),
            ("factorial", "app.py"),
            ("How are pictures classified using convolutions?", "vision.txt"),
        ]
        results = []
        for question, expected in checks:
            actual = (
                c.post("/api/v1/assistant", json={"question": question})
                .raise_for_status()
                .json()["answer"]
            )
            results.append((expected, actual))
        print(results)
        assert all(expected in actual for expected, actual in results)


@pytest.mark.skipif(
    os.getenv("TF_TEST_MODELS") != "1",
    reason="Requires local multilingual retrieval models",
)
def test_cross_language_debrief():
    from app.evidence import suggest

    transcript = "A database index speeds up queries by reducing the number of records scanned. Baking bread requires flour and water. The ocean contains salt."
    hits = suggest(transcript, [], {0: "كيف يمكن تسريع استعلامات قاعدة البيانات؟"})
    assert hits[0][0]["snippet"].startswith("A database index")

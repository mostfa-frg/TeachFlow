"""Phase B tests: adaptive retrieval, confidence, tracing, idempotency, jobs, providers, cache, dashboard."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.ai import jobs
from app.ai.evaluation import render_markdown, run_evaluation
from app.ai.evaluation.dashboard import build_dashboard, build_live_metrics, require_admin
from app.ai.observability import recent_runs, trace_workflow, WorkflowTrace
from app.ai.operations import fingerprint, normalize_operation_key, run_idempotent
from app.ai.providers import openai_compat
from app.ai.providers.base import (
    LLMAuthenticationError,
    LLMCapabilityError,
    LLMCompletion,
    LLMError,
    LLMRateLimitError,
    LLMServerError,
    LLMUsage,
    ProviderCapabilities,
    ProviderConfig,
)
from app.ai.providers.openai_compat import OpenAICompatibleProvider
from app.ai.providers.service import LLMService
from app.ai.retrieval.adaptive import fixed_plan, is_exact_keyword_query, plan_query
from app.ai.retrieval.cache import RetrievalCache
from app.ai.retrieval.confidence import (
    ACTIONS,
    CONFIDENCE_HIGH,
    CONFIDENCE_INSUFFICIENT,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    assess_confidence,
)
from app.ai.retrieval.context_compression import compress_context
from app.ai.retrieval.query_rewrite import optimize_query
from app.api.v1 import router
from app.db import Base
from app.models import (
    AIOperation,
    AIWorkflowRun,
    ApprovalEvent,
    Course,
    Material,
)
from test_ai_retrieval import hash_settings, memory_retriever, record
from test_ai_workflows import Planner, Understanding, plan_spec, setup_planning, upload_material
from test_api import create_course


# -- helpers ----------------------------------------------------------------


def make_sessionmaker():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def fake_request(host="203.0.113.5", headers=None):
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/ai/evaluation/dashboard",
            "headers": headers or [],
            "client": (host, 50000),
            "server": ("testserver", 80),
            "scheme": "http",
            "query_string": b"",
        }
    )


class FakeProvider:
    def __init__(self, config, *, error=None, tokens=12):
        self.config = config
        self.error = error
        self.tokens = tokens
        self.calls = 0
        self.last_usage = None
        self.last_tokens = None
        self.last_attempts = 1
        self.last_retry_events = []

    def _finish(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        usage = LLMUsage(provider=self.config.name, model=self.config.model, total_tokens=self.tokens)
        self.last_usage = usage
        self.last_tokens = self.tokens
        return usage

    async def generate_structured(self, context, schema, instructions):
        usage = self._finish()
        return {"ok": True, "provider": usage.provider}

    async def complete(self, messages, **kwargs):
        usage = self._finish()
        return LLMCompletion(text="ok", usage=usage)


def provider_config(name="primary", model="model-a", **capabilities):
    caps = ProviderCapabilities(**capabilities) if capabilities else ProviderCapabilities()
    return ProviderConfig(
        name=name,
        model=model,
        api_key="sk-secret-key",
        base_url="https://provider.test/v1",
        max_retries=0,
        capabilities=caps,
    )


def conf_settings(**overrides):
    retrieval = {
        "confidence_high": 0.72,
        "confidence_medium": 0.5,
        "confidence_low": 0.28,
    }
    retrieval.update(overrides)
    return hash_settings(retrieval=retrieval)


def conf_item(text, score, *, doc="d1", rerank=None, source_type="material", chunk_id=None):
    return {
        "chunk_id": chunk_id or f"{doc}-{score}",
        "document_id": doc,
        "source_type": source_type,
        "text": text,
        "score": score,
        "rerank_score": rerank,
    }


# -- 1. adaptive retrieval routing -----------------------------------------


def test_adaptive_query_plans_route_by_signal():
    settings = hash_settings(
        retrieval={
            "adaptive_enabled": True,
            "top_k": 5,
            "candidate_k": 20,
            "reranker_top_n": 8,
            "max_context_chars": 2000,
        }
    )
    conceptual = plan_query("Explain how Python loops repeat work", settings, semantic_available=False)
    assert conceptual.strategy == "conceptual"
    assert conceptual.dense and conceptual.sparse
    assert "hash_embedding_keeps_sparse" in conceptual.reasons
    assert conceptual.use_parent_context is True
    conceptual_semantic = plan_query("Explain how Python loops repeat work", settings, semantic_available=True)
    assert conceptual_semantic.sparse is False and conceptual_semantic.sparse_limit == 0
    assert conceptual_semantic.dense_limit >= conceptual_semantic.top_k * 3

    keyword = plan_query("def calculate_total(items):", settings)
    assert keyword.strategy == "keyword"
    assert keyword.dense is False and keyword.sparse is True
    assert keyword.top_k == 3
    assert "exact_or_identifier_terms" in keyword.reasons

    transcript = plan_query("What was said at 12:30?", settings)
    assert transcript.strategy == "transcript"
    assert transcript.source_types == ("transcript",)
    assert "timestamp_aware" in transcript.reasons

    explicit_transcript = plan_query("loops", settings, filters={"source_types": ["transcript"]})
    assert explicit_transcript.strategy == "transcript"
    assert "transcript_filter" in explicit_transcript.reasons

    broad = plan_query("Give me an overview of the entire course", settings)
    assert broad.strategy == "parent_child"
    assert broad.use_parent_context is True
    assert broad.max_context_chars > settings.retrieval.max_context_chars
    assert broad.top_k == 7

    filtered = plan_query("loops", settings, filters={"document_id": "m1"})
    assert filtered.strategy == "metadata_filtered"
    assert "explicit_metadata_filter" in filtered.reasons

    session_filtered = plan_query("Explain loops", settings, filters={"session_id": "s1"})
    assert session_filtered.strategy == "metadata_filtered"

    hybrid = plan_query("loop", settings)
    assert hybrid.strategy == "hybrid" and hybrid.reasons == ("default_hybrid",)

    fixed = fixed_plan(settings)
    assert fixed.strategy == "fixed" and fixed.adaptive is False
    assert fixed.dense and fixed.sparse and fixed.use_parent_context


def test_adaptive_retrieval_integrates_with_hybrid_retriever_and_isolation():
    settings = hash_settings(
        retrieval={
            "adaptive_enabled": True,
            "query_cache_enabled": False,
            "compression_enabled": False,
            "reranker_enabled": False,
        }
    )
    retriever = memory_retriever(settings, instructor_id="inst-a")
    retriever.index_records(
        "course-a",
        [
            record("c1", "A loop repeats a block while a condition is true.", document_id="m1"),
            record("c2", "Variables store values for later use.", document_id="m2", locator="Page 2"),
        ],
    )
    retriever.index_records(
        "course-b",
        [record("c9", "A loop repeats a block while a condition is true.", document_id="m9", source_file="other.pdf")],
    )
    adaptive = retriever.search("course-a", "Explain how Python loops repeat work")
    assert adaptive.metrics["adaptive"] is True
    assert adaptive.metrics["strategy"] == "conceptual"
    assert adaptive.metrics["plan"]["strategy"] == "conceptual"
    assert all(item.chunk_id != "c9" for item in adaptive.items)
    assert adaptive.confidence is not None and adaptive.confidence.calibrated is False

    keyword = retriever.search("course-a", "def calculate_total(items):")
    assert keyword.metrics["strategy"] == "keyword"
    assert keyword.metrics["dense_enabled"] is False
    assert keyword.metrics["sparse_enabled"] is True

    fixed = retriever.search("course-a", "Explain how Python loops repeat work", adaptive=False)
    assert fixed.metrics["strategy"] == "fixed"
    assert fixed.metrics["adaptive"] is False

    filtered = retriever.search("course-a", "values", filters={"document_id": "m2"})
    assert filtered.metrics["strategy"] == "metadata_filtered"
    assert filtered.items and all(item.document_id == "m2" for item in filtered.items)

    other = retriever.search("course-b", "Explain how Python loops repeat work")
    assert other.items and all(item.chunk_id == "c9" for item in other.items)


# -- 2. query rewriting -----------------------------------------------------


def test_query_rewrite_preserves_original_resolves_references_and_skips_identifiers():
    plain = optimize_query("What is a condition?")
    assert plain.original == "What is a condition?" and plain.rewritten == plain.original
    assert plain.skipped is True and "no_rewrite_needed" in plain.reasons

    polite = optimize_query("please explain loops")
    assert polite.original == "please explain loops"
    assert polite.rewritten == "explain loops"
    assert "polite_filler_removed" in polite.reasons

    follow_up = optimize_query(
        "How do I iterate over it?",
        history=[{"question": "How do Python lists store items?", "answer": "In contiguous storage."}],
    )
    assert follow_up.original == "How do I iterate over it?"
    assert follow_up.rewritten != follow_up.original
    assert "python lists store items" in follow_up.rewritten
    assert "resolved_reference_from_history" in follow_up.reasons
    assert follow_up.search_queries()[0] == follow_up.original

    exact = optimize_query("def calculate_total(items):")
    assert exact.skipped is True
    assert exact.rewritten == exact.original
    assert "exact_keyword_or_identifier_preserved" in exact.reasons
    assert is_exact_keyword_query('"exact phrase"') is True

    arabic = optimize_query("من فضلك اشرح الحلقات التكرارية في بايثون")
    assert arabic.original == "من فضلك اشرح الحلقات التكرارية في بايثون"
    assert arabic.language == "ar"
    assert arabic.rewritten == "اشرح الحلقات التكرارية في بايثون"

    disabled = optimize_query(
        "please explain loops",
        settings=hash_settings(
            retrieval={"query_rewrite_enabled": False, "query_expansion_enabled": False}
        ),
    )
    assert disabled.skipped is True
    assert disabled.rewritten == "please explain loops"
    assert "query_optimization_disabled" in disabled.reasons
    assert disabled.as_dict()["filters_separate"] is True


# -- 3. query expansion -----------------------------------------------------


def test_query_expansion_short_queries_last_session_and_multi_clause():
    settings = hash_settings(
        retrieval={
            "query_rewrite_enabled": True,
            "query_expansion_enabled": True,
            "max_query_variants": 3,
        }
    )
    short = optimize_query("oop", settings=settings)
    assert short.original == "oop"
    assert short.expansions
    assert "object oriented programming" in short.expansions[0]
    assert "short_query_synonym_expansion" in short.reasons
    assert short.search_queries()[0] == "oop"

    last_time = optimize_query("What did we cover last time?", settings=settings)
    assert any("latest completed session transcript learning objectives" in e for e in last_time.expansions)
    assert "last_session_expansion" in last_time.reasons
    assert len(last_time.expansions) <= 2

    multi = optimize_query("Explain Python loops and Python functions", settings=settings)
    assert len(multi.expansions) == 2
    assert "multi_clause_expansion" in multi.reasons

    limited = optimize_query(
        "What did we cover last time?",
        settings=hash_settings(
            retrieval={
                "query_rewrite_enabled": True,
                "query_expansion_enabled": True,
                "max_query_variants": 2,
            }
        ),
    )
    assert len(limited.expansions) == 1

    no_expansion = optimize_query(
        "What did we cover last time?",
        settings=hash_settings(
            retrieval={"query_rewrite_enabled": True, "query_expansion_enabled": False}
        ),
    )
    assert no_expansion.expansions == ()


# -- 4. context compression -------------------------------------------------


def test_context_compression_dedupes_budgets_and_preserves_metadata():
    candidates = [
        {
            "chunk_id": "c1",
            "document_id": "d1",
            "source_file": "bio.pdf",
            "page_number": 4,
            "start_ms": 120000,
            "context": "Photosynthesis converts light energy into chemical energy inside chloroplasts. " * 12
            + "Chlorophyll absorbs light. "
            + "Unrelated closing sentence about classroom attendance. " * 6,
        },
        {
            "chunk_id": "c2",
            "document_id": "d1",
            "source_file": "bio.pdf",
            "page_number": 5,
            "context": "Photosynthesis converts light energy into chemical energy inside chloroplasts. " * 12
            + "Chlorophyll absorbs light. "
            + "Unrelated closing sentence about classroom attendance. " * 6,
        },
        {
            "chunk_id": "c3",
            "document_id": "d2",
            "source_file": "notes.txt",
            "locator": "Lines 1-2",
            "context": "Attendance is recorded at the start of each class.",
        },
    ]
    snapshot = copy.deepcopy(candidates)
    kept, stats = compress_context(
        candidates,
        "How does photosynthesis convert light energy?",
        max_tokens=90,
        max_chars=900,
        top_k=3,
        enabled=True,
        min_chars=30,
    )
    assert candidates == snapshot
    assert stats["deduped"] == 1
    assert stats["compressed_items"] >= 1
    assert stats["output_tokens"] <= stats["token_budget"] == 90
    assert stats["output_tokens"] < stats["input_tokens"]
    assert stats["fallback_used"] is False
    first = kept[0]
    assert first["chunk_id"] == "c1" and first["document_id"] == "d1"
    assert first["page_number"] == 4 and first["start_ms"] == 120000 and first["source_file"] == "bio.pdf"
    assert "Photosynthesis" in first["context"] or "Chlorophyll" in first["context"]
    assert all(entry["chunk_id"] != "c2" for entry in kept)
    assert [entry["chunk_id"] for entry in kept] == [meta["chunk_id"] for meta in stats["items"]]


def test_context_compression_falls_back_and_respects_disabled_switch():
    long_text = "Photosynthesis converts light energy into chemical energy inside chloroplasts. " * 40
    candidates = [{"chunk_id": "c1", "document_id": "d1", "page_number": 2, "context": long_text}]
    fallback_kept, fallback_stats = compress_context(
        candidates,
        "photosynthesis light energy",
        max_tokens=16,
        max_chars=120,
        top_k=1,
        enabled=True,
        min_chars=100,
    )
    assert fallback_stats["fallback_used"] is True
    assert len(fallback_kept) == 1
    assert fallback_kept[0]["chunk_id"] == "c1" and fallback_kept[0]["page_number"] == 2
    assert fallback_stats["output_tokens"] <= 16

    enabled_kept, enabled_stats = compress_context(
        candidates, "chloroplasts energy", max_tokens=40, max_chars=2000, top_k=1, enabled=True, min_chars=20
    )
    disabled_kept, disabled_stats = compress_context(
        candidates, "chloroplasts energy", max_tokens=1000, max_chars=4000, top_k=1, enabled=False
    )
    assert enabled_stats["compressed_items"] == 1
    assert enabled_stats["output_tokens"] < disabled_stats["output_tokens"]
    assert disabled_stats["compressed_items"] == 0
    assert disabled_kept[0]["context"] == long_text.strip()
    assert len(enabled_kept[0]["context"]) < len(disabled_kept[0]["context"])
    assert candidates[0]["context"] == long_text


# -- 5 & 6. evidence-based confidence and thresholds ------------------------


def test_confidence_levels_use_evidence_signals_not_self_report():
    settings = conf_settings()
    query = "loops repeat condition"
    high_items = [
        conf_item("Loops repeat a block while the condition is true.", 0.95, doc="d1", rerank=0.95, source_type="material"),
        conf_item("A condition controls how loops repeat steps.", 0.92, doc="d2", rerank=0.92, source_type="transcript"),
        conf_item("Repeat loops until the condition changes.", 0.9, doc="d3", rerank=0.9, source_type="transcript"),
    ]
    high = assess_confidence(query, high_items, best_score=0.95, status="sufficient", retrieval_settings=settings)
    assert high.level == CONFIDENCE_HIGH
    assert high.score >= 0.72
    assert high.signals["supporting_sources"] == 3
    assert high.signals["distinct_documents"] == 3
    assert high.signals["evidence_coverage"] == 1.0
    assert high.calibrated is False
    assert high.recommended_action == ACTIONS[CONFIDENCE_HIGH]
    payload = high.as_dict()
    assert payload["calibrated"] is False and "not a calibrated probability" in payload["note"]

    medium_items = [
        conf_item("Loops repeat a block.", 0.62, doc="d1"),
        conf_item("Loops repeat steps again.", 0.6, doc="d1"),
    ]
    medium = assess_confidence(query, medium_items, best_score=0.62, status="sufficient", retrieval_settings=settings)
    assert medium.level == CONFIDENCE_MEDIUM
    assert medium.recommended_action == ACTIONS[CONFIDENCE_MEDIUM]

    low_items = [conf_item("Loops repeat a block.", 0.36, doc="d1")]
    low = assess_confidence(query, low_items, best_score=0.36, status="sufficient", retrieval_settings=settings)
    assert low.level == CONFIDENCE_LOW
    assert low.recommended_action == ACTIONS[CONFIDENCE_LOW]

    none = assess_confidence(query, [], best_score=0.0, status="insufficient_evidence", retrieval_settings=settings)
    assert none.level == CONFIDENCE_INSUFFICIENT and none.score == 0.0
    assert none.recommended_action == ACTIONS[CONFIDENCE_INSUFFICIENT]
    assert "no_sufficient_evidence" in none.reasons

    contradicted_items = [
        conf_item("Loops repeat a condition every time.", 0.95, doc="d1", rerank=0.95),
        conf_item("Loops do not repeat a condition.", 0.95, doc="d2", rerank=0.95),
        conf_item("A condition ends loops.", 0.9, doc="d3", rerank=0.9),
    ]
    contradicted = assess_confidence(
        query, contradicted_items, best_score=0.95, status="sufficient", retrieval_settings=settings
    )
    assert contradicted.signals["contradictions"] >= 1
    assert "possible_contradiction_between_sources" in contradicted.reasons
    assert contradicted.score < assess_confidence(
        query, high_items, best_score=0.95, status="sufficient", retrieval_settings=settings
    ).score


def test_confidence_thresholds_validation_caps_and_actions():
    settings = conf_settings()
    query = "loops repeat condition"
    perfect_items = [
        conf_item("Loops repeat while condition true.", 1.0, doc="d1", rerank=1.0, source_type="material"),
        conf_item("Loops repeat until condition false.", 1.0, doc="d2", rerank=1.0, source_type="transcript"),
        conf_item("Condition drives loops repeat.", 1.0, doc="d3", rerank=1.0, source_type="transcript"),
    ]
    perfect = assess_confidence(query, perfect_items, best_score=1.0, status="sufficient", retrieval_settings=settings)
    assert perfect.level == CONFIDENCE_HIGH and perfect.score == 1.0

    stricter = conf_settings(confidence_high=0.99, confidence_medium=0.9, confidence_low=0.5)
    adjusted = assess_confidence(query, perfect_items, best_score=0.95, status="sufficient", retrieval_settings=stricter)
    assert adjusted.score < 1.0 and adjusted.level != CONFIDENCE_HIGH
    relaxed = conf_settings(confidence_high=0.5, confidence_medium=0.3, confidence_low=0.1)
    boosted = assess_confidence(query, perfect_items, best_score=1.0, status="sufficient", retrieval_settings=relaxed)
    assert boosted.level == CONFIDENCE_HIGH

    capped = assess_confidence(
        query, perfect_items, best_score=1.0, status="low_confidence", retrieval_settings=settings
    )
    assert capped.level == CONFIDENCE_LOW
    assert "retrieval_low_confidence_cap" in capped.reasons

    citations = assess_confidence(
        query,
        perfect_items,
        best_score=1.0,
        status="sufficient",
        retrieval_settings=settings,
        validation={"citations_valid": False},
    )
    assert citations.score == 0.5
    assert citations.level == CONFIDENCE_LOW
    assert "citation_validation_failed" in citations.reasons
    assert "output_validation_cap" in citations.reasons
    assert citations.recommended_action == ACTIONS[CONFIDENCE_LOW]

    consistency = assess_confidence(
        query,
        perfect_items,
        best_score=1.0,
        status="sufficient",
        retrieval_settings=settings,
        validation={"consistency": False},
    )
    assert "task_consistency_failed" in consistency.reasons
    assert consistency.level == CONFIDENCE_LOW

    schema_invalid = assess_confidence(
        query,
        perfect_items,
        best_score=1.0,
        status="sufficient",
        retrieval_settings=settings,
        validation={"schema_valid": False},
    )
    assert schema_invalid.level == CONFIDENCE_INSUFFICIENT
    assert schema_invalid.score == 0.0
    assert schema_invalid.reasons == ("schema_validation_failed", "structured_output_invalid")
    assert schema_invalid.recommended_action == ACTIONS[CONFIDENCE_INSUFFICIENT]

    unordered = conf_settings(confidence_high=0.4, confidence_medium=0.9, confidence_low=0.8)
    ordered = assess_confidence(query, perfect_items, best_score=0.85, status="sufficient", retrieval_settings=unordered)
    assert ordered.thresholds["high"] >= ordered.thresholds["medium"] >= ordered.thresholds["low"]


# -- 7. agent tracing and observability -------------------------------------


def test_workflow_trace_records_steps_retrieval_retries_fallback_and_sanitizes():
    sessions = make_sessionmaker()
    with sessions() as db:
        with trace_workflow(
            "assistant_grounded", db=db, course_id="c1", graph="assistant_graph", request_id="req-123"
        ) as trace:
            trace.add_step("node_a", latency_ms=5, api_key="sk-secret", prompt="private prompt", content="course text")
            trace.record_retrieval(
                strategy="hybrid", status="sufficient", selected=2, confidence_level="high",
                latency_ms=12, cached=False, document_ids=["m1", "m2"],
            )
            trace.record_rerank(reranker="heuristic", candidates=4, latency_ms=3)
            trace.record_provider_retry(provider="openrouter", model="m", attempt=1, delay_seconds=0.5, category="server")
            trace.record_fallback(from_provider="openrouter", to_provider="openai", reason="server")
            trace.record_llm(provider="openai", model="gpt-4.1", fallback_used=True, tokens=42)
            trace.metrics["secret"] = {"authorization": "Bearer abc", "text": "hidden"}

        row = db.scalar(select(AIWorkflowRun).where(AIWorkflowRun.id == trace.run_id))
        assert row is not None
        assert row.request_id == "req-123"
        assert row.graph == "assistant_graph"
        assert row.status == "completed"
        assert row.retry_attempts == 1
        assert row.provider == "openai" and row.model == "gpt-4.1" and row.fallback_used is True
        assert row.metrics["executed_nodes"] == ["node_a"]
        assert row.metrics["retrievals"][0]["selected"] == 2
        assert row.metrics["rerank_results"][0]["reranker"] == "heuristic"
        assert row.metrics["fallback_events"][0]["reason"] == "server"
        serialized = str(row.steps) + str(row.metrics)
        assert "sk-secret" not in serialized
        assert "private prompt" not in serialized
        assert "Bearer abc" not in serialized
        assert "course text" not in serialized

        runs = recent_runs(db)
        assert runs[0]["request_id"] == "req-123"
        assert runs[0]["graph"] == "assistant_graph"
        assert runs[0]["retry_attempts"] == 1
        assert runs[0]["executed_nodes"] == ["node_a"]
        assert runs[0]["fallback_events"][0]["to_provider"] == "openai"


def test_request_id_middleware_propagates_and_sanitizes_headers(client):
    clean = client.get("/api/v1/ai/runs", headers={"X-Request-ID": "trace-abc_123"})
    assert clean.headers["X-Request-ID"] == "trace-abc_123"
    correlation = client.get("/api/v1/ai/runs", headers={"X-Correlation-ID": "corr-1"})
    assert correlation.headers["X-Request-ID"] == "corr-1"
    dirty = client.get("/api/v1/ai/runs", headers={"X-Request-ID": "bad id!<script>"})
    assert dirty.headers["X-Request-ID"] == "badidscript"
    generated = client.get("/api/v1/ai/runs")
    assert generated.headers["X-Request-ID"]


# -- 8. idempotent document ingestion ---------------------------------------


def test_idempotent_material_upload_replays_rejects_mismatch_and_isolates_courses(client, monkeypatch, tmp_path):
    monkeypatch.setattr(router, "settings", replace(router.settings, data_dir=tmp_path))
    course_a = create_course(client, "Course A")["id"]
    course_b = create_course(client, "Course B")["id"]
    url_a = f"/api/v1/courses/{course_a}/materials"
    headers = {"Idempotency-Key": "upload-1"}

    first = client.post(url_a, files={"file": ("loops.txt", "A loop repeats a block.", "text/plain")}, headers=headers)
    assert first.status_code == 201, first.text
    material = first.json()
    second = client.post(url_a, files={"file": ("loops.txt", "A loop repeats a block.", "text/plain")}, headers=headers)
    assert second.status_code == 201
    assert second.json()["id"] == material["id"]
    materials = client.get(f"/api/v1/courses/{course_a}/materials").json()
    assert len([item for item in materials if item["filename"] == "loops.txt"]) == 1
    stored_files = list((tmp_path / "materials").glob("*"))
    assert len([path for path in stored_files if "loops" not in path.name]) <= 2

    operation = client.get("/api/v1/ai/operations/upload-1").json()
    assert operation["kind"] == "material_ingest" and operation["status"] == "completed"
    assert operation["result"]["material_id"] == material["id"]

    conflict = client.post(
        url_a, files={"file": ("loops.txt", "Different content.", "text/plain")}, headers=headers
    )
    assert conflict.status_code == 409
    other_course = client.post(
        f"/api/v1/courses/{course_b}/materials",
        files={"file": ("loops.txt", "A loop repeats a block.", "text/plain")},
        headers={"Idempotency-Key": "upload-2"},
    )
    assert other_course.status_code == 201
    cross = client.post(
        f"/api/v1/courses/{course_b}/materials/{material['id']}/understand"
    )
    assert cross.status_code == 404

    no_key = client.post(url_a, files={"file": ("plain.txt", "Plain text.", "text/plain")})
    no_key_again = client.post(url_a, files={"file": ("plain.txt", "Plain text.", "text/plain")})
    assert no_key.status_code == 201 and no_key_again.status_code == 201
    assert no_key.json()["id"] != no_key_again.json()["id"]

    invalid = client.post(url_a, files={"file": ("plain.txt", "x", "text/plain")}, headers={"Idempotency-Key": "bad key!"})
    assert invalid.status_code == 400


# -- 9. idempotent workflow execution ---------------------------------------


def test_idempotent_understanding_replays_without_duplicate_llm_call(client, monkeypatch, tmp_path):
    course = create_course(client)["id"]
    material = upload_material(client, monkeypatch, tmp_path, course)
    other = upload_material(
        client, monkeypatch, tmp_path, course, name="other.txt", text="Another loop example."
    )
    generator = Understanding(["A loop repeats a block.", "Another loop example."])
    monkeypatch.setattr(router, "roadmap_generator", generator)
    url = f"/api/v1/courses/{course}/materials/{material['id']}/understand"
    headers = {"Idempotency-Key": "understand-1", "X-Request-ID": "req-understand-1"}

    first = client.post(url, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "answered"
    assert len(generator.contexts) == 1

    second = client.post(url, headers=headers)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(generator.contexts) == 1

    conflict = client.post(
        f"/api/v1/courses/{course}/materials/{other['id']}/understand", headers=headers
    )
    assert conflict.status_code == 409

    fresh = client.post(f"/api/v1/courses/{course}/materials/{other['id']}/understand", headers={"Idempotency-Key": "understand-2"})
    assert fresh.status_code == 200 and len(generator.contexts) == 2

    runs = client.get("/api/v1/ai/runs?workflow=material_understanding").json()
    assert sum(1 for run in runs if run["request_id"] == "req-understand-1") == 1

    operation = client.get("/api/v1/ai/operations/understand-1").json()
    assert operation["kind"] == "material_understanding" and operation["status"] == "completed"


def test_idempotent_session_plan_replays_and_rejects_changed_payload(client, monkeypatch, tmp_path):
    _, group, session, _ = setup_planning(client, monkeypatch, tmp_path)
    planner = Planner([plan_spec([60, 30])])
    monkeypatch.setattr(router, "roadmap_generator", planner)
    url = f"/api/v1/groups/{group}/sessions/{session['id']}/plan"
    headers = {"Idempotency-Key": "plan-1"}
    first = client.post(url, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "answered"
    assert len(planner.contexts) == 1

    replay = client.post(url, json={"focus": None}, headers=headers)
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert len(planner.contexts) == 1

    changed = client.post(url, json={"focus": "Practice loops"}, headers=headers)
    assert changed.status_code == 409


def test_run_idempotent_handles_failures_retries_and_active_operations():
    sessions = make_sessionmaker()
    with sessions() as db:
        calls = {"count": 0}

        def succeed():
            calls["count"] += 1
            return {"value": calls["count"]}

        result, op, replayed = run_idempotent(
            db, key="op-1", kind="test", course_id="c1", payload={"x": 1}, fn=succeed
        )
        assert result == {"value": 1} and replayed is False and op["status"] == "completed"
        result2, op2, replayed2 = run_idempotent(
            db, key="op-1", kind="test", course_id="c1", payload={"x": 1}, fn=succeed
        )
        assert result2 == {"value": 1} and replayed2 is True and calls["count"] == 1
        with pytest.raises(HTTPException) as mismatch:
            run_idempotent(db, key="op-1", kind="test", course_id="c1", payload={"x": 2}, fn=succeed)
        assert mismatch.value.status_code == 409
        with pytest.raises(HTTPException) as other_kind:
            run_idempotent(db, key="op-1", kind="other", course_id="c1", payload={"x": 1}, fn=succeed)
        assert other_kind.value.status_code == 409

        attempts = {"count": 0}

        def flaky():
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("temporary")
            return {"ok": True}

        with pytest.raises(RuntimeError):
            run_idempotent(db, key="op-2", kind="test", course_id="c1", payload={}, fn=flaky)
        failed = db.get(AIOperation, "op-2")
        assert failed.status == "failed" and "temporary" in failed.error
        result3, _, replayed3 = run_idempotent(
            db, key="op-2", kind="test", course_id="c1", payload={}, fn=flaky
        )
        assert result3 == {"ok": True} and replayed3 is False
        assert db.get(AIOperation, "op-2").attempts == 2

        active = AIOperation(
            id="op-3", kind="test", course_id="c1", status="running", fingerprint=fingerprint({})
        )
        db.add(active)
        db.commit()
        with pytest.raises(HTTPException) as running:
            run_idempotent(db, key="op-3", kind="test", course_id="c1", payload={}, fn=succeed)
        assert running.value.status_code == 409

        assert normalize_operation_key(None) == ""
        with pytest.raises(HTTPException):
            normalize_operation_key(" ", required=True)


# -- 10. async jobs and recovery --------------------------------------------


def test_stale_operations_are_interrupted_and_retry_is_safe(monkeypatch):
    sessions = make_sessionmaker()
    monkeypatch.setattr(jobs, "SessionLocal", sessions)
    jobs.reset_jobs_for_tests()
    with sessions() as db:
        db.add_all(
            [
                AIOperation(id="queued-1", kind="bulk_index", course_id="c1", status="queued", payload={}),
                AIOperation(id="running-1", kind="bulk_index", course_id="c1", status="running", payload={}),
                AIOperation(id="done-1", kind="bulk_index", course_id="c1", status="completed", progress=100, payload={}),
            ]
        )
        db.commit()
    assert jobs.interrupt_stale_operations() == 2
    with sessions() as db:
        assert db.get(AIOperation, "queued-1").status == "interrupted"
        assert "restarted" in db.get(AIOperation, "queued-1").message
        assert db.get(AIOperation, "running-1").status == "interrupted"
        assert db.get(AIOperation, "done-1").status == "completed"
    # Repeating the recovery is idempotent.
    assert jobs.interrupt_stale_operations() == 0


def test_execute_operation_reports_progress_success_failure_and_cancellation(monkeypatch):
    sessions = make_sessionmaker()
    monkeypatch.setattr(jobs, "SessionLocal", sessions)
    jobs.reset_jobs_for_tests()
    with sessions() as db:
        db.add(
            AIOperation(
                id="job-ok", kind="bulk_index", course_id="c1", status="queued", payload={"course_id": "c1"}
            )
        )
        db.commit()

    seen = {}

    def runner(context):
        context.progress(40, "indexing chunks")
        seen["message"] = "checked"
        return {"chunks_indexed": 3}

    jobs.execute_operation("job-ok", runner)
    with sessions() as db:
        row = db.get(AIOperation, "job-ok")
        assert row.status == "completed" and row.progress == 100
        assert row.result == {"chunks_indexed": 3} and row.attempts == 1
        assert row.finished_at is not None and seen["message"] == "checked"
        existing = AIWorkflowRun(
            id="run-x", workflow="bulk_index", course_id="c1", status="completed", retry_attempts=0
        )
        db.add(existing)
        db.add(
            AIOperation(
                id="job-fail", kind="bulk_index", course_id="c1", status="queued", payload={"course_id": "c1"}
            )
        )
        db.add(
            AIOperation(
                id="job-cancel", kind="bulk_index", course_id="c1", status="queued", payload={"course_id": "c1"}
            )
        )
        db.commit()

    jobs.execute_operation("job-fail", lambda context: (_ for _ in ()).throw(RuntimeError("index exploded")))
    with sessions() as db:
        failed = db.get(AIOperation, "job-fail")
        assert failed.status == "failed" and "RuntimeError: index exploded" in failed.error

    # Cancelled before start: runner is never invoked.
    with sessions() as db:
        row = db.get(AIOperation, "job-cancel")
        row.cancel_requested = True
        db.commit()
    called = {"runner": False}
    jobs.execute_operation("job-cancel", lambda context: called.update(runner=True))
    with sessions() as db:
        assert db.get(AIOperation, "job-cancel").status == "cancelled"
    assert called["runner"] is False

    # Cancelled while running: cooperative check raises JobCancelled.
    with sessions() as db:
        db.add(
            AIOperation(id="job-mid", kind="bulk_index", course_id="c1", status="running", payload={"course_id": "c1"})
        )
        db.commit()

    def mid_runner(context):
        context.progress(20, "started")
        with sessions() as other:
            row = other.get(AIOperation, "job-mid")
            row.cancel_requested = True
            other.commit()
        context.progress(60, "should stop")
        return {"never": True}

    jobs.execute_operation("job-mid", mid_runner)
    with sessions() as db:
        assert db.get(AIOperation, "job-mid").status == "cancelled"
    assert "job-mid" not in jobs._active


def test_enqueue_operation_idempotency_listing_cancel_and_retry(monkeypatch):
    sessions = make_sessionmaker()
    monkeypatch.setattr(jobs, "SessionLocal", sessions)
    jobs.reset_jobs_for_tests()
    submitted = []
    monkeypatch.setattr(
        jobs,
        "submit_operation",
        lambda operation_id, *, kind, course_id, payload: submitted.append((operation_id, kind, course_id, payload)) or True,
    )
    with sessions() as db:
        created = jobs.enqueue_operation(
            db, kind="bulk_index", course_id="c1", payload={"course_id": "c1"}, key="index-1"
        )
        assert created["status"] == "queued" and created["replayed"] is False
        assert submitted == [("index-1", "bulk_index", "c1", {"course_id": "c1"})]
        replay = jobs.enqueue_operation(
            db, kind="bulk_index", course_id="c1", payload={"course_id": "c1"}, key="index-1"
        )
        assert replay["replayed"] is True and len(submitted) == 1
        with pytest.raises(HTTPException) as mismatch:
            jobs.enqueue_operation(
                db, kind="bulk_index", course_id="c2", payload={"course_id": "c2"}, key="index-1"
            )
        assert mismatch.value.status_code == 409
        with pytest.raises(HTTPException) as unsupported:
            jobs.enqueue_operation(db, kind="unknown-kind", course_id="c1", payload={})
        assert unsupported.value.status_code == 409

        cancelled = jobs.request_cancel(db, "index-1")
        assert cancelled["status"] == "cancelled" and cancelled["cancel_requested"] is True
        retried = jobs.retry_operation(db, "index-1")
        assert retried["status"] == "queued" and retried["replayed"] is False
        assert len(submitted) == 2

        row = db.get(AIOperation, "index-1")
        row.status = "running"
        row.cancel_requested = False
        db.commit()
        requested = jobs.request_cancel(db, "index-1")
        assert requested["status"] == "running" and requested["cancel_requested"] is True

        listed = jobs.list_operations(db, kind="bulk_index", course_id="c1")
        assert [item["id"] for item in listed] == ["index-1"]
        assert jobs.list_operations(db, course_id="other") == []
        with pytest.raises(HTTPException) as missing:
            jobs.get_operation(db, "missing")
        assert missing.value.status_code == 404

        # A completed operation is replayed and never resubmitted.
        row.status = "completed"
        row.progress = 100
        row.result = {"done": True}
        db.commit()
        completed = jobs.retry_operation(db, "index-1")
        assert completed["replayed"] is True and len(submitted) == 2
    jobs.reset_jobs_for_tests()


def test_async_index_job_endpoints(client, monkeypatch):
    course = create_course(client)["id"]
    submitted = []
    monkeypatch.setattr(
        jobs,
        "submit_operation",
        lambda operation_id, *, kind, course_id, payload: submitted.append((operation_id, kind, course_id)) or True,
    )
    path = f"/api/v1/courses/{course}/index-jobs"
    first = client.post(path, headers={"Idempotency-Key": "job-key-1"})
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["id"] == "job-key-1" and body["kind"] == "bulk_index"
    assert body["status"] == "queued" and body["replayed"] is False
    replay = client.post(path, headers={"Idempotency-Key": "job-key-1"})
    assert replay.status_code == 202 and replay.json()["replayed"] is True
    assert len(submitted) == 1
    assert client.post("/api/v1/courses/missing/index-jobs").status_code == 404

    listed = client.get(f"/api/v1/ai/operations?course_id={course}").json()
    assert [item["id"] for item in listed] == ["job-key-1"]
    assert client.get("/api/v1/ai/operations/job-key-1").json()["status"] == "queued"
    assert client.get("/api/v1/ai/operations/missing").status_code == 404
    cancelled = client.post("/api/v1/ai/operations/job-key-1/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    retried = client.post("/api/v1/ai/operations/job-key-1/retry")
    assert retried.status_code == 202 and retried.json()["status"] == "queued"
    assert len(submitted) == 2
    jobs.reset_jobs_for_tests()


# -- 11. provider fallback, retries, outage, concurrency, model selection ---


def test_provider_fallback_on_transient_failure_with_trace_and_no_fallback_on_auth():
    primary_cfg = provider_config("openrouter", "openai/gpt-oss-120b")
    fallback_cfg = provider_config("openai", "gpt-4.1")
    primary = FakeProvider(primary_cfg, error=LLMServerError("upstream down", provider="openrouter", model=primary_cfg.model))
    fallback = FakeProvider(fallback_cfg)
    service = LLMService(primary=primary_cfg, fallback=fallback_cfg, primary_provider=primary, fallback_provider=fallback)

    with trace_workflow("provider_test") as trace:
        result = asyncio.run(service.complete([{"role": "user", "content": "hi"}]))
    assert result.text == "ok"
    assert service.last_fallback_used is True
    assert service.last_provider == "openai" and service.last_model == "gpt-4.1"
    assert primary.calls == 1 and fallback.calls == 1
    assert [entry.role for entry in service.history] == ["primary", "fallback"]
    assert trace.fallback_used is True
    assert trace.fallback_events[0]["from_provider"] == "openrouter"
    assert trace.fallback_events[0]["to_provider"] == "openai"
    assert trace.fallback_events[0]["reason"] == "server"

    auth_primary = FakeProvider(
        primary_cfg, error=LLMAuthenticationError("bad key", provider="openrouter", model=primary_cfg.model)
    )
    auth_fallback = FakeProvider(fallback_cfg)
    service_auth = LLMService(
        primary=primary_cfg, fallback=fallback_cfg, primary_provider=auth_primary, fallback_provider=auth_fallback
    )
    with pytest.raises(LLMAuthenticationError):
        asyncio.run(service_auth.complete([{"role": "user", "content": "hi"}]))
    assert auth_primary.calls == 1 and auth_fallback.calls == 0
    assert service_auth.last_fallback_used is False

    status = service.status()
    assert status["primary"]["configured"] is True
    assert "sk-secret-key" not in str(status)


def test_provider_capability_checks_block_incompatible_or_unavailable_fallbacks():
    primary_cfg = provider_config("openrouter", "openai/gpt-oss-120b")
    limited_primary_cfg = provider_config("compat", "limited-primary", structured_output=False, tool_calling=False)
    limited_fallback = provider_config("compat", "limited", structured_output=False, tool_calling=False)
    capable_fallback = provider_config("openai", "gpt-4.1")

    primary = FakeProvider(limited_primary_cfg)
    limited = FakeProvider(limited_fallback)
    service = LLMService(
        primary=limited_primary_cfg, fallback=limited_fallback, primary_provider=primary, fallback_provider=limited
    )
    with pytest.raises(LLMCapabilityError) as error:
        asyncio.run(service.generate_structured({}, None, "instructions"))
    assert error.value.missing == ["structured_output"]
    assert primary.calls == 0 and limited.calls == 0

    weak_primary_cfg = provider_config("compat", "weak", structured_output=False)
    weak_primary = FakeProvider(weak_primary_cfg)
    strong_fallback = FakeProvider(capable_fallback)
    service_skip = LLMService(
        primary=weak_primary_cfg,
        fallback=capable_fallback,
        primary_provider=weak_primary,
        fallback_provider=strong_fallback,
    )
    with trace_workflow("capability_skip") as trace:
        result = asyncio.run(service_skip.generate_structured({}, None, "instructions"))
    assert result["provider"] == "openai"
    assert weak_primary.calls == 0 and strong_fallback.calls == 1
    assert trace.fallback_events[0]["reason"] == "primary_missing_capability"
    assert trace.fallback_events[0]["missing"] == ["structured_output"]

    failing_primary = FakeProvider(
        primary_cfg, error=LLMServerError("down", provider="openrouter", model=primary_cfg.model)
    )
    incompatible = FakeProvider(limited_fallback)
    service_mismatch = LLMService(
        primary=primary_cfg,
        fallback=limited_fallback,
        primary_provider=failing_primary,
        fallback_provider=incompatible,
    )
    with trace_workflow("capability_mismatch") as trace:
        with pytest.raises(LLMCapabilityError) as mismatch:
            asyncio.run(service_mismatch.generate_structured({}, None, "instructions"))
    assert mismatch.value.missing == ["structured_output"]
    assert incompatible.calls == 0
    assert trace.fallback_events[0]["reason"] == "fallback_capability_mismatch"

    tiny_primary_cfg = provider_config("openrouter", "openai/gpt-oss-120b", max_context_tokens=5)
    tiny_primary = FakeProvider(tiny_primary_cfg)
    service_tiny = LLMService(primary=tiny_primary_cfg, primary_provider=tiny_primary)
    with pytest.raises(LLMCapabilityError) as context_error:
        asyncio.run(service_tiny.generate_structured({"big": "x" * 500}, None, "instructions"))
    assert any(item.startswith("context_length:") for item in context_error.value.missing)
    assert tiny_primary.calls == 0


def test_provider_outage_circuit_opens_skips_primary_and_recovers():
    primary_cfg = provider_config("openrouter", "openai/gpt-oss-120b")
    fallback_cfg = provider_config("openai", "gpt-4.1")
    primary = FakeProvider(primary_cfg, error=LLMServerError("down", provider="openrouter", model=primary_cfg.model))
    fallback = FakeProvider(fallback_cfg)
    service = LLMService(
        primary=primary_cfg,
        fallback=fallback_cfg,
        primary_provider=primary,
        fallback_provider=fallback,
        outage_threshold=2,
        outage_cooldown_seconds=60.0,
    )
    with trace_workflow("outage_test") as trace:
        for _ in range(3):
            result = asyncio.run(service.complete([{"role": "user", "content": "hi"}]))
            assert result.text == "ok"
    assert primary.calls == 2
    assert fallback.calls == 3
    assert service.circuit_open is True
    assert any(event["event"] == "circuit_opened" for event in service.outage_events)
    reasons = [event["reason"] for event in trace.fallback_events]
    assert reasons[:2] == ["server", "server"]
    assert reasons[2] == "primary_outage_circuit_open"
    assert trace.metrics["outages"][-1]["event"] == "circuit_opened"

    primary.error = None
    service._primary_open_until = 0.0
    result = asyncio.run(service.complete([{"role": "user", "content": "hi"}]))
    assert result.usage.provider == "openrouter"
    assert service.last_fallback_used is False
    assert service._primary_failure_count == 0
    assert service.circuit_open is False


def test_provider_retries_honor_backoff_jitter_and_retry_after(monkeypatch):
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(openai_compat, "asyncio", SimpleNamespace(sleep=fake_sleep))
    config = ProviderConfig(
        name="openrouter",
        model="openai/gpt-oss-120b",
        api_key="sk-secret",
        base_url="https://openrouter.ai/api/v1",
        max_retries=2,
        retry_backoff_seconds=2.0,
        retry_jitter_seconds=0.0,
        retry_after_cap_seconds=30.0,
    )
    provider = OpenAICompatibleProvider(config)
    calls = {"count": 0}

    async def flaky(payload):
        calls["count"] += 1
        if calls["count"] < 3:
            raise LLMServerError("temporary", provider="openrouter", model=config.model, status=503)
        return {"ok": True}, 5

    monkeypatch.setattr(provider, "_post_once", flaky)
    with trace_workflow("retry_test") as trace:
        body, latency = asyncio.run(provider._post_with_retries({"model": config.model}))
    assert body == {"ok": True} and latency == 5
    assert provider.last_attempts == 3
    assert sleeps == [2.0, 4.0]
    assert [event["delay_seconds"] for event in provider.last_retry_events] == [2.0, 4.0]
    assert [event["jitter_seconds"] for event in provider.last_retry_events] == [0.0, 0.0]
    assert trace.retry_attempts == 2
    assert len(trace.metrics["provider_retries"]) == 2

    sleeps.clear()
    rate_config = replace(config, max_retries=1, retry_backoff_seconds=5.0, retry_jitter_seconds=0.0)
    rate_provider = OpenAICompatibleProvider(rate_config)
    rate_calls = {"count": 0}

    async def limited(payload):
        rate_calls["count"] += 1
        if rate_calls["count"] == 1:
            raise LLMRateLimitError(
                "rate limited", provider="openrouter", model=rate_config.model, status=429, retry_after=0.25
            )
        return {"ok": True}, 2

    monkeypatch.setattr(rate_provider, "_post_once", limited)
    asyncio.run(rate_provider._post_with_retries({"model": rate_config.model}))
    assert sleeps == [0.25]
    assert rate_provider.last_retry_events[0]["retry_after"] == 0.25
    assert rate_provider.last_retry_events[0]["delay_seconds"] == 0.25

    sleeps.clear()
    jitter_config = replace(config, max_retries=1, retry_backoff_seconds=0.0, retry_jitter_seconds=1.0)
    jitter_provider = OpenAICompatibleProvider(jitter_config)
    jitter_calls = {"count": 0}

    async def jittered(payload):
        jitter_calls["count"] += 1
        if jitter_calls["count"] == 1:
            raise LLMServerError("temporary", provider="openrouter", model=jitter_config.model, status=500)
        return {"ok": True}, 1

    monkeypatch.setattr(jitter_provider, "_post_once", jittered)
    asyncio.run(jitter_provider._post_with_retries({"model": jitter_config.model}))
    assert len(sleeps) == 1 and 0.0 <= sleeps[0] <= 1.0
    event = jitter_provider.last_retry_events[0]
    assert 0.0 <= event["jitter_seconds"] <= 1.0

    sleeps.clear()
    auth_provider = OpenAICompatibleProvider(config)
    auth_calls = {"count": 0}

    async def unauthorized(payload):
        auth_calls["count"] += 1
        raise LLMAuthenticationError("bad key", provider="openrouter", model=config.model, status=401)

    monkeypatch.setattr(auth_provider, "_post_once", unauthorized)
    with pytest.raises(LLMAuthenticationError):
        asyncio.run(auth_provider._post_with_retries({"model": config.model}))
    assert auth_calls["count"] == 1 and sleeps == []


def test_provider_concurrency_limit_and_simple_model_selection(monkeypatch):
    primary_cfg = provider_config("openrouter", "openai/gpt-4.1")

    class SlowProvider(FakeProvider):
        async def complete(self, messages, **kwargs):
            await asyncio.sleep(0.2)
            usage = self._finish()
            return LLMCompletion(text="ok", usage=usage)

    async def concurrent_calls():
        service = LLMService(
            primary=primary_cfg, primary_provider=SlowProvider(primary_cfg), max_concurrency=1
        )
        service.concurrency_timeout_seconds = 0.05
        first = asyncio.create_task(service.complete([{"role": "user", "content": "one"}]))
        await asyncio.sleep(0.03)
        second = asyncio.create_task(service.complete([{"role": "user", "content": "two"}]))
        results = await asyncio.gather(first, second, return_exceptions=True)
        return service, results

    limited_service, results = asyncio.run(concurrent_calls())
    assert isinstance(results[0], LLMCompletion)
    assert isinstance(results[1], LLMError) and results[1].category == "timeout"
    assert "concurrency slot" in results[1].message
    assert limited_service.status()["concurrency"]["max_concurrency"] == 1

    monkeypatch.setenv("LLM_SIMPLE_MODEL", "gpt-4.1-mini")
    simple_service = LLMService(primary=primary_cfg)
    assert simple_service.simple_config is not None
    assert simple_service.simple_config.model == "gpt-4.1-mini"
    assert simple_service.status()["model_selection"]["simple_model"] == "gpt-4.1-mini"
    primary_fake = FakeProvider(primary_cfg)
    simple_fake = FakeProvider(simple_service.simple_config)
    simple_service.primary_provider = primary_fake
    simple_service._provider_for = lambda config: simple_fake if config is simple_service.simple_config else primary_fake

    simple_result = asyncio.run(simple_service.complete([{"role": "user", "content": "hi"}], complexity="simple"))
    assert simple_result.usage.model == "gpt-4.1-mini"
    assert simple_fake.calls == 1 and primary_fake.calls == 0
    assert simple_service.last_complexity == "simple"

    standard = asyncio.run(simple_service.complete([{"role": "user", "content": "hi"}]))
    assert standard.usage.model == "openai/gpt-4.1"
    assert primary_fake.calls == 1 and simple_fake.calls == 1
    assert simple_service.last_complexity == "standard"


# -- 12. cache invalidation --------------------------------------------------


def test_retrieval_cache_hits_invalidates_on_index_changes_and_respects_filters():
    settings = hash_settings(
        retrieval={
            "adaptive_enabled": True,
            "query_cache_enabled": True,
            "query_cache_ttl_seconds": 60.0,
            "query_cache_size": 32,
            "compression_enabled": False,
            "reranker_enabled": False,
        }
    )
    retriever = memory_retriever(settings)
    retriever.index_records(
        "course-a",
        [
            record("c1", "Python loops repeat a block while a condition is true.", document_id="m1"),
            record("c2", "Functions return values and accept arguments.", document_id="m2"),
        ],
    )
    retriever.index_records(
        "course-b", [record("c9", "Python loops repeat a block in another course.", document_id="m9")]
    )
    first = retriever.search("course-a", "Python loops repeat condition")
    assert first.metrics["cache_hit"] is False
    second = retriever.search("course-a", "Python loops repeat condition")
    assert second.metrics["cache_hit"] is True
    assert [item.chunk_id for item in second.items] == [item.chunk_id for item in first.items]
    stats = retriever.cache_stats()
    assert stats["hits"] == 1 and stats["sets"] == 1
    assert stats["index_version"] == 2 and stats["generation"] == 2

    filtered = retriever.search("course-a", "Python loops repeat condition", filters={"document_id": "m2"})
    assert filtered.metrics["cache_hit"] is False
    assert [item.chunk_id for item in filtered.items] == ["c2"]
    other_course = retriever.search("course-b", "Python loops repeat condition")
    assert other_course.items and all(item.chunk_id == "c9" for item in other_course.items)

    retriever.index_records(
        "course-a", [record("c1", "Variables store values in memory.", document_id="m1")]
    )
    after_update = retriever.search("course-a", "Python loops repeat condition")
    assert after_update.metrics["cache_hit"] is False
    assert retriever.cache_stats()["generation"] == 3
    fresh = retriever.search("course-a", "Variables store values")
    assert fresh.items and "Variables store values" in fresh.items[0].context

    retriever.delete_document("course-a", "m2")
    after_delete = retriever.search("course-a", "Variables store values")
    assert after_delete.metrics["cache_hit"] is False
    assert retriever.cache_stats()["generation"] == 4
    retriever.delete_course("course-b")
    assert retriever.cache_stats()["generation"] == 5

    disabled = memory_retriever(
        hash_settings(retrieval={"query_cache_enabled": False, "adaptive_enabled": True, "compression_enabled": False})
    )
    disabled.index_records("course-a", [record("c1", "Python loops repeat a block.", document_id="m1")])
    miss_one = disabled.search("course-a", "loops")
    miss_two = disabled.search("course-a", "loops")
    assert miss_one.metrics["cache_hit"] is False and miss_two.metrics["cache_hit"] is False
    assert disabled.cache_stats()["enabled"] is False and disabled.cache_stats()["hits"] == 0


def test_retrieval_cache_ttl_eviction_and_generation_keys(monkeypatch):
    clock = {"now": 100.0}
    module = __import__("app.ai.retrieval.cache", fromlist=["time"])
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    cache = RetrievalCache(enabled=True, ttl_seconds=5.0, max_size=2)
    cache.set(("k", 1), {"value": 1})
    cache.set(("k", 2), {"value": 2})
    assert cache.get(("k", 1)) == {"value": 1}
    cache.set(("k", 3), {"value": 3})
    assert cache.get(("k", 2)) is None
    stats = cache.stats()
    assert stats["evictions"] == 1 and stats["hits"] == 1 and stats["misses"] == 1
    clock["now"] = 106.0
    assert cache.get(("k", 1)) is None
    assert cache.stats()["expired"] == 1

    key_before = cache.key(("x",))
    cache.invalidate()
    key_after = cache.key(("x",))
    assert key_before != key_after and key_after[-1] == 1
    assert cache.stats()["invalidations"] == 1

    disabled = RetrievalCache(enabled=False, ttl_seconds=5.0, max_size=2)
    disabled.set(("a",), 1)
    assert disabled.get(("a",)) is None
    assert disabled.stats()["enabled"] is False

    # Keys include collection, embedding identity, instructor, filters and plan.
    settings = hash_settings(retrieval={"query_cache_enabled": True, "compression_enabled": False})
    retriever = memory_retriever(settings, instructor_id="inst-a")
    collection, info = retriever._collection()
    plan = plan_query("loops", settings)
    parsed = retriever._parse_filters({"document_id": "m1"})
    base = retriever._cache_key(collection, info, "course-a", "loops", parsed, None, plan, True)
    other_instructor = retriever._cache_key(collection, {**info, "identity": "bge@1:1024"}, "course-a", "loops", parsed, None, plan, True)
    other_course = retriever._cache_key(collection, info, "course-b", "loops", parsed, None, plan, True)
    other_filter = retriever._cache_key(
        collection, info, "course-a", "loops", retriever._parse_filters({"document_id": "m2"}), None, plan, True
    )
    other_plan = retriever._cache_key(collection, info, "course-a", "loops", parsed, None, fixed_plan(settings), False)
    assert len({base, other_instructor, other_course, other_filter, other_plan}) == 5


# -- 13 & 14. authorization, data isolation and dashboard metrics ------------


def test_dashboard_authorization_and_no_sensitive_content(client, monkeypatch, tmp_path):
    monkeypatch.setenv("TEACHFLOW_EVALUATION_RESULTS", str(tmp_path / "missing.json"))
    monkeypatch.delenv("TEACHFLOW_ADMIN_TOKEN", raising=False)
    local = client.get("/api/v1/ai/evaluation/dashboard")
    assert local.status_code == 200, local.text
    body = local.json()
    assert body["authorization"]["mode"] == "local_only"
    assert body["offline_evaluation"]["available"] is False
    assert body["live_operational_metrics"]["scope"] == "live_operational_metrics"
    assert "TOP SECRET MATERIAL" not in local.text
    assert "sk-secret" not in local.text

    remote = fake_request(host="203.0.113.9")
    with pytest.raises(HTTPException) as denied:
        require_admin(remote)
    assert denied.value.status_code == 403
    assert "restricted" in denied.value.detail

    monkeypatch.setenv("TEACHFLOW_ADMIN_TOKEN", "s3cret-token")
    assert client.get("/api/v1/ai/evaluation/dashboard").status_code == 403
    assert client.get("/api/v1/ai/evaluation/dashboard", headers={"X-TeachFlow-Admin-Token": "wrong"}).status_code == 403
    allowed = client.get(
        "/api/v1/ai/evaluation/dashboard", headers={"X-TeachFlow-Admin-Token": "s3cret-token"}
    )
    assert allowed.status_code == 200 and allowed.json()["authorization"]["mode"] == "admin_token"
    bearer = client.get(
        "/api/v1/ai/evaluation/dashboard", headers={"Authorization": "Bearer s3cret-token"}
    )
    assert bearer.status_code == 200
    remote_ok = fake_request(
        host="203.0.113.9", headers=[(b"x-admin-token", b"s3cret-token")]
    )
    assert require_admin(remote_ok)["mode"] == "admin_token"
    remote_missing = fake_request(host="203.0.113.9")
    with pytest.raises(HTTPException) as remote_denied:
        require_admin(remote_missing)
    assert remote_denied.value.status_code == 403


def test_dashboard_aggregates_recorded_metrics_filters_and_separates_offline(monkeypatch, tmp_path):
    sessions = make_sessionmaker()
    day1 = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 1, 11, 12, 0, tzinfo=timezone.utc)
    with sessions() as db:
        db.add_all([Course(id="c1", name="Course 1"), Course(id="c2", name="Course 2")])
        db.flush()
        db.add_all(
            [
                AIWorkflowRun(
                    id="r1",
                    workflow="assistant_grounded",
                    course_id="c1",
                    group_id="g1",
                    status="answered",
                    provider="openrouter",
                    model="openai/gpt-oss-120b",
                    fallback_used=False,
                    tokens=100,
                    latency_ms=50,
                    steps=[
                        {"name": "retrieval", "status": "ok"},
                        {"name": "generate", "status": "ok"},
                    ],
                    guardrails={"decisions": []},
                    request_id="req-r1",
                    graph="assistant_graph",
                    retry_attempts=0,
                    metrics={
                        "executed_nodes": ["retrieval", "generate"],
                        "retrievals": [
                            {
                                "strategy": "hybrid",
                                "status": "sufficient",
                                "selected": 2,
                                "latency_ms": 10,
                                "confidence_level": "high",
                                "confidence_score": 0.8,
                                "cache_hit": False,
                            }
                        ],
                        "rerank_results": [{"reranker": "heuristic", "candidates": 4, "latency_ms": 2}],
                        "fallback_events": [],
                    },
                    created_at=day1,
                ),
                AIWorkflowRun(
                    id="r2",
                    workflow="assistant_grounded",
                    course_id="c2",
                    group_id="g2",
                    status="failed",
                    provider="openai",
                    model="gpt-4.1",
                    fallback_used=True,
                    tokens=50,
                    latency_ms=150,
                    steps=[{"name": "retrieval", "status": "failed"}],
                    guardrails={"decisions": []},
                    request_id="req-r2",
                    graph="assistant_graph",
                    retry_attempts=2,
                    metrics={
                        "executed_nodes": ["retrieval"],
                        "retrievals": [
                            {
                                "strategy": "keyword",
                                "status": "failed",
                                "selected": 0,
                                "latency_ms": 20,
                                "confidence_level": "insufficient",
                                "confidence_score": 0.0,
                                "cache_hit": True,
                            }
                        ],
                        "rerank_results": [],
                        "fallback_events": [{"from_provider": "openrouter", "to_provider": "openai"}],
                    },
                    created_at=day2,
                ),
            ]
        )
        db.add_all(
            [
                ApprovalEvent(course_id="c1", entity_id="s1", item="session_plan", state="approved"),
                ApprovalEvent(course_id="c1", entity_id="s2", item="session_plan", state="rejected"),
                Material(
                    id="m1",
                    course_id="c1",
                    filename="loops.txt",
                    media_type="text/plain",
                    size_bytes=10,
                    storage_name="loops.txt",
                    extracted_name="loops.extracted.txt",
                    status="processed",
                ),
                AIOperation(
                    id="bi1",
                    kind="bulk_index",
                    course_id="c1",
                    status="completed",
                    progress=100,
                    payload={"course_id": "c1"},
                    attempts=1,
                    started_at=day1,
                    finished_at=day1 + timedelta(seconds=2),
                ),
            ]
        )
        db.commit()
        offline_path = tmp_path / "evaluation-results.json"
        offline_path.write_text(
            '{"environment":{"generated_at":"2026-01-01T00:00:00+00:00"},"retrieval":{"embedding":{"backend":"hash"}}}',
            encoding="utf-8",
        )
        monkeypatch.setenv("TEACHFLOW_EVALUATION_RESULTS", str(offline_path))
        monkeypatch.setenv(
            "LLM_COST_PER_MILLION_TOKENS",
            '{"openai/gpt-oss-120b": 1.0, "gpt-4.1": 2.0}',
        )
        report = build_dashboard(db)
        live = report["live_operational_metrics"]
        assert live["recorded_runs"] == 2 and live["has_data"] is True
        assert report["offline_evaluation"]["available"] is True
        assert report["offline_evaluation"]["separate_from_live"] is True
        assert report["offline_evaluation"]["generated_at"] == "2026-01-01T00:00:00+00:00"

        retrieval = live["retrieval"]
        assert retrieval["recorded"] is True and retrieval["samples"] == 2
        assert retrieval["avg_selected"] == 1.0
        assert retrieval["avg_latency_ms"] == 15.0
        assert retrieval["confidence_levels"] == {"high": 1, "insufficient": 1}
        assert retrieval["strategies"] == {"hybrid": 1, "keyword": 1}
        assert retrieval["cache_hit_rate"] == 0.5
        assert retrieval["refinement_attempts"] == 0
        assert live["system"]["rerank"]["samples"] == 1
        assert live["system"]["rerank"]["avg_latency_ms"] == 2.0

        generation = live["generation"]
        assert generation["total_runs"] == 2
        assert generation["avg_tokens"] == 75.0
        assert generation["avg_latency_ms"] == 100.0
        assert generation["faithfulness"] is None
        assert generation["unsupported_claim_rate"] is None

        agent = live["agent"]
        assert agent["total_runs"] == 2 and agent["successful_runs"] == 1 and agent["failed_runs"] == 1
        assert agent["success_rate"] == 0.5
        assert agent["steps"] == 3 and agent["failed_steps"] == 1
        assert agent["node_failure_rate"] == round(1 / 3, 4)
        assert agent["nodes"]["retrieval"] == {"runs": 2, "failures": 1, "failure_rate": 0.5}
        assert agent["retry_rate"] == 0.5 and agent["avg_retry_attempts"] == 1.0
        assert agent["avg_execution_time_ms"] == 100.0
        assert agent["human_approval"] == {"approved": 1, "rejected": 1, "approval_rate": 0.5}
        assert agent["workflows"]["assistant_grounded"]["runs"] == 2
        assert agent["workflows"]["assistant_grounded"]["success_rate"] == 0.5
        assert agent["workflows"]["assistant_grounded"]["retry_attempts"] == 2

        provider = live["provider"]
        assert provider["usage_counts"] == {"openrouter": 1, "openai": 1}
        assert provider["primary_runs"] == 1 and provider["fallback_runs"] == 1
        assert provider["fallback_rate"] == 0.5 and provider["failure_rate"] == 0.5
        assert provider["tokens"] == {"recorded_runs": 2, "total": 150, "mean": 75.0}
        assert provider["estimated_cost_available"] is True
        assert provider["estimated_cost"]["amount"] == 0.0002
        assert provider["estimated_cost"]["covered_runs"] == 2
        assert provider["estimated_cost"]["complete"] is True
        assert provider["latency_ms"]["mean_ms"] == 100.0

        system = live["system"]
        assert system["ingestion"]["materials"] == 1
        assert system["ingestion"]["success_rate"] == 1.0
        assert system["indexing"]["operations"] == 1 and system["indexing"]["completed"] == 1
        assert system["indexing"]["avg_duration_ms"] == 2000.0
        assert system["embedding_generation_latency_ms"] is None
        assert system["retrieval"]["samples"] == 2

        filtered_provider = build_live_metrics(db, provider="openai")
        assert filtered_provider["recorded_runs"] == 1
        assert filtered_provider["agent"]["success_rate"] == 0.0
        assert filtered_provider["provider"]["fallback_rate"] == 1.0
        dated = build_live_metrics(db, date_from=date(2026, 1, 11), date_to=date(2026, 1, 11))
        assert dated["recorded_runs"] == 1
        assert dated["agent"]["workflows"]["assistant_grounded"]["runs"] == 1
        by_workflow = build_live_metrics(db, workflow="assistant_grounded", model="gpt-4.1")
        assert by_workflow["recorded_runs"] == 1
        assert by_workflow["options"]["workflows"] == ["assistant_grounded"]
        assert set(by_workflow["options"]["providers"]) == {"openrouter", "openai"}
        with pytest.raises(HTTPException) as invalid_range:
            build_live_metrics(db, date_from=date(2026, 1, 12), date_to=date(2026, 1, 10))
        assert invalid_range.value.status_code == 422

        monkeypatch.delenv("LLM_COST_PER_MILLION_TOKENS")
        without_pricing = build_live_metrics(db)
        assert without_pricing["provider"]["estimated_cost_available"] is False
        assert without_pricing["provider"]["estimated_cost"] is None
        assert "LLM_COST_PER_MILLION_TOKENS" in without_pricing["provider"]["estimated_cost_note"]

        monkeypatch.setenv("TEACHFLOW_EVALUATION_RESULTS", str(tmp_path / "absent.json"))
        missing = build_dashboard(db)["offline_evaluation"]
        assert missing["available"] is False and "evaluate_ai.py" in missing["reason"]

        empty = build_live_metrics(db, workflow="nothing")
        assert empty["recorded_runs"] == 0 and empty["has_data"] is False
        assert empty["retrieval"]["recorded"] is False
        assert empty["retrieval"]["avg_latency_ms"] is None
        assert empty["agent"]["success_rate"] is None


# -- 14. evaluation metric calculations and enhancement harness -------------


def test_enhancement_evaluation_report_and_markdown_section():
    report = run_evaluation(live=False)
    enhancements = report["enhancements"]
    assert enhancements["k"] == 4
    assert set(enhancements["variants"]) == {"fixed_baseline", "adaptive", "adaptive_compressed"}
    for variant in enhancements["variants"].values():
        result = variant["metrics"]
        assert 0.0 <= result["precision_at_k"] <= 1.0
        assert 0.0 <= result["recall_at_k"] <= 1.0
        assert 0.0 <= result["mrr"] <= 1.0
        assert 0.0 <= result["ndcg_at_k"] <= 1.0
        assert result["isolation_violations"] == 0
        assert variant["latency_ms"]["count"] == 12
        assert len(variant["per_query"]) == 12

    fixed = enhancements["variants"]["fixed_baseline"]
    adaptive = enhancements["variants"]["adaptive"]
    compressed = enhancements["variants"]["adaptive_compressed"]
    assert fixed["config"]["adaptive_enabled"] is False
    assert adaptive["config"]["adaptive_enabled"] is True
    assert adaptive["routing"]["strategies"]
    assert adaptive["context"]["token_ratio"] <= 1.0
    assert compressed["context"]["token_ratio"] <= adaptive["context"]["token_ratio"]

    optimization = enhancements["query_optimization"]
    assert optimization["summary"] == {"cases": 6, "passed": 6, "pass_rate": 1.0}
    confidence = enhancements["confidence"]
    assert confidence["calibrated"] is False
    assert confidence["summary"] == {"cases": 5, "passed": 5, "pass_rate": 1.0}
    compression = enhancements["compression"]
    assert compression["checks"]["reduced_tokens"] is True
    assert compression["checks"]["deduped_overlap"] is True
    assert compression["checks"]["metadata_preserved"] is True
    assert compression["checks"]["token_budget_respected"] is True
    assert compression["checks"]["fallback_not_needed"] is True
    assert compression["checks"]["relevant_evidence_retained"] is True
    assert compression["output_tokens"] < compression["input_tokens"]
    cache = enhancements["cache"]
    assert cache["queries"] == 12
    assert cache["hits"] == 12 and cache["hit_rate"] == 1.0
    assert cache["consistent_results"] == 12
    assert cache["second_pass_latency_ms"]["mean_ms"] <= cache["first_pass_latency_ms"]["mean_ms"]

    markdown = render_markdown(report)
    assert "## Retrieval enhancements (adaptive routing, compression, query optimization, confidence)" in markdown
    assert "| fixed_baseline |" in markdown and "| adaptive |" in markdown
    assert "not calibrated probabilities" in markdown

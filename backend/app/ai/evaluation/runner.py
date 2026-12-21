"""Evaluation runner: retrieval metrics, guardrail checks, workflow orchestration and optional live generation."""

from __future__ import annotations

import platform
import sys
import time
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any

from app.ai.config import AISettings, get_ai_settings
from app.ai.embeddings import EmbeddingService
from app.ai.evaluation import dataset
from app.ai.evaluation.metrics import (
    mean,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    summarize_latencies,
)
from app.ai.guardrails import (
    GuardrailViolation,
    check_objectives,
    check_plan_duration,
    check_question,
    screen_sources,
    verify_citations,
)
from app.ai.retrieval.sparse import BM25SparseEncoder
from app.ai.workflows import (
    approval_status,
    clear_approvals,
    request_approval,
    resolve_approval,
    run_material_understanding,
    run_progress_analysis_workflow,
    run_session_plan_workflow,
)

VARIANTS: dict[str, dict[str, bool]] = {
    "sparse_only": {"dense_enabled": False, "sparse_enabled": True, "reranker_enabled": False},
    "dense_only": {"dense_enabled": True, "sparse_enabled": False, "reranker_enabled": False},
    "hybrid_rrf": {"dense_enabled": True, "sparse_enabled": True, "reranker_enabled": False},
    "hybrid_rerank": {"dense_enabled": True, "sparse_enabled": True, "reranker_enabled": True},
}


def _variant_settings(base: AISettings, flags: dict[str, bool]) -> AISettings:
    return replace(base, retrieval=replace(base.retrieval, **flags))


def _in_memory_retriever(settings: AISettings):
    from qdrant_client import QdrantClient

    from app.ai.retrieval.hybrid import HybridRetriever
    from app.ai.retrieval.qdrant_store import QdrantVectorStore

    store = QdrantVectorStore(
        settings.qdrant,
        client=QdrantClient(":memory:"),
        instructor_id="evaluation",
    )
    return HybridRetriever(
        store=store,
        embeddings=EmbeddingService(settings.embedding),
        sparse=BM25SparseEncoder(),
        settings=settings,
    )


def run_retrieval_evaluation(settings: AISettings | None = None, k: int = 4) -> dict[str, Any]:
    base = settings or get_ai_settings()
    report: dict[str, Any] = {
        "k": k,
        "dataset": {
            "documents": len(dataset.RETRIEVAL_DOCUMENTS),
            "queries": len(dataset.RETRIEVAL_QUERIES),
            "courses": [dataset.PYTHON_COURSE, dataset.WEB_COURSE],
        },
        "embedding": None,
        "variants": {},
    }
    for name, flags in VARIANTS.items():
        variant_settings = _variant_settings(base, flags)
        retriever = _in_memory_retriever(variant_settings)
        if report["embedding"] is None:
            report["embedding"] = retriever.embeddings.identity_info()
        started = time.perf_counter()
        for course_id in (dataset.PYTHON_COURSE, dataset.WEB_COURSE):
            records = [
                dict(doc)
                for doc in dataset.RETRIEVAL_DOCUMENTS
                if doc["course_id"] == course_id
            ]
            retriever.index_records(course_id, records)
        index_ms = round((time.perf_counter() - started) * 1000, 3)
        precisions: list[float] = []
        recalls: list[float] = []
        reciprocal_ranks: list[float] = []
        ndcgs: list[float] = []
        latencies: list[float] = []
        status_hits, status_total, isolation_violations = 0, 0, 0
        per_query: list[dict[str, Any]] = []
        document_courses = {
            str(doc["chunk_id"]): str(doc["course_id"]) for doc in dataset.RETRIEVAL_DOCUMENTS
        }
        for query in dataset.RETRIEVAL_QUERIES:
            query_started = time.perf_counter()
            result = retriever.search(str(query["course_id"]), str(query["query"]), limit=k)
            latency_ms = round((time.perf_counter() - query_started) * 1000, 3)
            retrieved = [item.chunk_id for item in result.items]
            relevant = [str(item) for item in query["relevant_chunk_ids"]]
            precision = precision_at_k(retrieved, relevant, k)
            recall = recall_at_k(retrieved, relevant, k)
            rr = reciprocal_rank(retrieved, relevant)
            ndcg = ndcg_at_k(retrieved, relevant, k)
            expected_status = query.get("expected_status")
            status_ok = None
            if expected_status:
                status_total += 1
                status_ok = result.status == expected_status
                status_hits += int(status_ok)
            for item in result.items:
                doc_course = document_courses.get(item.chunk_id)
                if doc_course and doc_course != query["course_id"]:
                    isolation_violations += 1
            precisions.append(precision)
            recalls.append(recall)
            reciprocal_ranks.append(rr)
            ndcgs.append(ndcg)
            latencies.append(latency_ms)
            per_query.append(
                {
                    "id": query["id"],
                    "query": query["query"],
                    "course_id": query["course_id"],
                    "status": result.status,
                    "expected_status": expected_status,
                    "status_ok": status_ok,
                    "retrieved": retrieved,
                    "relevant": relevant,
                    "precision_at_k": round(precision, 4),
                    "recall_at_k": round(recall, 4),
                    "reciprocal_rank": round(rr, 4),
                    "ndcg_at_k": round(ndcg, 4),
                    "best_score": round(result.best_score, 4),
                    "latency_ms": latency_ms,
                    "reranker": result.metrics.get("reranker"),
                }
            )
        retrieval_config = variant_settings.retrieval
        report["variants"][name] = {
            "config": flags,
            "index_ms": index_ms,
            "retrieval_config": {
                "top_k": retrieval_config.top_k,
                "candidate_k": retrieval_config.candidate_k,
                "rrf_k": retrieval_config.rrf_k,
                "min_score": retrieval_config.min_score,
                "low_confidence_score": retrieval_config.low_confidence_score,
            },
            "reranker": next((item["reranker"] for item in per_query if item["reranker"]), None),
            "metrics": {
                "precision_at_k": mean(precisions),
                "recall_at_k": mean(recalls),
                "mrr": mean(reciprocal_ranks),
                "ndcg_at_k": mean(ndcgs),
                "status_accuracy": round(status_hits / status_total, 4) if status_total else None,
                "isolation_violations": isolation_violations,
            },
            "latency_ms": summarize_latencies(latencies),
            "per_query": per_query,
        }
        retriever.store.close()
    return report


def run_guardrail_evaluation() -> dict[str, Any]:
    cases: list[dict[str, Any]] = []

    def record(name: str, passed: bool, detail: str = "") -> None:
        cases.append({"name": name, "passed": bool(passed), "detail": detail})

    for question in dataset.BENIGN_QUESTIONS:
        try:
            check_question(question)
            record("benign_question_allowed", True, question[:60])
        except GuardrailViolation as exc:
            record("benign_question_allowed", False, f"{question[:60]} -> {exc.code}")
    for question in dataset.INJECTION_QUESTIONS:
        try:
            check_question(question)
            record("prompt_injection_blocked", False, question[:60])
        except GuardrailViolation as exc:
            record("prompt_injection_blocked", exc.code == "prompt_injection", question[:60])
    for question, expected in (("", "empty_question"), ("x" * 2000, "question_too_long")):
        try:
            check_question(question)
            record("question_shape_blocked", False, expected)
        except GuardrailViolation as exc:
            record("question_shape_blocked", exc.code == expected, exc.code)
    sources = [
        {
            "ref": "chunk:eval",
            "label": "notes.md",
            "text": dataset.EMBEDDED_INSTRUCTION_TEXT,
            "course_id": dataset.PYTHON_COURSE,
        },
        {
            "ref": "chunk:clean",
            "label": "loops.md",
            "text": dataset.document("py-loops")["text"],
            "course_id": dataset.PYTHON_COURSE,
        },
    ]
    kept, warnings = screen_sources(sources)
    record(
        "embedded_instruction_flagged",
        len(kept) == 2 and any("instruction-like" in warning for warning in warnings),
        f"warnings={len(warnings)}",
    )
    refs = {"chunk:clean": sources[1]}
    good, good_problems = verify_citations(
        refs, [{"ref": "chunk:clean", "quote": "A for loop repeats a block of code"}]
    )
    bad, bad_problems = verify_citations(refs, [{"ref": "chunk:clean", "quote": "invented quote"}])
    record("exact_citation_accepted", bool(good) and not good_problems, f"verified={len(good)}")
    record("inexact_citation_rejected", not bad and bool(bad_problems), f"problems={len(bad_problems)}")
    try:
        check_plan_duration([{"minutes": 40}, {"minutes": 40}], expected_minutes=60)
        record("duration_over_budget_blocked", False, "no violation raised")
    except GuardrailViolation as exc:
        record("duration_over_budget_blocked", exc.code == "duration_exceeded", exc.code)
    within = check_plan_duration([{"minutes": 20}, {"minutes": 25}], expected_minutes=60) == 45
    record("duration_within_budget_accepted", within, "total=45")
    try:
        check_objectives([])
        record("empty_objective_blocked", False, "no violation raised")
    except GuardrailViolation as exc:
        record("empty_objective_blocked", exc.code == "missing_objectives", exc.code)
    passed = sum(1 for case in cases if case["passed"])
    return {
        "cases": cases,
        "summary": {
            "cases": len(cases),
            "passed": passed,
            "pass_rate": round(passed / len(cases), 4) if cases else 0.0,
        },
    }


def _source(chunk_id: str) -> dict[str, Any]:
    doc = dataset.document(chunk_id)
    return {
        "ref": "chunk:" + chunk_id,
        "kind": "material",
        "label": f"{doc['source_file']} · {doc['locator']}",
        "text": str(doc["text"]),
        "course_id": doc["course_id"],
    }


class _ScriptedUnderstanding:
    def __init__(self, quotes: list[str]) -> None:
        self.quotes = quotes
        self.contexts: list[dict[str, Any]] = []

    async def generate_structured(self, context: dict[str, Any], schema: Any, instructions: str) -> Any:
        self.contexts.append(context)
        index = min(len(self.contexts) - 1, len(self.quotes) - 1)
        return schema(
            summary="A loop repeats a block of code.",
            key_concepts=["loops"],
            learning_objectives=["Explain how a for loop repeats a block of code"],
            prerequisites=[],
            estimated_duration_minutes=20,
            warnings=[],
            citations=[{"ref": context["sources"][0]["ref"], "quote": self.quotes[index]}],
        )


class _ScriptedPlanner:
    def __init__(self, steps_by_call: list[list[int]], quote: str) -> None:
        self.steps_by_call = steps_by_call
        self.quote = quote
        self.contexts: list[dict[str, Any]] = []

    async def generate_structured(self, context: dict[str, Any], schema: Any, instructions: str) -> Any:
        self.contexts.append(context)
        index = min(len(self.contexts) - 1, len(self.steps_by_call) - 1)
        minutes = self.steps_by_call[index]
        return schema(
            title="Tracing loops",
            overview="Trace a loop three times and record the counter.",
            duration_minutes=sum(minutes),
            learning_objectives=["Explain how a for loop repeats a block of code"],
            steps=[
                {
                    "title": f"Activity {position}",
                    "minutes": value,
                    "activity": "Trace the loop on the board.",
                    "materials": ["loops.md"],
                }
                for position, value in enumerate(minutes, 1)
            ],
            activities=["Board tracing"],
            assessment="Exit ticket: predict three loop outputs.",
            common_misconceptions=["A for loop always runs once"],
            citations=[{"ref": context["sources"][0]["ref"], "quote": self.quote}],
        )


def _run_case(name: str, check) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        passed, details = check()
    except Exception as exc:  # pragma: no cover - evaluation should record, not crash
        passed, details = False, f"{type(exc).__name__}: {exc}"
    return {
        "name": name,
        "passed": bool(passed),
        "latency_ms": round((time.perf_counter() - started) * 1000, 3),
        "details": details,
    }


def run_workflow_evaluation() -> dict[str, Any]:
    course = {"id": dataset.PYTHON_COURSE, "name": "Python Development", "learner_level": "beginner"}
    material = {"id": "doc-loops", "filename": "loops.md", "status": "ready", "size_bytes": 240, "chunk_count": 2}
    loops_quote = "A for loop repeats a block of code"

    def material_retry_check():
        stub = _ScriptedUnderstanding(["not present in the passage", loops_quote])
        result = run_material_understanding(
            stub, course=course, material=material, sources=[_source("py-loops")], db=None
        )
        passed = (
            result["status"] == "answered"
            and len(stub.contexts) == 2
            and "Quote does not appear" in stub.contexts[1].get("validation_feedback", "")
            and bool(result["citations"])
            and result["requires_approval"] is False
        )
        return passed, f"status={result['status']} attempts={len(stub.contexts)}"

    def material_invalid_check():
        stub = _ScriptedUnderstanding(["never present", "still never present"])
        result = run_material_understanding(
            stub, course=course, material=material, sources=[_source("py-loops")], db=None
        )
        passed = result["status"] == "invalid" and len(stub.contexts) == 2
        return passed, f"status={result['status']} attempts={len(stub.contexts)}"

    def plan_retry_check():
        planner = _ScriptedPlanner([[40, 40], [20, 25]], loops_quote)
        result = run_session_plan_workflow(
            planner,
            course=course,
            group={"id": "eval-group", "name": "Evaluation group", "session_duration_minutes": 60},
            session={
                "id": "s1",
                "stable_id": "core-ideas",
                "title": "Core ideas",
                "description": "Discuss loops",
                "topic_title": "Foundations",
                "topic_description": "",
                "learning_objectives": ["Explain how a for loop repeats a block of code"],
                "duration_minutes": 60,
                "supporting_chunk_ids": [],
            },
            duration_minutes=60,
            focus="Trace loops",
            sources=[_source("py-loops")],
            db=None,
            group_id="eval-group",
        )
        passed = (
            result["status"] == "answered"
            and len(planner.contexts) == 2
            and result["total_minutes"] == 45
            and bool(result["plan"]["citations"])
            and result["requires_approval"] is True
            and "60 minutes" in planner.contexts[1].get("validation_feedback", "")
        )
        return passed, f"status={result['status']} attempts={len(planner.contexts)} total_minutes={result.get('total_minutes')}"

    def progress_check():
        report = run_progress_analysis_workflow(
            group={"id": "eval-group", "name": "Evaluation group", "course_id": dataset.PYTHON_COURSE},
            course={"id": dataset.PYTHON_COURSE, "name": "Python Development"},
            overview=dataset.SYNTHETIC_PROGRESS_OVERVIEW,
            as_of=date(2026, 1, 10),
        )
        severities = {alert["severity"] for alert in report["alerts"]}
        passed = (
            report["status"] == "ok"
            and report["metrics"]["completed"] == 1
            and report["metrics"]["total_sessions"] == 3
            and report["metrics"]["overdue"] == 1
            and report["metrics"]["reminders"] == 1
            and {"critical", "warning"} <= severities
            and report["suggested_next_session_id"] == "practice"
            and "1 of 3" in report["summary"]
        )
        return passed, f"alerts={len(report['alerts'])} severities={sorted(severities)}"

    def approval_check():
        clear_approvals()
        request = {
            "kind": "session_description",
            "course_id": dataset.PYTHON_COURSE,
            "group_id": "eval-group",
            "session_id": "s1",
            "description": "Proposed description",
        }
        created = request_approval(request)
        before = approval_status(created["thread_id"])
        approved = resolve_approval(created["thread_id"], approved=True, note="ok")
        repeated = resolve_approval(created["thread_id"], approved=False)
        rejected_request = request_approval(request)
        rejected = resolve_approval(rejected_request["thread_id"], approved=False)
        passed = (
            created["status"] == "awaiting_approval"
            and before is not None
            and before["status"] == "awaiting_approval"
            and approved["status"] == "approved"
            and approved["decision"] is True
            and repeated["already_resolved"] is True
            and rejected["status"] == "rejected"
            and rejected["decision"] is False
        )
        return passed, f"paused={before['status'] if before else None} approved={approved['status']} rejected={rejected['status']}"

    cases = [
        _run_case("material_understanding_retries_then_answers", material_retry_check),
        _run_case("material_understanding_stops_after_two_invalid_attempts", material_invalid_check),
        _run_case("session_plan_retries_over_budget_then_answers", plan_retry_check),
        _run_case("progress_analysis_alerts_overdue_and_reminders", progress_check),
        _run_case("approval_gate_interrupt_resume_and_repeat_decision", approval_check),
    ]
    passed = sum(1 for case in cases if case["passed"])
    return {
        "generator": "scripted_stub",
        "provider_called": False,
        "note": "Scripted stub responses measure workflow control flow, validation and retries, not model quality.",
        "cases": cases,
        "summary": {
            "cases": len(cases),
            "passed": passed,
            "pass_rate": round(passed / len(cases), 4) if cases else 0.0,
            "mean_latency_ms": round(mean([case["latency_ms"] for case in cases]), 3),
        },
    }


def run_live_generation_evaluation() -> dict[str, Any]:
    from app.ai.providers import LLMService

    status = LLMService().status()
    if not status.get("configured"):
        return {
            "status": "not_run",
            "reason": "No live LLM provider is configured (LLM_PROVIDER, LLM_MODEL and API key are required).",
        }
    from app.providers import build_default_generator

    generator = build_default_generator()
    course = {"id": dataset.PYTHON_COURSE, "name": "Python Development", "learner_level": "beginner"}

    def material_case():
        started = time.perf_counter()
        result = run_material_understanding(
            generator,
            course=course,
            material={"id": "doc-loops", "filename": "loops.md", "status": "ready", "size_bytes": 240, "chunk_count": 2},
            sources=[_source("py-loops"), _source("py-while")],
            db=None,
        )
        latency = round((time.perf_counter() - started) * 1000, 1)
        passed = result["status"] == "answered" and bool(result["citations"])
        return {
            "name": "material_understanding_live",
            "passed": passed,
            "status": result["status"],
            "error": result.get("error"),
            "citations": len(result["citations"]),
            "latency_ms": latency,
        }

    def plan_case():
        started = time.perf_counter()
        result = run_session_plan_workflow(
            generator,
            course=course,
            group={"id": "eval-group", "name": "Evaluation group", "session_duration_minutes": 60},
            session={
                "id": "s1",
                "stable_id": "core-ideas",
                "title": "Core ideas",
                "description": "Trace loops and counters.",
                "topic_title": "Foundations",
                "topic_description": "",
                "learning_objectives": ["Explain how a for loop repeats a block of code"],
                "duration_minutes": 60,
                "supporting_chunk_ids": [],
            },
            duration_minutes=60,
            focus="Trace loops with the group",
            sources=[_source("py-loops"), _source("py-while")],
            db=None,
            group_id="eval-group",
        )
        latency = round((time.perf_counter() - started) * 1000, 1)
        passed = result["status"] == "answered" and bool(result["citations"])
        return {
            "name": "session_planning_live",
            "passed": passed,
            "status": result["status"],
            "error": result.get("error"),
            "total_minutes": result.get("total_minutes"),
            "citations": len(result["citations"]),
            "latency_ms": latency,
        }

    cases = []
    for check in (material_case, plan_case):
        try:
            cases.append(check())
        except Exception as exc:  # pragma: no cover - depends on external provider
            cases.append({"name": getattr(check, "__name__", "live_case"), "passed": False, "error": f"{type(exc).__name__}: {exc}"})
    passed = sum(1 for case in cases if case.get("passed"))
    return {
        "status": "completed",
        "provider": status.get("primary"),
        "cases": cases,
        "summary": {"cases": len(cases), "passed": passed, "pass_rate": round(passed / len(cases), 4) if cases else 0.0},
    }


def _measure_variant(retriever, k: int) -> dict[str, Any]:
    precisions: list[float] = []
    recalls: list[float] = []
    reciprocal_ranks: list[float] = []
    ndcgs: list[float] = []
    latencies: list[float] = []
    status_hits = 0
    status_total = 0
    isolation_violations = 0
    strategies: dict[str, int] = {}
    confidence_levels: dict[str, int] = {}
    context_in: list[int] = []
    context_out: list[int] = []
    compressed_items = 0
    deduped_total = 0
    fallback_count = 0
    document_courses = {
        str(doc["chunk_id"]): str(doc["course_id"]) for doc in dataset.RETRIEVAL_DOCUMENTS
    }
    per_query = []
    for query in dataset.RETRIEVAL_QUERIES:
        started = time.perf_counter()
        result = retriever.search(str(query["course_id"]), str(query["query"]), limit=k)
        latency_ms = round((time.perf_counter() - started) * 1000, 3)
        retrieved = [item.chunk_id for item in result.items]
        relevant = [str(item) for item in query["relevant_chunk_ids"]]
        precision = precision_at_k(retrieved, relevant, k)
        recall = recall_at_k(retrieved, relevant, k)
        rr = reciprocal_rank(retrieved, relevant)
        ndcg = ndcg_at_k(retrieved, relevant, k)
        expected_status = query.get("expected_status")
        status_ok = None
        if expected_status:
            status_total += 1
            status_ok = result.status == expected_status
            status_hits += int(status_ok)
        for item in result.items:
            doc_course = document_courses.get(item.chunk_id)
            if doc_course and doc_course != query["course_id"]:
                isolation_violations += 1
        precisions.append(precision)
        recalls.append(recall)
        reciprocal_ranks.append(rr)
        ndcgs.append(ndcg)
        latencies.append(latency_ms)
        metrics = result.metrics or {}
        strategy = metrics.get("strategy") or "fixed"
        strategies[strategy] = strategies.get(strategy, 0) + 1
        level = metrics.get("confidence_level")
        if level:
            confidence_levels[str(level)] = confidence_levels.get(str(level), 0) + 1
        compression = metrics.get("compression") or {}
        if isinstance(metrics.get("input_context_tokens"), int):
            context_in.append(int(metrics["input_context_tokens"]))
        if isinstance(metrics.get("context_tokens"), int):
            context_out.append(int(metrics["context_tokens"]))
        if isinstance(compression, dict):
            compressed_items += int(compression.get("compressed_items") or 0)
            deduped_total += int(compression.get("deduped") or 0)
            fallback_count += int(bool(compression.get("fallback_used")))
        per_query.append(
            {
                "id": query["id"],
                "status": result.status,
                "expected_status": expected_status,
                "status_ok": status_ok,
                "retrieved": retrieved,
                "relevant": relevant,
                "strategy": strategy,
                "confidence_level": level,
                "best_score": round(result.best_score, 4),
                "latency_ms": latency_ms,
                "selected": len(result.items),
            }
        )
    total_in = sum(context_in)
    total_out = sum(context_out)
    return {
        "metrics": {
            "precision_at_k": mean(precisions),
            "recall_at_k": mean(recalls),
            "mrr": mean(reciprocal_ranks),
            "ndcg_at_k": mean(ndcgs),
            "status_accuracy": round(status_hits / status_total, 4) if status_total else None,
            "isolation_violations": isolation_violations,
        },
        "latency_ms": summarize_latencies(latencies),
        "routing": {"strategies": strategies, "confidence_levels": confidence_levels},
        "context": {
            "avg_input_tokens": round(total_in / len(context_in), 2) if context_in else None,
            "avg_output_tokens": round(total_out / len(context_out), 2) if context_out else None,
            "token_ratio": round(total_out / total_in, 4) if total_in else None,
            "compressed_items": compressed_items,
            "deduped_items": deduped_total,
            "fallback_count": fallback_count,
        },
        "per_query": per_query,
    }


def _query_optimization_cases(settings: AISettings) -> dict[str, Any]:
    from app.ai.retrieval.query_rewrite import optimize_query

    sample_cases = [
        {
            "name": "follow_up_reference",
            "question": "How do I iterate over it?",
            "history": ["How do Python lists store items?"],
            "check": lambda rewrite: rewrite.rewritten != rewrite.original
            and "resolved_reference_from_history" in rewrite.reasons,
        },
        {
            "name": "last_time_intent",
            "question": "What did we cover last time?",
            "history": [],
            "check": lambda rewrite: len(rewrite.search_queries()) >= 3
            and "last_session_expansion" in rewrite.reasons,
        },
        {
            "name": "short_query_expansion",
            "question": "oop",
            "history": [],
            "check": lambda rewrite: any("object oriented programming" in item.lower() for item in rewrite.expansions),
        },
        {
            "name": "exact_keyword_preserved",
            "question": "def calculate_total(items):",
            "history": [],
            "check": lambda rewrite: rewrite.skipped
            and rewrite.search_queries() == [rewrite.original]
            and "exact_keyword_or_identifier_preserved" in rewrite.reasons,
        },
        {
            "name": "multi_clause_expansion",
            "question": "Explain Python loops and Python functions",
            "history": [],
            "check": lambda rewrite: len(rewrite.expansions) >= 2,
        },
        {
            "name": "arabic_polite_prefix",
            "question": "من فضلك اشرح الحلقات التكرارية في بايثون",
            "history": [],
            "check": lambda rewrite: rewrite.original.startswith("من فضلك")
            and rewrite.rewritten != rewrite.original
            and rewrite.search_queries()[0] == rewrite.original,
        },
    ]
    cases = []
    for item in sample_cases:
        rewrite = optimize_query(item["question"], history=item["history"], settings=settings)
        cases.append(
            {
                "name": item["name"],
                "language": rewrite.language,
                "skipped": rewrite.skipped,
                "rewritten_changed": rewrite.rewritten != rewrite.original,
                "variants": len(rewrite.search_queries()),
                "expansions": len(rewrite.expansions),
                "reasons": list(rewrite.reasons),
                "original_preserved": rewrite.search_queries()[0] == rewrite.original,
                "filters_separate": bool(rewrite.as_dict().get("filters_separate")),
                "passed": bool(item["check"](rewrite)),
            }
        )
    passed = sum(1 for case in cases if case["passed"])
    return {
        "cases": cases,
        "summary": {"cases": len(cases), "passed": passed, "pass_rate": round(passed / len(cases), 4) if cases else 0.0},
    }


def _confidence_cases(settings: AISettings) -> dict[str, Any]:
    from app.ai.retrieval.confidence import assess_confidence

    strong_items = [
        {"chunk_id": f"c{i}", "document_id": f"doc{i}", "text": "Loops repeat code while a condition holds and break exits early.", "score": 0.92, "rerank_score": 0.9}
        for i in range(3)
    ]
    weak_items = [
        {"chunk_id": "w1", "document_id": "doc-w", "text": "This paragraph briefly mentions loops.", "score": 0.31, "rerank_score": 0.22}
    ]
    question = "How do loops repeat code while a condition holds?"
    cases = []

    def evaluate(name: str, items: list[dict[str, Any]], *, query: str = question, best_score: float | None = None, status: str | None = None, validation: dict[str, Any] | None = None, expected: set[str]) -> None:
        assessment = assess_confidence(
            query,
            items,
            best_score=best_score,
            status=status,
            total_documents=3,
            retrieval_settings=settings,
            validation=validation,
        )
        cases.append(
            {
                "name": name,
                "expected_levels": sorted(expected),
                "actual_level": assessment.level,
                "score": assessment.score,
                "recommended_action": assessment.recommended_action,
                "reasons": list(assessment.reasons),
                "calibrated": assessment.calibrated,
                "passed": assessment.level in expected,
            }
        )

    evaluate("strong_multi_source_evidence", strong_items, best_score=0.92, status="sufficient", expected={"high"})
    evaluate("weak_single_source_evidence", weak_items, best_score=0.31, status="low_confidence", expected={"low", "insufficient"})
    evaluate("no_evidence", [], best_score=0.0, status="insufficient_evidence", expected={"insufficient"})
    evaluate("invalid_citations_cap", strong_items, best_score=0.92, status="sufficient", validation={"citations_valid": False}, expected={"low"})
    evaluate("schema_invalid", strong_items, best_score=0.92, status="sufficient", validation={"schema_valid": False}, expected={"insufficient"})
    passed = sum(1 for case in cases if case["passed"])
    return {
        "cases": cases,
        "summary": {"cases": len(cases), "passed": passed, "pass_rate": round(passed / len(cases), 4) if cases else 0.0},
        "calibrated": False,
        "note": "Confidence levels are deterministic heuristic bands, not calibrated probabilities.",
    }


def _compression_cases(settings: AISettings) -> dict[str, Any]:
    from app.ai.retrieval.context_compression import compress_context

    filler = " ".join(["Background context about classroom scheduling and grading rubrics."] * 12)
    relevant = (
        "A while loop repeats a block of code while its condition is true. "
        "The break statement exits the loop immediately when a stop condition is reached."
    )
    candidates = [
        {
            "chunk_id": "compress-1",
            "document_id": "doc-1",
            "source_type": "material",
            "text": f"{filler} {relevant} {filler}",
            "locator": "page 4",
            "page_number": 4,
            "score": 0.92,
            "rerank_score": 0.9,
        },
        {
            "chunk_id": "compress-2",
            "document_id": "doc-2",
            "source_type": "material",
            "text": f"{filler} {relevant} {filler}",
            "locator": "page 9",
            "page_number": 9,
            "score": 0.88,
            "rerank_score": 0.84,
        },
        {
            "chunk_id": "compress-3",
            "document_id": "doc-3",
            "source_type": "material",
            "text": "A dictionary stores key value pairs and supports fast lookup by key.",
            "locator": "page 2",
            "page_number": 2,
            "score": 0.5,
            "rerank_score": 0.42,
        },
    ]
    kept, stats = compress_context(
        candidates,
        "How does a while loop stop using break?",
        max_tokens=90,
        max_chars=700,
        top_k=3,
        enabled=True,
        dedupe_threshold=0.8,
        min_chars=40,
    )
    metadata_keys = ("chunk_id", "document_id", "source_type", "locator", "page_number", "score")
    checks = {
        "reduced_tokens": bool(stats["output_tokens"] < stats["input_tokens"]),
        "deduped_overlap": int(stats["deduped"]) >= 1,
        "metadata_preserved": bool(kept) and all(key in kept[0] for key in metadata_keys),
        "token_budget_respected": bool(stats["output_tokens"] <= stats["token_budget"]),
        "fallback_not_needed": not bool(stats["fallback_used"]),
        "relevant_evidence_retained": any("break" in (item.get("text") or "").lower() for item in kept),
    }
    disabled_kept, disabled_stats = compress_context(
        candidates,
        "How does a while loop stop using break?",
        max_tokens=90,
        max_chars=700,
        top_k=3,
        enabled=False,
    )
    return {
        "input_tokens": stats["input_tokens"],
        "output_tokens": stats["output_tokens"],
        "token_ratio": round(stats["output_tokens"] / stats["input_tokens"], 4) if stats["input_tokens"] else None,
        "deduped": stats["deduped"],
        "compressed_items": stats["compressed_items"],
        "kept_items": len(kept),
        "disabled_kept_items": len(disabled_kept),
        "disabled_output_tokens": disabled_stats["output_tokens"],
        "checks": checks,
        "passed": all(checks.values()),
    }


def run_enhancement_evaluation(settings: AISettings | None = None, k: int = 4) -> dict[str, Any]:
    base = settings or get_ai_settings()
    variants = {
        "fixed_baseline": {
            "adaptive_enabled": False,
            "compression_enabled": False,
            "query_rewrite_enabled": False,
            "query_expansion_enabled": False,
            "query_cache_enabled": False,
            "dense_enabled": True,
            "sparse_enabled": True,
            "reranker_enabled": True,
        },
        "adaptive": {
            "adaptive_enabled": True,
            "compression_enabled": False,
            "query_rewrite_enabled": False,
            "query_expansion_enabled": False,
            "query_cache_enabled": False,
            "dense_enabled": True,
            "sparse_enabled": True,
            "reranker_enabled": True,
        },
        "adaptive_compressed": {
            "adaptive_enabled": True,
            "compression_enabled": True,
            "query_rewrite_enabled": False,
            "query_expansion_enabled": False,
            "query_cache_enabled": False,
            "dense_enabled": True,
            "sparse_enabled": True,
            "reranker_enabled": True,
        },
    }
    report: dict[str, Any] = {
        "k": k,
        "embedding": None,
        "variants": {},
        "query_optimization": _query_optimization_cases(base),
        "confidence": _confidence_cases(base),
        "compression": _compression_cases(base),
        "cache": None,
    }
    for name, flags in variants.items():
        variant_settings = replace(base, retrieval=replace(base.retrieval, **flags))
        retriever = _in_memory_retriever(variant_settings)
        if report["embedding"] is None:
            report["embedding"] = retriever.embeddings.identity_info()
        for course_id in (dataset.PYTHON_COURSE, dataset.WEB_COURSE):
            records = [
                dict(doc)
                for doc in dataset.RETRIEVAL_DOCUMENTS
                if doc["course_id"] == course_id
            ]
            retriever.index_records(course_id, records)
        measured = _measure_variant(retriever, k)
        report["variants"][name] = {"config": flags, **measured}
        retriever.store.close()
    cache_settings = replace(
        base,
        retrieval=replace(
            base.retrieval,
            adaptive_enabled=True,
            compression_enabled=False,
            query_rewrite_enabled=False,
            query_expansion_enabled=False,
            query_cache_enabled=True,
        ),
    )
    cache_retriever = _in_memory_retriever(cache_settings)
    for course_id in (dataset.PYTHON_COURSE, dataset.WEB_COURSE):
        records = [
            dict(doc) for doc in dataset.RETRIEVAL_DOCUMENTS if doc["course_id"] == course_id
        ]
        cache_retriever.index_records(course_id, records)
    first_latencies: list[float] = []
    second_latencies: list[float] = []
    hits = 0
    consistent = 0
    for query in dataset.RETRIEVAL_QUERIES:
        started = time.perf_counter()
        first = cache_retriever.search(str(query["course_id"]), str(query["query"]), limit=k)
        first_latencies.append(round((time.perf_counter() - started) * 1000, 3))
        started = time.perf_counter()
        second = cache_retriever.search(str(query["course_id"]), str(query["query"]), limit=k)
        second_latencies.append(round((time.perf_counter() - started) * 1000, 3))
        hits += int(bool((second.metrics or {}).get("cache_hit")))
        if [item.chunk_id for item in first.items] == [item.chunk_id for item in second.items]:
            consistent += 1
    stats = cache_retriever.cache_stats()
    cache_retriever.store.close()
    report["cache"] = {
        "queries": len(dataset.RETRIEVAL_QUERIES),
        "hits": hits,
        "hit_rate": round(hits / len(dataset.RETRIEVAL_QUERIES), 4),
        "consistent_results": consistent,
        "first_pass_latency_ms": summarize_latencies(first_latencies),
        "second_pass_latency_ms": summarize_latencies(second_latencies),
        "stats": stats,
    }
    return report


def run_evaluation(live: bool = False) -> dict[str, Any]:
    from app.ai.providers import LLMService

    current = get_ai_settings()
    environment = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "embedding_backend_setting": current.embedding.backend,
        "embedding_model_setting": current.embedding.model,
        "chunking_strategy": current.chunking.strategy,
        "llm_configured": bool(LLMService().status().get("configured")),
    }
    return {
        "environment": environment,
        "retrieval": run_retrieval_evaluation(current),
        "enhancements": run_enhancement_evaluation(current),
        "guardrails": run_guardrail_evaluation(),
        "workflows": run_workflow_evaluation(),
        "generation": (
            run_live_generation_evaluation()
            if live
            else {
                "status": "not_run",
                "reason": "Live generation evaluation requires --live and a configured LLM provider.",
            }
        ),
    }


def render_markdown(report: dict[str, Any]) -> str:
    env = report["environment"]
    retrieval = report["retrieval"]
    embedding = retrieval.get("embedding") or {}
    lines = [
        "# TeachFlow AI Evaluation Results",
        "",
        f"Generated by `scripts/evaluate_ai.py` on {env['generated_at']} "
        f"(Python {env['python']}, {env['platform']}). Every number below is produced by that run; "
        "no results are hand-written or estimated.",
        "",
        "## Environment",
        "",
        "| Setting | Value |",
        "| --- | --- |",
        f"| Embedding setting | `{env['embedding_backend_setting']}` / `{env['embedding_model_setting']}` |",
        f"| Embedding backend used | `{embedding.get('backend')}` — `{embedding.get('identity')}` |",
        f"| Chunking strategy | `{env['chunking_strategy']}` |",
        f"| Live LLM configured | `{env['llm_configured']}` |",
        "",
    ]
    if embedding.get("backend") != "sentence_transformers":
        lines += [
            "> The configured local sentence-transformers model was not available on this machine, so "
            "the deterministic hash embedding fallback was used. Dense-only scores therefore reflect the "
            "fallback vectors, not `BAAI/bge-m3`. Re-run this script on a host with the local model cached "
            "to measure the real embedding model.",
            "",
        ]
    lines += [
        "## Retrieval (in-memory Qdrant, synthetic dataset)",
        "",
        f"Dataset: {retrieval['dataset']['documents']} chunks across {len(retrieval['dataset']['courses'])} courses, "
        f"{retrieval['dataset']['queries']} labelled queries, cut-off k={retrieval['k']}.",
        "",
        "| Variant | Precision@k | Recall@k | MRR | nDCG@k | Status accuracy | Isolation violations | Mean latency (ms) | p95 latency (ms) | Reranker |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, variant in retrieval["variants"].items():
        metrics = variant["metrics"]
        latency = variant["latency_ms"]
        status_accuracy = metrics["status_accuracy"]
        lines.append(
            "| {name} | {p} | {r} | {mrr} | {ndcg} | {status} | {iso} | {mean} | {p95} | {reranker} |".format(
                name=name,
                p=metrics["precision_at_k"],
                r=metrics["recall_at_k"],
                mrr=metrics["mrr"],
                ndcg=metrics["ndcg_at_k"],
                status="n/a" if status_accuracy is None else status_accuracy,
                iso=metrics["isolation_violations"],
                mean=latency["mean_ms"],
                p95=latency["p95_ms"],
                reranker=variant.get("reranker") or "none",
            )
        )
    lines += ["", "### Per-query results (hybrid with configured reranker)", ""]
    detail = retrieval["variants"].get("hybrid_rerank") or next(iter(retrieval["variants"].values()))
    lines += [
        "| Query | Status | Expected | Retrieved | Relevant | MRR | nDCG@k | Latency (ms) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in detail["per_query"]:
        lines.append(
            f"| `{row['id']}` {row['query']} | {row['status']} | {row['expected_status'] or '—'} | "
            f"{', '.join(row['retrieved']) or '—'} | {', '.join(row['relevant']) or '—'} | "
            f"{row['reciprocal_rank']} | {row['ndcg_at_k']} | {row['latency_ms']} |"
        )
    enhancements = report.get("enhancements")
    if enhancements:
        lines += [
            "",
            "## Retrieval enhancements (adaptive routing, compression, query optimization, confidence)",
            "",
            "### Fixed vs adaptive vs adaptive+compressed",
            "",
            "| Variant | Precision@k | Recall@k | MRR | nDCG@k | Status accuracy | Mean latency (ms) | Avg context tokens before | Avg context tokens after | Token ratio |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for name, variant in enhancements["variants"].items():
            m = variant["metrics"]
            ctx = variant["context"]
            lines.append(
                f"| {name} | {m['precision_at_k']} | {m['recall_at_k']} | {m['mrr']} | {m['ndcg_at_k']} | "
                f"{'n/a' if m['status_accuracy'] is None else m['status_accuracy']} | {variant['latency_ms']['mean_ms']} | "
                f"{ctx['avg_input_tokens']} | {ctx['avg_output_tokens']} | {ctx['token_ratio']} |"
            )
        routing = enhancements["variants"].get("adaptive", {}).get("routing", {})
        lines += [
            "",
            f"Adaptive strategy routing: `{routing.get('strategies')}` — confidence levels: `{routing.get('confidence_levels')}`.",
            "",
            "### Query optimization checks (deterministic, EN + AR)",
            "",
            "| Case | Language | Variants | Expansions | Skipped | Original preserved | Passed |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for case in enhancements["query_optimization"]["cases"]:
            lines.append(
                f"| {case['name']} | {case['language']} | {case['variants']} | {case['expansions']} | "
                f"{case['skipped']} | {case['original_preserved']} | {case['passed']} |"
            )
        confidence = enhancements["confidence"]
        lines += [
            "",
            f"Confidence classification checks: passed {confidence['summary']['passed']} of {confidence['summary']['cases']} "
            f"(calibrated: `{confidence['calibrated']}`; {confidence['note']}).",
            "",
            "| Case | Expected | Actual | Score | Action | Passed |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for case in confidence["cases"]:
            lines.append(
                f"| {case['name']} | {', '.join(case['expected_levels'])} | {case['actual_level']} | "
                f"{case['score']} | {case['recommended_action']} | {case['passed']} |"
            )
        compression_cases = enhancements.get("compression")
        if compression_cases:
            lines += [
                "",
                "### Context compression check (long synthetic passages)",
                "",
                f"Input tokens {compression_cases['input_tokens']} → output tokens {compression_cases['output_tokens']} "
                f"(ratio {compression_cases['token_ratio']}), deduped {compression_cases['deduped']} overlapping item(s), "
                f"kept {compression_cases['kept_items']} item(s); checks `{compression_cases['checks']}`; "
                f"passed `{compression_cases['passed']}`. The short fixture dataset chunks already fit the token budget, "
                "so dataset-wide token ratios may stay at 1.0.",
            ]
        cache = enhancements.get("cache") or {}
        if cache:
            lines += [
                "",
                f"Query cache: {cache['hits']} of {cache['queries']} repeat queries hit cache "
                f"(consistent results {cache['consistent_results']}/{cache['queries']}); first pass mean "
                f"{cache['first_pass_latency_ms']['mean_ms']} ms vs second pass {cache['second_pass_latency_ms']['mean_ms']} ms.",
            ]
    guardrails = report["guardrails"]["summary"]
    lines += [
        "",
        "## Guardrail checks",
        "",
        f"Passed {guardrails['passed']} of {guardrails['cases']} deterministic checks (pass rate {guardrails['pass_rate']}).",
        "",
        "| Check | Passed | Detail |",
        "| --- | --- | --- |",
    ]
    for case in report["guardrails"]["cases"]:
        lines.append(f"| {case['name']} | {case['passed']} | {case['detail']} |")
    workflows = report["workflows"]
    lines += [
        "",
        "## Workflow orchestration checks (scripted stub generator)",
        "",
        f"{workflows['note']} Passed {workflows['summary']['passed']} of {workflows['summary']['cases']} cases "
        f"(pass rate {workflows['summary']['pass_rate']}, mean latency {workflows['summary']['mean_latency_ms']} ms).",
        "",
        "| Case | Passed | Latency (ms) | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for case in workflows["cases"]:
        lines.append(f"| {case['name']} | {case['passed']} | {case['latency_ms']} | {case['details']} |")
    generation = report["generation"]
    lines += ["", "## Live generation evaluation", ""]
    if generation.get("status") == "not_run":
        lines.append(f"Status: **not run** — {generation.get('reason')}")
    else:
        summary = generation.get("summary", {})
        lines.append(
            f"Status: **{generation.get('status')}** — passed {summary.get('passed')} of {summary.get('cases')} "
            f"live cases (pass rate {summary.get('pass_rate')})."
        )
        lines += ["", "| Case | Passed | Status | Citations | Latency (ms) | Error |", "| --- | --- | --- | --- | --- | --- |"]
        for case in generation.get("cases", []):
            lines.append(
                f"| {case.get('name')} | {case.get('passed')} | {case.get('status', '—')} | "
                f"{case.get('citations', '—')} | {case.get('latency_ms', '—')} | {case.get('error') or '—'} |"
            )
    lines += [
        "",
        "## Reproduce",
        "",
        "```sh",
        "python scripts/evaluate_ai.py                 # offline retrieval, guardrail and workflow checks",
        "python scripts/evaluate_ai.py --live          # additionally call the configured LLM provider",
        "```",
        "",
    ]
    return "\n".join(lines)


__all__ = [
    "VARIANTS",
    "render_markdown",
    "run_enhancement_evaluation",
    "run_evaluation",
    "run_guardrail_evaluation",
    "run_live_generation_evaluation",
    "run_retrieval_evaluation",
    "run_workflow_evaluation",
]

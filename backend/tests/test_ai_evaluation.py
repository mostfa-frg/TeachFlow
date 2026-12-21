from types import SimpleNamespace

from app.ai.evaluation import metrics, render_markdown, run_evaluation, run_live_generation_evaluation
from app.ai.evaluation import dataset
from app.ai.evaluation.runner import VARIANTS


def test_ranking_and_latency_metrics_bounds():
    retrieved = ["a", "b", "c", "d"]
    relevant = ["b", "c"]
    assert metrics.precision_at_k(retrieved, relevant, 4) == 0.5
    assert metrics.precision_at_k(retrieved, relevant, 0) == 0.0
    assert metrics.recall_at_k(retrieved, relevant, 4) == 1.0
    assert metrics.recall_at_k(retrieved, [], 4) == 0.0
    assert metrics.reciprocal_rank(retrieved, relevant) == 0.5
    assert metrics.reciprocal_rank(retrieved, ["z"]) == 0.0
    assert 0.0 < metrics.ndcg_at_k(retrieved, relevant, 4) < 1.0
    assert metrics.ndcg_at_k(["b", "c", "a", "d"], relevant, 4) == 1.0
    summary = metrics.summarize_latencies([5.0, 1.0, 3.0, 2.0, 4.0])
    assert summary["count"] == 5
    assert summary["mean_ms"] == 3.0
    assert summary["p50_ms"] == 3.0
    assert summary["p95_ms"] == 5.0
    assert summary["max_ms"] == 5.0
    assert metrics.summarize_latencies([])["count"] == 0


def test_dataset_queries_reference_known_documents():
    known = {str(doc["chunk_id"]) for doc in dataset.RETRIEVAL_DOCUMENTS}
    courses = {str(doc["course_id"]) for doc in dataset.RETRIEVAL_DOCUMENTS}
    assert len(dataset.RETRIEVAL_QUERIES) == 12
    for query in dataset.RETRIEVAL_QUERIES:
        assert set(map(str, query["relevant_chunk_ids"])) <= known
        assert query["course_id"] in courses
    assert any(not query["relevant_chunk_ids"] for query in dataset.RETRIEVAL_QUERIES)


def test_offline_evaluation_report_structure_and_results():
    report = run_evaluation(live=False)
    assert report["environment"]["python"]
    assert report["environment"]["chunking_strategy"]
    retrieval = report["retrieval"]
    assert retrieval["embedding"]["backend"] in {"sentence_transformers", "hash"}
    assert set(retrieval["variants"]) == set(VARIANTS)
    for variant in retrieval["variants"].values():
        result = variant["metrics"]
        assert 0.0 <= result["precision_at_k"] <= 1.0
        assert 0.0 <= result["recall_at_k"] <= 1.0
        assert 0.0 <= result["mrr"] <= 1.0
        assert 0.0 <= result["ndcg_at_k"] <= 1.0
        assert result["isolation_violations"] == 0
        assert variant["latency_ms"]["count"] == len(dataset.RETRIEVAL_QUERIES)
        assert len(variant["per_query"]) == len(dataset.RETRIEVAL_QUERIES)
    missing = next(
        row for row in retrieval["variants"]["sparse_only"]["per_query"] if row["id"] == "q12"
    )
    assert missing["expected_status"] == "insufficient_evidence"
    assert missing["relevant"] == []
    assert report["guardrails"]["summary"]["cases"] >= 15
    assert report["guardrails"]["summary"]["pass_rate"] == 1.0
    workflows = report["workflows"]
    assert workflows["provider_called"] is False
    assert workflows["generator"] == "scripted_stub"
    assert workflows["summary"]["cases"] == 5
    assert workflows["summary"]["pass_rate"] == 1.0
    assert report["generation"]["status"] == "not_run"


def test_markdown_report_renders_every_section():
    report = run_evaluation(live=False)
    markdown = render_markdown(report)
    for heading in (
        "# TeachFlow AI Evaluation Results",
        "## Environment",
        "## Retrieval (in-memory Qdrant, synthetic dataset)",
        "## Guardrail checks",
        "## Workflow orchestration checks (scripted stub generator)",
        "## Live generation evaluation",
        "## Reproduce",
    ):
        assert heading in markdown
    for name in VARIANTS:
        assert f"| {name} |" in markdown
    assert "not run" in markdown
    if report["retrieval"]["embedding"]["backend"] != "sentence_transformers":
        assert "hash embedding fallback" in markdown


def test_live_generation_is_not_run_without_provider(monkeypatch):
    from app.ai.providers import registry

    for name in (
        "LLM_PROVIDER",
        "FALLBACK_LLM_PROVIDER",
        "LLM_API_KEY",
        "LLM_PROVIDER_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENAI_API_KEY",
        "GROQ_API_KEY",
        "GEMINI_API_KEY",
        "COMPAT_API_KEY",
        "CUSTOM_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(registry, "app_settings", SimpleNamespace(llm_api_key=None, llm_model=None))
    result = run_live_generation_evaluation()
    assert result["status"] == "not_run"
    assert "--live" not in result["reason"] or "LLM_PROVIDER" in result["reason"]

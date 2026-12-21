"""Mocked tests for embeddings, chunking, Qdrant store, hybrid retrieval and reranking."""
import pytest
from qdrant_client import QdrantClient

from app.ai import chunking
from app.ai.config import (
    AISettings,
    ChunkingSettings,
    EmbeddingSettings,
    QdrantSettings,
    RetrievalSettings,
)
from app.ai.embeddings import (
    EmbeddingDimensionError,
    EmbeddingService,
    EmbeddingUnavailableError,
    normalize_text,
)
from app.ai.retrieval.hybrid import (
    STATUS_INSUFFICIENT,
    STATUS_LOW_CONFIDENCE,
    STATUS_NO_DOCUMENTS,
    STATUS_SUFFICIENT,
    HybridRetriever,
)
from app.ai.retrieval.qdrant_store import (
    QdrantVectorStore,
    VectorStoreSchemaError,
)
from app.ai.retrieval.reranker import HeuristicReranker
from app.ai.retrieval.sparse import BM25SparseEncoder, tokenize


def hash_settings(**overrides):
    embedding = {"backend": "hash", "hash_dimension": 64, "cache_size": 16, "max_chars": 400}
    qdrant = {"url": "http://unused", "collection": "test_chunks", "instructor_id": "inst-a"}
    retrieval = {
        "top_k": 5, "candidate_k": 20, "min_score": 0.25, "low_confidence_score": 0.5,
        "max_context_chars": 2000, "max_per_document":2, "reranker_enabled": False,
    }
    embedding |= overrides.pop("embedding", {})
    qdrant |= overrides.pop("qdrant", {})
    retrieval |= overrides.pop("retrieval", {})
    return AISettings(
        embedding=EmbeddingSettings(**embedding),
        qdrant=QdrantSettings(**qdrant),
        retrieval=RetrievalSettings(**retrieval),
        chunking=ChunkingSettings(**overrides.pop("chunking", {})),
    )


def memory_retriever(settings=None, *, instructor_id="inst-a", reranker=None):
    settings = settings or hash_settings()
    store = QdrantVectorStore(settings.qdrant, client=QdrantClient(":memory:"), instructor_id=instructor_id)
    return HybridRetriever(
        store=store,
        embeddings=EmbeddingService(settings.embedding),
        sparse=BM25SparseEncoder(),
        reranker=reranker,
        settings=settings,
    )


def record(chunk_id, text, *, document_id="m1", source_file="loops.pdf", locator="Page 1, chars 0-20", **extra):
    data = dict(chunk_id=chunk_id, text=text, document_id=document_id, source_file=source_file,
                locator=locator, source_type="material")
    data.update(extra)
    return data


# -- embeddings -------------------------------------------------------------

def test_hash_embeddings_are_deterministic_normalized_and_cached():
    service = EmbeddingService(EmbeddingSettings(backend="hash", hash_dimension=32, cache_size=4))
    first = service.embed_one("Loops repeat steps until a condition is false")
    second = service.embed_one("Loops repeat steps until a condition is false")
    assert first == second
    assert len(first) == 32
    assert abs(sum(v * v for v in first) ** 0.5 - 1.0) < 1e-6
    info = service.identity_info()
    assert info["available"] is True
    assert info["model_key"] == "hash_32"
    assert info["identity"] == "hash@1:32"


def test_embedding_dimension_mismatch_and_disabled_backend():
    with pytest.raises(EmbeddingDimensionError):
        EmbeddingService(EmbeddingSettings(backend="hash", hash_dimension=32, dimension=64)).embed_one("hello")
    disabled = EmbeddingService(EmbeddingSettings(backend="none"))
    with pytest.raises(EmbeddingUnavailableError):
        disabled.embed_one("hello")
    assert disabled.identity_info()["available"] is False


def test_embeddings_batch_and_long_input_truncation_and_arabic_normalization():
    service = EmbeddingService(EmbeddingSettings(backend="hash", hash_dimension=16, batch_size=2, max_chars=40))
    vectors = service.embed(["short", "x" * 500, "ثالث"])
    assert len(vectors) == 3 and all(len(v) == 16 for v in vectors)
    long_a = service.embed_one("a" * 500)
    long_b = service.embed_one("a" * 4000)
    assert long_a == long_b
    assert normalize_text("أحمد") == normalize_text("احمد")
    assert tokenize("Loops, and WHILE-loops!") == ["loops", "and", "while", "loops"] or "loops" in tokenize("Loops and WHILE-loops")


# -- chunking ---------------------------------------------------------------

def test_legacy_chunking_matches_existing_locators():
    markdown = "# Intro\n" + ("word " * 500)
    chunks = list(chunking.legacy_document_chunks(markdown, ".md", 1600))
    assert chunks[0][0].startswith("Intro, lines 1–")
    assert chunks[0][1].startswith("# Intro")
    plain = list(chunking.legacy_document_chunks("abcdef", ".txt", 3))
    assert plain == [("Chars 0–3", "abc"), ("Chars 3–6", "def")]


def test_structure_chunking_keeps_headings_pages_and_parents():
    markdown = "# Variables\nA variable stores a value.\n\n# Loops\nLoops repeat work.\n"
    drafts = chunking.chunk_document(markdown, ".md", ChunkingSettings(
        strategy="structure", chunk_size=120, min_chunk_size=5, parent_child_retrieval=True))
    sections = [d for d in drafts if d.section_title]
    assert any(d.section_title == "Variables" for d in sections)
    loops = next(d for d in sections if d.section_title == "Loops")
    assert "Loops repeat work." in loops.text
    assert loops.parent_text and "Loops" in loops.parent_text
    assert loops.parent_key.startswith("sec")
    assert loops.content_type == "prose"

    page_text = "Page one content.\fPage two content."
    drafts = chunking.chunk_document(page_text, ".pdf", ChunkingSettings(
        strategy="structure", chunk_size=40, min_chunk_size=1, parent_child_retrieval=True))
    assert all(d.page_number in (1, 2) for d in drafts)
    assert drafts[0].locator.startswith("Page 1, chars")
    assert drafts[0].parent_key == "page1"


def test_transcript_chunking_keeps_speakers_and_timestamps():
    srt = (
        "1\n00:00:01,000 --> 00:00:05,000\nInstructor: Today we cover loops.\n\n"
        "2\n00:00:06,000 --> 00:00:12,000\nStudent: What is a while loop?\n\n"
        "3\n00:00:13,000 --> 00:00:20,000\nInstructor: It repeats while the condition holds.\n"
    )
    cues = chunking.parse_transcript(srt)
    assert len(cues) == 3
    assert cues[0].speaker == "Instructor" and cues[0].start_ms == 1000 and cues[0].end_ms == 5000
    drafts = chunking.chunk_document(srt, ".srt", ChunkingSettings(strategy="auto", chunk_size=45, min_chunk_size=5))
    assert drafts and all(d.content_type == "transcript" for d in drafts)
    assert drafts[0].locator.startswith("Time ")
    assert any(d.speaker == "Student" for d in drafts)
    assert all(d.start_ms is not None and d.end_ms is not None for d in drafts)


def test_semantic_chunking_falls_back_to_structure(monkeypatch):
    calls = []

    def fake_embed(texts):
        calls.extend(texts)
        return [[1.0, 0.0] for _ in texts]

    import app.ai.embeddings as embeddings_module

    monkeypatch.setattr(embeddings_module, "get_embedding_service",
                        lambda *a, **k: type("S", (), {"embed": staticmethod(fake_embed)})())
    text = "First sentence here. Second sentence follows. Third sentence ends it."
    drafts = chunking.chunk_document(text, ".txt", ChunkingSettings(strategy="semantic", chunk_size=60, min_chunk_size=5))
    assert drafts and "".join(d.text for d in drafts).replace(" ", "").startswith("Firstsentence")
    assert calls


def test_benchmark_fixed_strategy_respects_limits_and_overlap():
    text = " ".join(f"sent{i}." for i in range(80))
    drafts = chunking.chunk_document(text, ".txt", ChunkingSettings(
        strategy="fixed", chunk_size=120, chunk_overlap=20, max_chunk_size=200, min_chunk_size=5))
    assert len(drafts) > 1
    assert all(len(d.text) <= 120 for d in drafts)
    joined = "".join(d.text for d in drafts)
    assert "sent0." in joined and "sent79." in joined


# -- Qdrant + hybrid ---------------------------------------------------------

def test_index_search_dedup_rrf_and_parent_context():
    retriever = memory_retriever()
    parent = "Full section: Loops repeat instructions while a condition is true and stop at false."
    retriever.index_records("course-1", [
        record("c1", "Loops repeat instructions while a condition is true",
               section_title="Loops", parent_text=parent, parent_chunk_id="m1:sec0"),
        record("c2", "A function groups reusable statements", document_id="m2", source_file="funcs.pdf"),
        record("c3", "Conditions choose which branch runs", document_id="m1"),
    ])
    result = retriever.search("course-1", "loops repeat while condition true")
    assert result.status in {STATUS_SUFFICIENT, STATUS_LOW_CONFIDENCE}
    assert result.items
    top = result.items[0]
    assert top.chunk_id == "c1"
    assert "dense" in top.ranks or "sparse" in top.ranks
    assert top.context == parent
    assert top.section_title == "Loops"
    assert result.metrics["dense_hits"] >= 1 and result.metrics["sparse_hits"] >= 1
    ids = [item.chunk_id for item in result.items]
    assert len(ids) == len(set(ids))


def test_hybrid_filters_and_isolation_by_course_and_instructor():
    retriever = memory_retriever()
    retriever.index_records("course-1", [
        record("c1", "variables store values", document_id="m1"),
        record("c2", "variables in another file", document_id="m2", source_file="other.pdf"),
        record("c3", "variables in transcript", document_id="m3", source_type="transcript", speaker="Tutor",
               start_ms=1000, end_ms=2000),
    ])
    retriever.index_records("course-2", [record("x1", "variables private to another course")])
    filtered = retriever.search("course-1", "variables", filters={"document_ids": ["m2"]})
    assert {item.chunk_id for item in filtered.items} == {"c2"}
    transcripts = retriever.search("course-1", "variables", filters={"source_type": "transcript"})
    assert {item.chunk_id for item in transcripts.items} == {"c3"}
    assert transcripts.items[0].speaker == "Tutor" and transcripts.items[0].start_ms == 1000
    other_course = retriever.search("course-2", "variables")
    assert {item.chunk_id for item in other_course.items} == {"x1"}
    assert "x1" not in {item.chunk_id for item in retriever.search("course-1", "variables").items}

    intruder = memory_retriever(instructor_id="inst-b")
    assert intruder.search("course-1", "variables").status == STATUS_NO_DOCUMENTS
    assert intruder.store.count("course-1") == 0


def test_hybrid_statuses_no_documents_insufficient_and_low_confidence():
    retriever = memory_retriever()
    empty = retriever.search("course-empty", "anything")
    assert empty.status == STATUS_NO_DOCUMENTS and empty.items == []
    assert empty.has_documents is False

    strict = memory_retriever(hash_settings(retrieval={"min_score": 0.99, "low_confidence_score": 0.5}))
    strict.index_records("course-1", [record("c1", "loops repeat instructions")])
    assert strict.search("course-1", "quantum chromodynamics").status == STATUS_INSUFFICIENT
    assert strict.search("course-1", "loops repeat instructions").status == STATUS_SUFFICIENT

    soft = memory_retriever(hash_settings(retrieval={"min_score": 0.0, "low_confidence_score": 0.999}))
    soft.index_records("course-1", [record("c1", "loops repeat instructions")])
    weak = soft.search("course-1", "zzzqqq")
    assert weak.status == STATUS_LOW_CONFIDENCE and weak.low_confidence and not weak.evidence_sufficient


def test_reranker_improves_ordering_and_handles_failures():
    reranker = HeuristicReranker()
    scores = reranker.score("loops repeat instructions", [
        "functions group reusable statements",
        "loops repeat instructions while condition holds",
    ])
    assert scores[1] > scores[0]
    retriever = memory_retriever(reranker=reranker)
    retriever.index_records("course-1", [
        record("c1", "functions group reusable statements"),
        record("c2", "loops repeat instructions while condition holds"),
    ])
    result = retriever.search("course-1", "loops repeat instructions")
    assert result.items[0].chunk_id == "c2"
    assert result.metrics["reranker"] == "heuristic"

    class Broken:
        name = "broken"

        def score(self, query, texts):
            raise RuntimeError("reranker offline")

    fallback = memory_retriever(reranker=Broken())
    fallback.index_records("course-1", [record("c1", "loops repeat instructions")])
    degraded = fallback.search("course-1", "loops repeat instructions")
    assert degraded.items and any("reranker" in error for error in degraded.errors)


def test_deletes_and_schema_validation_and_collection_versions():
    retriever = memory_retriever()
    retriever.index_records("course-1", [record("c1", "a", document_id="m1"), record("c2", "b", document_id="m2")])
    retriever.delete_document("course-1", "m1")
    remaining = retriever.search("course-1", "b", filters={"document_ids": ["m2"]})
    assert {item.chunk_id for item in remaining.items} == {"c2"}
    assert retriever.store.scroll_chunk_ids("course-1", retriever.collection_name()) == {"c2"}
    retriever.delete_course("course-1")
    assert retriever.store.count("course-1") == 0

    retriever.index_records("course-1", [record("c1", "hello")])
    other = memory_retriever(hash_settings(embedding={"hash_dimension": 128}))
    assert other.collection_name() != retriever.collection_name()
    collection = retriever.collection_name()
    with pytest.raises(VectorStoreSchemaError):
        retriever.store.ensure_collection(collection, 128)


def test_disabled_store_raises_retrieval_error():
    from app.ai.retrieval.hybrid import RetrievalError

    settings = hash_settings(qdrant={"url": "", "path": ""})
    store = QdrantVectorStore(settings.qdrant)
    assert store.enabled is False
    retriever = HybridRetriever(store=store, embeddings=EmbeddingService(settings.embedding), settings=settings)
    with pytest.raises(RetrievalError):
        retriever.search("course-1", "hello")

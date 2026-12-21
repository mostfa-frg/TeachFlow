"""Hybrid retrieval: dense + sparse candidates, RRF fusion, reranking and confidence states."""

import hashlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.ai.config import AISettings, get_ai_settings
from app.ai.embeddings import EmbeddingError, EmbeddingService, get_embedding_service
from app.ai.retrieval.adaptive import QueryPlan, fixed_plan, plan_query
from app.ai.retrieval.cache import RetrievalCache
from app.ai.retrieval.confidence import ConfidenceAssessment, assess_confidence
from app.ai.retrieval.context_compression import compress_context
from app.ai.retrieval.qdrant_store import (
    QdrantVectorStore,
    VectorHit,
    VectorPoint,
    VectorStoreError,
)
from app.ai.retrieval.reranker import Reranker, get_reranker
from app.ai.retrieval.sparse import BM25SparseEncoder

logger = logging.getLogger("teachflow.ai")

STATUS_NO_DOCUMENTS = "no_documents"
STATUS_INSUFFICIENT = "insufficient_evidence"
STATUS_LOW_CONFIDENCE = "low_confidence"
STATUS_SUFFICIENT = "sufficient"

_NAMESPACE = uuid.UUID("6f1d1b8a-9c4c-5a3e-9d6a-7f3c2b1a0e9d")
_UNSET = object()


class RetrievalError(RuntimeError):
    pass


@dataclass
class RetrievedItem:
    chunk_id: str
    score: float
    fused_score: float
    rerank_score: float | None
    label: str
    text: str
    context: str
    locator: str
    source_file: str | None
    source_type: str
    document_id: str | None = None
    section_title: str | None = None
    page_number: int | None = None
    parent_text: str | None = None
    speaker: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    content_type: str | None = None
    ranks: dict[str, int] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)

    def as_dict(self, include_text: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "chunk_id": self.chunk_id,
            "score": round(self.score, 6),
            "fused_score": round(self.fused_score, 6),
            "rerank_score": round(self.rerank_score, 6) if self.rerank_score is not None else None,
            "label": self.label,
            "locator": self.locator,
            "source_file": self.source_file,
            "source_type": self.source_type,
            "document_id": self.document_id,
            "section_title": self.section_title,
            "page_number": self.page_number,
            "speaker": self.speaker,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "content_type": self.content_type,
            "ranks": self.ranks,
        }
        if include_text:
            data["text"] = self.text
            data["context"] = self.context
        return data


@dataclass
class RetrievalResult:
    status: str
    query: str
    items: list[RetrievedItem]
    best_score: float
    candidates: dict[str, int]
    metrics: dict[str, Any]
    filters: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    confidence: ConfidenceAssessment | None = None

    @property
    def evidence_sufficient(self) -> bool:
        return self.status == STATUS_SUFFICIENT

    @property
    def low_confidence(self) -> bool:
        return self.status == STATUS_LOW_CONFIDENCE

    @property
    def has_documents(self) -> bool:
        return self.status != STATUS_NO_DOCUMENTS

    def as_dict(self, include_text: bool = False) -> dict[str, Any]:
        return {
            "status": self.status,
            "query": self.query,
            "best_score": round(self.best_score, 6),
            "evidence_sufficient": self.evidence_sufficient,
            "low_confidence": self.low_confidence,
            "candidates": self.candidates,
            "metrics": self.metrics,
            "filters": self.filters,
            "errors": self.errors,
            "confidence": self.confidence.as_dict() if self.confidence is not None else None,
            "items": [item.as_dict(include_text=include_text) for item in self.items],
        }


class HybridRetriever:
    """Qdrant-backed dense + sparse retrieval with RRF fusion and reranking."""

    def __init__(
        self,
        *,
        store: QdrantVectorStore | None = None,
        embeddings: EmbeddingService | None = None,
        sparse: BM25SparseEncoder | None = None,
        reranker: Reranker | None | object = _UNSET,
        settings: AISettings | None = None,
        instructor_id: str | None = None,
    ) -> None:
        self.settings = settings or get_ai_settings()
        self.store = store or QdrantVectorStore(self.settings.qdrant, instructor_id=instructor_id)
        self.embeddings = embeddings or get_embedding_service(self.settings.embedding)
        self.sparse = sparse or BM25SparseEncoder()
        self._reranker = reranker
        retrieval = self.settings.retrieval
        self.cache = RetrievalCache(
            enabled=retrieval.query_cache_enabled,
            ttl_seconds=retrieval.query_cache_ttl_seconds,
            max_size=retrieval.query_cache_size,
        )
        self._index_version = 0

    # -- helpers ------------------------------------------------------------
    @property
    def reranker(self) -> Reranker | None:
        if self._reranker is _UNSET:
            self._reranker = get_reranker(self.settings.retrieval)
        return self._reranker  # type: ignore[return-value]

    def _require_enabled(self) -> None:
        if not self.store.enabled:
            raise RetrievalError("Qdrant is not configured. Set QDRANT_URL or QDRANT_PATH.")

    def _collection(self) -> tuple[str, dict[str, Any]]:
        info = self.embeddings.identity_info()
        if not info.get("available"):
            raise RetrievalError(info.get("error") or "Embedding backend is unavailable.")
        name = self.store.collection_name(info["model_key"], int(info["dimension"]))
        return name, info

    @staticmethod
    def _embedding_text(record: dict[str, Any]) -> str:
        if record.get("embed_text"):
            return str(record["embed_text"])
        parts = [
            record.get("source_file"),
            record.get("section_title"),
            record.get("locator"),
            record.get("text"),
        ]
        return " ".join(str(part) for part in parts if part)

    @staticmethod
    def _rerank_text(payload: dict[str, Any]) -> str:
        parts = [
            payload.get("source_file"),
            payload.get("section_title"),
            payload.get("locator"),
            payload.get("text"),
        ]
        return " ".join(str(part) for part in parts if part)

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        return str(uuid.uuid5(_NAMESPACE, f"teachflow:chunk:{chunk_id}"))

    def _invalidate_cache(self) -> None:
        self._index_version += 1
        self.cache.invalidate()

    @staticmethod
    def _trace_rerank(**details: Any) -> None:
        try:
            from app.ai.observability import current_trace

            trace = current_trace()
            if trace is not None:
                trace.record_rerank(**details)
        except Exception:  # pragma: no cover - telemetry must never break retrieval
            pass

    def invalidate_cache(self) -> None:
        self._invalidate_cache()

    def cache_stats(self) -> dict[str, Any]:
        data = self.cache.stats()
        data["index_version"] = self._index_version
        return data

    # -- indexing -----------------------------------------------------------
    def index_records(self, course_id: str, records: list[dict[str, Any]]) -> int:
        self._require_enabled()
        if not records:
            return 0
        # Repeatable indexing: collapse duplicate chunk ids so a retried batch
        # never embeds or upserts the same chunk twice.
        deduped: dict[str, dict[str, Any]] = {}
        for record in records:
            chunk_id = str(record.get("chunk_id") or uuid.uuid4())
            deduped[chunk_id] = {**record, "chunk_id": chunk_id}
        records = list(deduped.values())
        collection, info = self._collection()
        self.store.ensure_collection(collection, int(info["dimension"]))
        embed_inputs = [self._embedding_text(record) for record in records]
        try:
            dense_vectors = self.embeddings.embed(embed_inputs)
        except EmbeddingError as exc:
            raise RetrievalError(f"Embedding failed: {exc}") from exc
        if len(dense_vectors) != len(records):
            raise RetrievalError("Embedding count did not match chunk count.")
        created_at = datetime.now(timezone.utc).isoformat()
        points: list[VectorPoint] = []
        for record, embed_text, dense in zip(records, embed_inputs, dense_vectors):
            chunk_id = str(record["chunk_id"])
            sparse = self.sparse.encode_document(embed_text, observe=True)
            payload = {key: value for key, value in record.items() if key != "embed_text"}
            payload.update(
                {
                    "chunk_id": chunk_id,
                    "course_id": course_id,
                    "instructor_id": self.store.instructor_id,
                    "source_type": record.get("source_type") or "material",
                    "document_id": record.get("document_id") or record.get("material_id"),
                    "source_file": record.get("source_file") or record.get("filename"),
                    "text": record.get("text") or "",
                    "locator": record.get("locator") or "",
                    "section_title": record.get("section_title"),
                    "page_number": record.get("page_number"),
                    "parent_chunk_id": record.get("parent_chunk_id"),
                    "parent_text": record.get("parent_text"),
                    "content_type": record.get("content_type"),
                    "speaker": record.get("speaker"),
                    "start_ms": record.get("start_ms"),
                    "end_ms": record.get("end_ms"),
                    "embedding_model": info["model"],
                    "embedding_version": info["version"],
                    "embedding_dimension": info["dimension"],
                    "created_at": created_at,
                }
            )
            points.append(
                VectorPoint(
                    id=self._point_id(chunk_id),
                    dense=dense,
                    sparse_indices=sparse.indices,
                    sparse_values=sparse.values,
                    payload=payload,
                )
            )
        indexed = self.store.upsert(collection, points)
        self._invalidate_cache()
        return indexed

    def delete_document(self, course_id: str, document_id: str) -> None:
        if not self.store.enabled:
            return
        self.store.delete_document(course_id, document_id)
        self._invalidate_cache()

    def delete_course(self, course_id: str) -> None:
        if not self.store.enabled:
            return
        self.store.delete_course(course_id)
        self._invalidate_cache()

    def collection_name(self) -> str:
        name, _ = self._collection()
        return name

    # -- search -------------------------------------------------------------
    def _parse_filters(self, filters: dict[str, Any] | None) -> dict[str, Any]:
        filters = filters or {}
        document_ids = filters.get("document_ids") or filters.get("material_ids")
        if filters.get("document_id"):
            document_ids = [filters["document_id"]]
        if filters.get("material_id"):
            document_ids = [filters["material_id"]]
        if isinstance(document_ids, str):
            document_ids = [document_ids]
        source_types = filters.get("source_types")
        if filters.get("source_type"):
            source_types = [filters["source_type"]]
        if isinstance(source_types, str):
            source_types = [source_types]
        return {
            "document_ids": list(document_ids) if document_ids else None,
            "source_types": list(source_types) if source_types else None,
            "session_id": filters.get("session_id"),
        }

    def _cache_key(
        self,
        collection: str,
        info: dict[str, Any],
        course_id: str,
        query: str,
        parsed: dict[str, Any],
        limit: int | None,
        plan: QueryPlan,
        use_adaptive: bool,
    ) -> tuple[Any, ...]:
        normalized = " ".join((query or "").split()).casefold()
        query_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return self.cache.key(
            (
                collection,
                info.get("identity"),
                info.get("version"),
                self.store.instructor_id,
                str(course_id),
                query_hash,
                tuple(parsed["document_ids"] or ()),
                tuple(parsed["source_types"] or ()),
                parsed["session_id"],
                int(limit) if limit is not None else None,
                bool(use_adaptive),
                plan.strategy,
                plan.dense,
                plan.sparse,
                plan.dense_limit,
                plan.sparse_limit,
                plan.top_k,
                plan.rrf_k,
                plan.reranker_top_n,
                plan.max_context_chars,
                plan.use_parent_context,
                tuple(plan.source_types or ()),
            )
        )

    def _finish(
        self,
        result: RetrievalResult,
        cache_key: tuple[Any, ...] | None,
        started: float,
    ) -> RetrievalResult:
        result.metrics["cache_hit"] = False
        result.metrics["latency_ms"] = int((time.perf_counter() - started) * 1000)
        if cache_key is not None and self.cache.enabled:
            self.cache.set(cache_key, result)
        return result

    def search(
        self,
        course_id: str,
        query: str,
        *,
        limit: int | None = None,
        filters: dict[str, Any] | None = None,
        adaptive: bool | None = None,
        plan: QueryPlan | None = None,
        semantic_available: bool | None = None,
    ) -> RetrievalResult:
        started = time.perf_counter()
        self._require_enabled()
        retrieval = self.settings.retrieval
        collection, info = self._collection()
        use_adaptive = retrieval.adaptive_enabled if adaptive is None else bool(adaptive)
        semantic = (
            bool(info.get("backend") == "sentence_transformers")
            if semantic_available is None
            else bool(semantic_available)
        )
        if plan is None:
            plan = (
                plan_query(
                    query,
                    self.settings,
                    filters=filters,
                    semantic_available=semantic,
                    limit=limit,
                )
                if use_adaptive
                else fixed_plan(self.settings, limit=limit)
            )
        parsed = self._parse_filters(filters)
        if plan.source_types and not parsed["source_types"]:
            parsed["source_types"] = list(plan.source_types)
        cache_key: tuple[Any, ...] | None = None
        if self.cache.enabled:
            cache_key = self._cache_key(collection, info, course_id, query, parsed, limit, plan, use_adaptive)
            cached = self.cache.get(cache_key)
            if cached is not None:
                cached.metrics["cache_hit"] = True
                cached.metrics["cached_latency_ms"] = cached.metrics.get("latency_ms")
                cached.metrics["served_from_cache"] = True
                cached.metrics["latency_ms"] = int((time.perf_counter() - started) * 1000)
                return cached
        errors: list[str] = []
        self.store.ensure_collection(collection, int(info["dimension"]))
        total_documents = self.store.count(course_id, collection)
        top_k = max(1, int(plan.top_k))
        dense_active = bool(plan.dense and retrieval.dense_enabled)
        sparse_active = bool(plan.sparse and retrieval.sparse_enabled)
        dense_limit = max(1, int(plan.dense_limit))
        sparse_limit = max(1, int(plan.sparse_limit))
        rrf_k = max(1, int(plan.rrf_k))
        dense_hits: list[VectorHit] = []
        sparse_hits: list[VectorHit] = []
        if dense_active:
            try:
                query_vector = self.embeddings.embed_one(query)
                dense_hits = self.store.search_dense(
                    collection,
                    query_vector,
                    course_id,
                    limit=dense_limit,
                    document_ids=parsed["document_ids"],
                    source_types=parsed["source_types"],
                    session_id=parsed["session_id"],
                )
            except (EmbeddingError, VectorStoreError) as exc:
                errors.append(f"dense: {exc}")
                logger.warning("Dense retrieval unavailable: %s", exc)
        if sparse_active:
            try:
                sparse_query = self.sparse.encode_query(query)
                sparse_hits = self.store.search_sparse(
                    collection,
                    sparse_query.indices,
                    sparse_query.values,
                    course_id,
                    limit=sparse_limit,
                    document_ids=parsed["document_ids"],
                    source_types=parsed["source_types"],
                    session_id=parsed["session_id"],
                )
            except (EmbeddingError, VectorStoreError) as exc:
                errors.append(f"sparse: {exc}")
                logger.warning("Sparse retrieval unavailable: %s", exc)
        if errors and not dense_hits and not sparse_hits and len(errors) == int(dense_active) + int(sparse_active):
            raise RetrievalError("; ".join(errors))
        metrics: dict[str, Any] = {
            "collection": collection,
            "embedding_backend": info.get("backend"),
            "embedding_model": info.get("model"),
            "embedding_identity": info.get("identity"),
            "dense_enabled": dense_active,
            "sparse_enabled": sparse_active,
            "rrf_k": rrf_k,
            "total_documents": total_documents,
            "adaptive": use_adaptive,
            "strategy": plan.strategy,
            "plan": plan.as_dict(),
            "semantic_available": semantic,
        }
        fused: dict[str, dict[str, Any]] = {}
        for rank, hit in enumerate(dense_hits, 1):
            key = str(hit.payload.get("chunk_id") or hit.id)
            entry = fused.setdefault(
                key, {"key": key, "payload": hit.payload, "ranks": {}, "fused": 0.0}
            )
            entry["ranks"]["dense"] = rank
            entry["fused"] += 1.0 / (rrf_k + rank)
        for rank, hit in enumerate(sparse_hits, 1):
            key = str(hit.payload.get("chunk_id") or hit.id)
            entry = fused.setdefault(
                key, {"key": key, "payload": hit.payload, "ranks": {}, "fused": 0.0}
            )
            entry["ranks"]["sparse"] = rank
            entry["fused"] += 1.0 / (rrf_k + rank)
        candidates = sorted(fused.values(), key=lambda item: (-item["fused"], item["key"]))
        metrics["dense_hits"] = len(dense_hits)
        metrics["sparse_hits"] = len(sparse_hits)
        metrics["fused"] = len(candidates)
        if not candidates:
            status = STATUS_NO_DOCUMENTS if total_documents == 0 else STATUS_INSUFFICIENT
            confidence = assess_confidence(
                query,
                [],
                best_score=0.0,
                status=status,
                total_documents=total_documents,
                retrieval_settings=self.settings,
            )
            metrics["confidence_level"] = confidence.level
            metrics["confidence_score"] = confidence.score
            return self._finish(
                RetrievalResult(
                    status=status,
                    query=query,
                    items=[],
                    best_score=0.0,
                    candidates={"dense": len(dense_hits), "sparse": len(sparse_hits), "fused": 0, "reranked": 0},
                    metrics=metrics,
                    filters=parsed,
                    errors=errors,
                    confidence=confidence,
                ),
                cache_key,
                started,
            )
        reranker = self.reranker
        rerank_scores: list[float] | None = None
        if reranker is not None:
            rerank_started = time.perf_counter()
            reranker_name = getattr(reranker, "name", type(reranker).__name__)
            try:
                rerank_scores = reranker.score(query, [self._rerank_text(c["payload"]) for c in candidates])
                if len(rerank_scores) != len(candidates):
                    raise RetrievalError("Reranker returned an unexpected score count.")
                metrics["reranker"] = reranker_name
                self._trace_rerank(
                    reranker=reranker_name,
                    candidates=len(candidates),
                    latency_ms=int((time.perf_counter() - rerank_started) * 1000),
                )
            except Exception as exc:
                errors.append(f"reranker: {exc}")
                logger.warning("Reranker failed, using fused scores: %s", exc)
                rerank_scores = None
                self._trace_rerank(
                    reranker=reranker_name,
                    candidates=len(candidates),
                    latency_ms=int((time.perf_counter() - rerank_started) * 1000),
                    error=f"{type(exc).__name__}: {exc}",
                )
        if rerank_scores is None:
            max_rrf = 0.0
            if dense_active:
                max_rrf += 1.0 / (rrf_k + 1)
            if sparse_active:
                max_rrf += 1.0 / (rrf_k + 1)
            max_rrf = max(max_rrf, 1.0 / (rrf_k + 1))
            metrics.setdefault("reranker", "none")
            for candidate in candidates:
                candidate["score"] = max(0.0, min(1.0, candidate["fused"] / max_rrf))
                candidate["rerank_score"] = None
        else:
            for candidate, score in zip(candidates, rerank_scores):
                candidate["rerank_score"] = max(0.0, min(1.0, float(score)))
                candidate["score"] = candidate["rerank_score"]
        candidates.sort(key=lambda item: (-item["score"], -item["fused"], item["key"]))
        best_score = candidates[0]["score"]
        metrics["best_score"] = round(best_score, 6)
        kept = [candidate for candidate in candidates if candidate["score"] >= retrieval.min_score]
        if not kept:
            confidence = assess_confidence(
                query,
                [],
                best_score=best_score,
                status=STATUS_INSUFFICIENT,
                total_documents=total_documents,
                retrieval_settings=self.settings,
            )
            metrics["confidence_level"] = confidence.level
            metrics["confidence_score"] = confidence.score
            return self._finish(
                RetrievalResult(
                    status=STATUS_INSUFFICIENT,
                    query=query,
                    items=[],
                    best_score=best_score,
                    candidates={"dense": len(dense_hits), "sparse": len(sparse_hits), "fused": len(candidates), "reranked": len(candidates)},
                    metrics=metrics,
                    filters=parsed,
                    errors=errors,
                    confidence=confidence,
                ),
                cache_key,
                started,
            )
        pool = kept[: max(1, int(plan.reranker_top_n))] if reranker is not None else kept
        selected_inputs: list[dict[str, Any]] = []
        per_document: dict[str, int] = {}
        use_parent = bool(plan.use_parent_context and self.settings.chunking.parent_child_retrieval)
        for candidate in pool:
            payload = candidate["payload"]
            document_key = str(
                payload.get("document_id") or payload.get("source_file") or candidate["key"]
            )
            if per_document.get(document_key, 0) >= retrieval.max_per_document:
                continue
            text = str(payload.get("text") or "")
            locator = str(payload.get("locator") or "")
            source_file = payload.get("source_file")
            label = f"{source_file} · {locator}" if source_file else locator
            parent_text = payload.get("parent_text")
            context = text
            if use_parent and parent_text and text and text in str(parent_text):
                context = str(parent_text)[: self.settings.chunking.parent_context_chars]
            if not context:
                context = text
            per_document[document_key] = per_document.get(document_key, 0) + 1
            selected_inputs.append({**candidate, "context": context, "label": label})
            if len(selected_inputs) >= top_k:
                break
        compressed_entries, compression_stats = compress_context(
            selected_inputs,
            query,
            max_tokens=retrieval.max_context_tokens,
            max_chars=plan.max_context_chars,
            top_k=top_k,
            enabled=retrieval.compression_enabled,
            dedupe_threshold=retrieval.dedupe_overlap_threshold,
            min_chars=retrieval.compression_min_chars,
        )
        metrics["compression"] = compression_stats
        metrics["context_tokens"] = int(compression_stats.get("output_tokens") or 0)
        metrics["input_context_tokens"] = int(compression_stats.get("input_tokens") or 0)
        metrics["context_chars"] = int(compression_stats.get("output_chars") or 0)
        items = [
            RetrievedItem(
                chunk_id=str(entry["payload"].get("chunk_id") or entry["key"]),
                score=float(entry["score"]),
                fused_score=float(entry["fused"]),
                rerank_score=entry.get("rerank_score"),
                label=entry.get("label") or str(entry["key"]),
                text=str(entry["payload"].get("text") or ""),
                context=str(entry["context"]),
                locator=str(entry["payload"].get("locator") or ""),
                source_file=entry["payload"].get("source_file"),
                source_type=str(entry["payload"].get("source_type") or "material"),
                document_id=entry["payload"].get("document_id"),
                section_title=entry["payload"].get("section_title"),
                page_number=entry["payload"].get("page_number"),
                parent_text=entry["payload"].get("parent_text"),
                speaker=entry["payload"].get("speaker"),
                start_ms=entry["payload"].get("start_ms"),
                end_ms=entry["payload"].get("end_ms"),
                content_type=entry["payload"].get("content_type"),
                ranks=dict(entry["ranks"]),
                payload=entry["payload"],
            )
            for entry in compressed_entries
        ]
        status = STATUS_LOW_CONFIDENCE if best_score < retrieval.low_confidence_score else STATUS_SUFFICIENT
        if not items:
            status = STATUS_INSUFFICIENT
        confidence = assess_confidence(
            query,
            items,
            best_score=best_score,
            status=status,
            total_documents=total_documents,
            retrieval_settings=self.settings,
        )
        metrics["selected"] = len(items)
        metrics["confidence_level"] = confidence.level
        metrics["confidence_score"] = confidence.score
        return self._finish(
            RetrievalResult(
                status=status,
                query=query,
                items=items,
                best_score=best_score,
                candidates={
                    "dense": len(dense_hits),
                    "sparse": len(sparse_hits),
                    "fused": len(candidates),
                    "reranked": len(candidates),
                    "kept": len(kept),
                },
                metrics=metrics,
                filters=parsed,
                errors=errors,
                confidence=confidence,
            ),
            cache_key,
            started,
        )


__all__ = [
    "HybridRetriever",
    "RetrievalError",
    "RetrievalResult",
    "RetrievedItem",
    "STATUS_INSUFFICIENT",
    "STATUS_LOW_CONFIDENCE",
    "STATUS_NO_DOCUMENTS",
    "STATUS_SUFFICIENT",
]

"""Qdrant indexing hooks: materials, backfill, verification and assistant helpers."""

import logging
from typing import Any, Callable, Iterable

from sqlalchemy import select

from app.ai.config import AISettings, get_ai_settings
from app.ai.retrieval.confidence import CONFIDENCE_LOW, assess_confidence
from app.ai.retrieval.hybrid import (
    STATUS_INSUFFICIENT,
    STATUS_LOW_CONFIDENCE,
    STATUS_NO_DOCUMENTS,
    STATUS_SUFFICIENT,
    HybridRetriever,
    RetrievalError,
    RetrievalResult,
)
from app.ai.retrieval.query_rewrite import content_terms, optimize_query

logger = logging.getLogger("teachflow.ai")

_retrievers: dict[tuple[Any, ...], HybridRetriever] = {}


def _settings_key(settings: AISettings) -> tuple[Any, ...]:
    parts: list[Any] = []
    for name in ("embedding", "chunking", "qdrant", "retrieval"):
        section = getattr(settings, name)
        values = []
        for field_name in section.__dataclass_fields__:
            value = getattr(section, field_name)
            if field_name in {"api_key"}:
                value = bool(value)
            values.append(value)
        parts.append((name, tuple(values)))
    return tuple(parts)


def qdrant_enabled(settings: AISettings | None = None) -> bool:
    return bool((settings or get_ai_settings()).qdrant.enabled)


def get_default_retriever(settings: AISettings | None = None) -> HybridRetriever | None:
    current = settings or get_ai_settings()
    if not current.qdrant.enabled:
        return None
    key = _settings_key(current)
    retriever = _retrievers.get(key)
    if retriever is None:
        retriever = HybridRetriever(settings=current)
        _retrievers[key] = retriever
    return retriever


def reset_retrievers() -> None:
    for retriever in list(_retrievers.values()):
        try:
            retriever.store.close()
        except Exception:  # pragma: no cover - defensive
            pass
    _retrievers.clear()


def material_chunk_records(material: Any, chunks: Iterable[Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for chunk in chunks:
        parent_key = getattr(chunk, "parent_key", None)
        records.append(
            {
                "chunk_id": chunk.id,
                "document_id": material.id,
                "material_id": material.id,
                "source_file": material.filename,
                "locator": chunk.locator,
                "text": chunk.text,
                "parent_chunk_id": f"{material.id}:{parent_key}" if parent_key else None,
                "parent_text": getattr(chunk, "parent_text", None),
                "section_title": getattr(chunk, "section_title", None),
                "page_number": getattr(chunk, "page_number", None),
                "content_type": getattr(chunk, "content_type", None),
                "speaker": getattr(chunk, "speaker", None),
                "start_ms": getattr(chunk, "start_ms", None),
                "end_ms": getattr(chunk, "end_ms", None),
                "source_type": "material",
                "session_id": None,
            }
        )
    return records


def index_records(
    course_id: str,
    records: list[dict[str, Any]],
    *,
    retriever: HybridRetriever | None = None,
    settings: AISettings | None = None,
) -> dict[str, Any]:
    current = settings or get_ai_settings()
    if not current.qdrant.enabled and retriever is None:
        return {"enabled": False, "indexed": 0}
    active = retriever or get_default_retriever(current)
    if active is None:
        return {"enabled": False, "indexed": 0}
    indexed = active.index_records(course_id, records)
    return {"enabled": True, "indexed": indexed, "collection": active.collection_name()}


def index_material(
    material: Any,
    chunks: Iterable[Any] | None = None,
    *,
    retriever: HybridRetriever | None = None,
    settings: AISettings | None = None,
) -> dict[str, Any]:
    chunk_list = list(chunks if chunks is not None else material.chunks)
    if not chunk_list:
        return {"enabled": qdrant_enabled(settings), "indexed": 0}
    return index_records(
        material.course_id,
        material_chunk_records(material, chunk_list),
        retriever=retriever,
        settings=settings,
    )


def index_material_best_effort(material: Any, chunks: Iterable[Any] | None = None) -> dict[str, Any]:
    settings = get_ai_settings()
    if not settings.qdrant.enabled:
        return {"enabled": False, "indexed": 0, "skipped": "qdrant_disabled"}
    try:
        result = index_material(material, chunks, settings=settings)
        result["skipped"] = None
        return result
    except Exception as exc:
        logger.warning("Vector indexing skipped for material %s: %s", getattr(material, "id", "?"), exc)
        return {"enabled": True, "indexed": 0, "error": str(exc)[:300]}


def delete_material_vectors(course_id: str, material_id: str) -> dict[str, Any]:
    settings = get_ai_settings()
    if not settings.qdrant.enabled:
        return {"enabled": False, "deleted": False}
    try:
        retriever = get_default_retriever(settings)
        if retriever is None:
            return {"enabled": False, "deleted": False}
        retriever.delete_document(course_id, material_id)
        return {"enabled": True, "deleted": True}
    except Exception as exc:
        logger.warning("Vector cleanup skipped for material %s: %s", material_id, exc)
        return {"enabled": True, "deleted": False, "error": str(exc)[:300]}


def delete_course_vectors(course_id: str) -> dict[str, Any]:
    settings = get_ai_settings()
    if not settings.qdrant.enabled:
        return {"enabled": False, "deleted": False}
    try:
        retriever = get_default_retriever(settings)
        if retriever is None:
            return {"enabled": False, "deleted": False}
        retriever.delete_course(course_id)
        return {"enabled": True, "deleted": True}
    except Exception as exc:
        logger.warning("Vector cleanup skipped for course %s: %s", course_id, exc)
        return {"enabled": True, "deleted": False, "error": str(exc)[:300]}


def _merge_results(
    question: str,
    results: list[RetrievalResult],
    retriever: HybridRetriever,
) -> RetrievalResult:
    if not results:
        raise RetrievalError("Retrieval did not run.")
    primary = results[0]
    seen: set[str] = set()
    items = []
    errors: list[str] = []
    for result in results:
        for error in result.errors:
            if error not in errors:
                errors.append(error)
        for item in result.items:
            if item.chunk_id in seen:
                continue
            seen.add(item.chunk_id)
            items.append(item)
    best_score = max((result.best_score for result in results), default=0.0)
    total_documents = next(
        (
            result.metrics.get("total_documents")
            for result in results
            if result.metrics.get("total_documents") is not None
        ),
        None,
    )
    if items:
        status = (
            STATUS_LOW_CONFIDENCE
            if best_score < retriever.settings.retrieval.low_confidence_score
            else STATUS_SUFFICIENT
        )
    else:
        status = (
            STATUS_NO_DOCUMENTS
            if all(result.status == STATUS_NO_DOCUMENTS for result in results)
            else STATUS_INSUFFICIENT
        )
    confidence = assess_confidence(
        question,
        items,
        best_score=best_score,
        status=status,
        total_documents=total_documents,
        retrieval_settings=retriever.settings,
    )
    metrics = dict(primary.metrics)
    metrics["executed_queries"] = len(results)
    metrics["confidence_level"] = confidence.level
    metrics["confidence_score"] = confidence.score
    metrics["total_candidates"] = sum(len(result.items) for result in results)
    return RetrievalResult(
        status=status,
        query=question,
        items=items,
        best_score=best_score,
        candidates=primary.candidates,
        metrics=metrics,
        filters=primary.filters,
        errors=errors,
        confidence=confidence,
    )


def retrieve_hybrid_sources(
    course_id: str,
    question: str,
    *,
    retriever: HybridRetriever | None = None,
    filters: dict[str, Any] | None = None,
    history: Iterable[Any] | None = None,
    adaptive: bool | None = None,
    enable_rewrite: bool | None = None,
    enable_expansion: bool | None = None,
) -> tuple[list[dict[str, str]], RetrievalResult | None]:
    """Return assistant-compatible source dicts from the hybrid retriever.

    Original queries are kept; deterministic rewrites/expansions are searched
    alongside them and merged without duplicating chunks. Filters are passed
    to every search untouched, and low-confidence evidence triggers one
    bounded refinement pass before confidence is reassessed.
    """
    active = retriever or get_default_retriever()
    if active is None:
        return [], None
    rewrite = optimize_query(
        question,
        history=history,
        settings=active.settings,
        enable_rewrite=enable_rewrite,
        enable_expansion=enable_expansion,
    )
    queries = rewrite.search_queries()
    results: list[RetrievalResult] = []
    executed: list[str] = []
    for query_text in queries:
        results.append(
            active.search(course_id, query_text, filters=filters, adaptive=adaptive)
        )
        executed.append(query_text.casefold())
    final = _merge_results(question, results, active)
    refinement: dict[str, Any] = {"attempted": False, "reason": None, "improved": False}
    initial_status = final.status
    initial_level = final.confidence.level if final.confidence is not None else None
    if final.confidence is not None and (
        final.status == STATUS_LOW_CONFIDENCE or final.confidence.level == CONFIDENCE_LOW
    ):
        extra_queries: list[str] = []
        simplified = " ".join(content_terms(question)[:8])
        for candidate in (simplified, rewrite.rewritten if not rewrite.skipped else ""):
            clean = " ".join((candidate or "").split())
            if clean and clean.casefold() not in executed and clean.casefold() not in {
                query.casefold() for query in extra_queries
            }:
                extra_queries.append(clean)
        if extra_queries:
            refinement = {"attempted": True, "reason": "refine_low_confidence", "improved": False}
            for query_text in extra_queries:
                results.append(
                    active.search(course_id, query_text, filters=filters, adaptive=adaptive)
                )
                executed.append(query_text.casefold())
            final = _merge_results(question, results, active)
            improved = (
                final.status == STATUS_SUFFICIENT
                or (final.confidence is not None and final.confidence.level != CONFIDENCE_LOW)
            )
            refinement["improved"] = bool(improved)
        else:
            refinement = {"attempted": False, "reason": "no_additional_query", "improved": False}
    final.metrics["refinement"] = refinement
    final.metrics["confidence_initial"] = {
        "status": initial_status,
        "level": initial_level,
    }
    final.metrics["query_rewrite"] = {
        "skipped": rewrite.skipped,
        "reasons": list(rewrite.reasons),
        "language": rewrite.language,
        "rewritten_changed": rewrite.rewritten.strip() != rewrite.original.strip(),
        "search_variants": len(queries),
        "expansions": len(rewrite.expansions),
        "filters_separate": True,
    }
    try:
        from app.ai.observability import current_trace

        trace = current_trace()
        if trace is not None:
            trace.record_retrieval(
                strategy=final.metrics.get("strategy"),
                status=final.status,
                selected=len(final.items),
                confidence_level=final.confidence.level if final.confidence else None,
                latency_ms=final.metrics.get("latency_ms"),
                cached=bool(final.metrics.get("cache_hit")),
                variants=len(results),
                confidence_score=final.confidence.score if final.confidence else None,
                best_score=round(final.best_score, 4),
                refinement_attempted=bool(refinement.get("attempted")),
                refinement_improved=bool(refinement.get("improved")),
            )
            trace.add_step(
                "retrieval",
                status="ok",
                strategy=final.metrics.get("strategy"),
                adaptive=final.metrics.get("adaptive"),
                confidence_level=final.confidence.level if final.confidence else None,
                confidence_score=final.confidence.score if final.confidence else None,
                variants=len(results),
                selected=len(final.items),
                best_score=round(final.best_score, 4),
                cache_hit=bool(final.metrics.get("cache_hit")),
                refinement_attempted=bool(refinement.get("attempted")),
                refinement_improved=bool(refinement.get("improved")),
                latency_ms=final.metrics.get("latency_ms"),
            )
    except Exception:  # pragma: no cover - telemetry must never break retrieval
        pass
    if final.status in {STATUS_NO_DOCUMENTS, STATUS_INSUFFICIENT} or not final.items:
        return [], final
    sources: list[dict[str, str]] = []
    for item in final.items:
        text = (item.context or item.text)[:1800]
        sources.append(
            {
                "ref": "chunk:" + item.chunk_id,
                "kind": "material",
                "label": item.label,
                "text": text,
            }
        )
    return sources, final


def backfill_course(
    db: Any,
    course_id: str,
    *,
    retriever: HybridRetriever | None = None,
    settings: AISettings | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    from app.models import Material

    current = settings or get_ai_settings()
    active = retriever or get_default_retriever(current)
    if active is None:
        raise RetrievalError("Qdrant is not configured. Set QDRANT_URL or QDRANT_PATH.")
    materials = list(db.scalars(select(Material).where(Material.course_id == course_id)).all())
    indexed = 0
    documents = 0
    skipped = []
    total = len(materials)
    if progress_callback is not None:
        progress_callback(0, total, "preparing_materials")
    for position, material in enumerate(materials, 1):
        chunks = list(material.chunks)
        if not chunks:
            skipped.append(material.id)
            if progress_callback is not None:
                progress_callback(position, total, f"skipped_material:{material.id}")
            continue
        indexed += active.index_records(course_id, material_chunk_records(material, chunks))
        documents += 1
        if progress_callback is not None:
            progress_callback(position, total, f"indexed_material:{material.id}")
    return {
        "course_id": course_id,
        "documents": documents,
        "chunks_indexed": indexed,
        "skipped_materials": skipped,
        "collection": active.collection_name(),
    }


def verify_course(
    db: Any,
    course_id: str,
    *,
    retriever: HybridRetriever | None = None,
    settings: AISettings | None = None,
) -> dict[str, Any]:
    from app.models import Material, MaterialChunk

    current = settings or get_ai_settings()
    active = retriever or get_default_retriever(current)
    if active is None:
        raise RetrievalError("Qdrant is not configured. Set QDRANT_URL or QDRANT_PATH.")
    collection = active.collection_name()
    expected = set(
        db.scalars(
            select(MaterialChunk.id)
            .join(Material, MaterialChunk.material_id == Material.id)
            .where(Material.course_id == course_id)
        ).all()
    )
    indexed = active.store.scroll_chunk_ids(course_id, collection)
    missing = sorted(expected - indexed)
    extra = sorted(indexed - expected)
    return {
        "course_id": course_id,
        "collection": collection,
        "expected": len(expected),
        "indexed": len(indexed),
        "missing": missing[:100],
        "extra": extra[:100],
        "ok": not missing and not extra,
    }


__all__ = [
    "backfill_course",
    "delete_course_vectors",
    "delete_material_vectors",
    "get_default_retriever",
    "index_material",
    "index_material_best_effort",
    "index_records",
    "material_chunk_records",
    "qdrant_enabled",
    "reset_retrievers",
    "retrieve_hybrid_sources",
    "verify_course",
]

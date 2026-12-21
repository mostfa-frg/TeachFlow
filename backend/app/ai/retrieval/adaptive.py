"""Lightweight deterministic query classification for adaptive retrieval.

The classifier never calls an LLM. It inspects the query text and any explicit
filters and selects retrieval knobs (dense/sparse, candidate limits, fusion,
reranking pool and context budget) for that request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.ai.config import AISettings, RetrievalSettings, get_ai_settings

ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
QUOTED_RE = re.compile(r'"[^"]+"|\'[^\']+\'|`[^`]+`|«[^»]+»')
EXACT_MARKER_RE = re.compile(
    r"\b(exact|keyword|verbatim|error code|identifier|function name|class name|filename)\b"
    r"|بالضبط|حرفياً|الكلمة المفتاحية|اسم الدالة|اسم الملف|رمز الخطأ",
    re.IGNORECASE,
)
CODE_TOKEN_RE = re.compile(
    r"(?<![\w/])("
    r"[A-Za-z_][A-Za-z0-9]*_[A-Za-z0-9_]+"          # snake_case
    r"|[a-z]+[A-Z][A-Za-z0-9]*"                       # camelCase
    r"|[A-Za-z_][\w]*[./:][\w./:-]*"                  # dotted/path tokens
    r"|[A-Z]{2,}[0-9]*"                               # acronyms
    r"|[\w-]+\.(py|js|ts|md|txt|pdf|json|csv|srt|vtt|html|css)\b"
    r")"
)
TIMESTAMP_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
TRANSCRIPT_TERMS_RE = re.compile(
    r"\b(transcript|timestamp|subtitle|subtitles|caption|said|mentioned at|at minute|which minute)\b"
    r"|النص\s+المكتوب|النص\s+المفرغ|التفريغ|التوقيت|الطابع\s+الزمني|الدقيقة|متى\s+قال|في\s+أي\s+دقيقة|الترجمة",
    re.IGNORECASE,
)
BROAD_TERMS_RE = re.compile(
    r"\b(overview|summary|summari[sz]e|whole|entire|full context|broader|around|background|recap)\b"
    r"|نظرة\s+عامة|ملخص|لخّص|ملخص\s+كامل|السياق|شرح\s+كامل|خلفية",
    re.IGNORECASE,
)
CONCEPTUAL_RE = re.compile(
    r"\b(how|why|explain|define|definition|difference|compare|concept|understand|meaning|when to use)\b"
    r"|كيف|لماذا|اشرح|وضح|ما\s+هو|ما\s+هي|ما\s+معنى|الفرق|تعريف|مفهوم|قارن",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class QueryPlan:
    strategy: str
    dense: bool
    sparse: bool
    dense_limit: int
    sparse_limit: int
    top_k: int
    rrf_k: int
    reranker_top_n: int
    max_context_chars: int
    use_parent_context: bool
    source_types: tuple[str, ...] | None
    reasons: tuple[str, ...]
    adaptive: bool = True

    @property
    def candidate_k(self) -> int:
        return max(self.dense_limit if self.dense else 0, self.sparse_limit if self.sparse else 0)

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "dense": self.dense,
            "sparse": self.sparse,
            "dense_limit": self.dense_limit,
            "sparse_limit": self.sparse_limit,
            "top_k": self.top_k,
            "rrf_k": self.rrf_k,
            "reranker_top_n": self.reranker_top_n,
            "max_context_chars": self.max_context_chars,
            "use_parent_context": self.use_parent_context,
            "source_types": list(self.source_types) if self.source_types else None,
            "reasons": list(self.reasons),
            "adaptive": self.adaptive,
        }


def is_exact_keyword_query(query: str) -> bool:
    text = query.strip()
    if not text:
        return False
    if QUOTED_RE.search(text) or EXACT_MARKER_RE.search(text):
        return True
    return bool(CODE_TOKEN_RE.search(text))


def is_transcript_query(query: str) -> bool:
    return bool(TIMESTAMP_RE.search(query) or TRANSCRIPT_TERMS_RE.search(query))


def _normalise_source_types(filters: dict[str, Any] | None) -> list[str] | None:
    if not filters:
        return None
    value = filters.get("source_types") or filters.get("source_type")
    if not value:
        return None
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def plan_query(
    query: str,
    settings: AISettings | RetrievalSettings | None = None,
    *,
    filters: dict[str, Any] | None = None,
    semantic_available: bool | None = None,
    limit: int | None = None,
) -> QueryPlan:
    """Return a deterministic retrieval plan for one query.

    ``semantic_available`` lets the caller indicate whether true semantic
    embeddings are active (e.g. ``BAAI/bge-m3``). With the deterministic hash
    fallback, conceptual queries keep sparse retrieval enabled because dense
    hash vectors are lexical rather than semantic.
    """
    current = settings or get_ai_settings()
    retrieval = getattr(current, "retrieval", current)
    base_top = max(1, int(limit or retrieval.top_k))
    base_candidate = max(base_top, int(retrieval.candidate_k))
    base_rerank_n = max(1, int(retrieval.reranker_top_n))
    base_context = max(200, int(retrieval.max_context_chars))
    text = query or ""
    lower = text.casefold()
    explicit_sources = _normalise_source_types(filters)
    has_metadata_filter = bool(
        filters
        and (
            filters.get("document_id")
            or filters.get("material_id")
            or filters.get("document_ids")
            or filters.get("material_ids")
            or filters.get("session_id")
            or explicit_sources
        )
    )
    reasons: list[str] = []

    if explicit_sources and any(item.lower() == "transcript" for item in explicit_sources):
        reasons.append("transcript_filter")
        return QueryPlan(
            strategy="transcript",
            dense=True,
            sparse=True,
            dense_limit=base_candidate,
            sparse_limit=base_candidate,
            top_k=base_top,
            rrf_k=retrieval.rrf_k,
            reranker_top_n=base_rerank_n,
            max_context_chars=min(base_context, max(1200, int(base_context * 0.75))),
            use_parent_context=False,
            source_types=tuple(explicit_sources),
            reasons=tuple(reasons + ["timestamp_aware"]),
        )
    if is_transcript_query(text):
        reasons.append("transcript_language")
        return QueryPlan(
            strategy="transcript",
            dense=retrieval.dense_enabled,
            sparse=retrieval.sparse_enabled,
            dense_limit=base_candidate,
            sparse_limit=base_candidate,
            top_k=base_top,
            rrf_k=retrieval.rrf_k,
            reranker_top_n=base_rerank_n,
            max_context_chars=min(base_context, max(1200, int(base_context * 0.75))),
            use_parent_context=False,
            source_types=("transcript",),
            reasons=tuple(reasons + ["timestamp_aware"]),
        )
    if is_exact_keyword_query(text):
        reasons.append("exact_or_identifier_terms")
        return QueryPlan(
            strategy="keyword",
            dense=False,
            sparse=True,
            dense_limit=0,
            sparse_limit=base_candidate,
            top_k=max(3, base_top - 2),
            rrf_k=retrieval.rrf_k,
            reranker_top_n=max(1, base_rerank_n - 2),
            max_context_chars=min(base_context, max(600, int(base_context * 0.75))),
            use_parent_context=False,
            source_types=tuple(explicit_sources) if explicit_sources else None,
            reasons=tuple(reasons),
        )
    if BROAD_TERMS_RE.search(lower):
        reasons.append("broader_context_terms")
        return QueryPlan(
            strategy="parent_child",
            dense=retrieval.dense_enabled,
            sparse=retrieval.sparse_enabled,
            dense_limit=min(200, max(base_candidate, int(base_candidate * 1.5))),
            sparse_limit=min(200, max(base_candidate, int(base_candidate * 1.5))),
            top_k=min(12, base_top + 2),
            rrf_k=retrieval.rrf_k,
            reranker_top_n=min(50, base_rerank_n + 2),
            max_context_chars=min(100_000, int(base_context * 1.5)),
            use_parent_context=True,
            source_types=tuple(explicit_sources) if explicit_sources else None,
            reasons=tuple(reasons),
        )
    if has_metadata_filter:
        reasons.append("explicit_metadata_filter")
        return QueryPlan(
            strategy="metadata_filtered",
            dense=retrieval.dense_enabled,
            sparse=retrieval.sparse_enabled,
            dense_limit=base_candidate,
            sparse_limit=base_candidate,
            top_k=base_top,
            rrf_k=retrieval.rrf_k,
            reranker_top_n=base_rerank_n,
            max_context_chars=base_context,
            use_parent_context=bool(getattr(getattr(current, "chunking", None), "parent_child_retrieval", True)),
            source_types=tuple(explicit_sources) if explicit_sources else None,
            reasons=tuple(reasons),
        )
    tokens = [token for token in re.findall(r"[^\W_]+", lower) if token]
    if CONCEPTUAL_RE.search(lower) or len(tokens) >= 7:
        reasons.append("conceptual_or_long_question")
        semantic = bool(semantic_available)
        if not semantic:
            reasons.append("hash_embedding_keeps_sparse")
        return QueryPlan(
            strategy="conceptual",
            dense=retrieval.dense_enabled,
            sparse=retrieval.sparse_enabled if not semantic else False,
            dense_limit=min(200, base_candidate if not semantic else max(base_candidate, base_top * 3)),
            sparse_limit=base_candidate if not semantic else 0,
            top_k=base_top,
            rrf_k=retrieval.rrf_k,
            reranker_top_n=base_rerank_n,
            max_context_chars=min(100_000, int(base_context * 1.25)),
            use_parent_context=True,
            source_types=tuple(explicit_sources) if explicit_sources else None,
            reasons=tuple(reasons),
        )
    reasons.append("default_hybrid")
    return QueryPlan(
        strategy="hybrid",
        dense=retrieval.dense_enabled,
        sparse=retrieval.sparse_enabled,
        dense_limit=base_candidate,
        sparse_limit=base_candidate,
        top_k=base_top,
        rrf_k=retrieval.rrf_k,
        reranker_top_n=base_rerank_n,
        max_context_chars=base_context,
        use_parent_context=True,
        source_types=tuple(explicit_sources) if explicit_sources else None,
        reasons=tuple(reasons),
    )


def fixed_plan(settings: AISettings | None = None, *, limit: int | None = None) -> QueryPlan:
    """The previous fixed retrieval configuration, expressed as a plan."""
    current = settings or get_ai_settings()
    retrieval = current.retrieval
    base_top = max(1, int(limit or retrieval.top_k))
    base_candidate = max(base_top, int(retrieval.candidate_k))
    return QueryPlan(
        strategy="fixed",
        dense=retrieval.dense_enabled,
        sparse=retrieval.sparse_enabled,
        dense_limit=base_candidate,
        sparse_limit=base_candidate,
        top_k=base_top,
        rrf_k=retrieval.rrf_k,
        reranker_top_n=max(1, int(retrieval.reranker_top_n)),
        max_context_chars=max(200, int(retrieval.max_context_chars)),
        use_parent_context=current.chunking.parent_child_retrieval,
        source_types=None,
        reasons=("fixed_configuration",),
        adaptive=False,
    )


__all__ = [
    "QueryPlan",
    "fixed_plan",
    "is_exact_keyword_query",
    "is_transcript_query",
    "plan_query",
]

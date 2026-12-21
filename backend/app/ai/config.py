"""Centralised AI configuration read from environment variables at call time."""

import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    value = _env(name)
    if not value:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        value = int(_env(name) or default)
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _float(name: str, default: float, minimum: float | None = None) -> float:
    try:
        value = float(_env(name) or default)
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    return value


@dataclass(frozen=True)
class EmbeddingSettings:
    backend: str = field(default_factory=lambda: _env("EMBEDDING_BACKEND", "auto").lower())
    model: str = field(default_factory=lambda: _env("EMBEDDING_MODEL", "BAAI/bge-m3"))
    model_path: str = field(default_factory=lambda: _env("TEACHFLOW_EMBEDDING_MODEL"))
    dimension: int | None = field(
        default_factory=lambda: int(_env("EMBEDDING_DIMENSION")) if _env("EMBEDDING_DIMENSION").isdigit() else None
    )
    hash_dimension: int = field(default_factory=lambda: _int("HASH_EMBEDDING_DIMENSION", 256, 32, 4096))
    batch_size: int = field(default_factory=lambda: _int("EMBEDDING_BATCH_SIZE", 32, 1, 512))
    max_chars: int = field(default_factory=lambda: _int("EMBEDDING_MAX_CHARS", 8000, 256, 100_000))
    cache_size: int = field(default_factory=lambda: _int("EMBEDDING_CACHE_SIZE", 2048, 0, 100_000))
    local_files_only: bool = field(default_factory=lambda: _bool("EMBEDDING_LOCAL_FILES_ONLY", True))
    allow_download: bool = field(default_factory=lambda: _bool("EMBEDDING_ALLOW_DOWNLOAD", False))


@dataclass(frozen=True)
class ChunkingSettings:
    strategy: str = field(default_factory=lambda: _env("CHUNKING_STRATEGY", "structure").lower())
    chunk_size: int = field(default_factory=lambda: _int("CHUNK_SIZE", 1600, 100, 20_000))
    chunk_overlap: int = field(default_factory=lambda: _int("CHUNK_OVERLAP", 200, 0, 4000))
    min_chunk_size: int = field(default_factory=lambda: _int("CHUNK_MIN_SIZE", 40, 1, 4000))
    max_chunk_size: int = field(default_factory=lambda: _int("CHUNK_MAX_SIZE", 4000, 100, 50_000))
    parent_child_retrieval: bool = field(default_factory=lambda: _bool("PARENT_CHILD_RETRIEVAL", True))
    parent_context_chars: int = field(default_factory=lambda: _int("PARENT_CONTEXT_CHARS", 4000, 200, 50_000))
    semantic_threshold: float = field(default_factory=lambda: _float("SEMANTIC_CHUNK_THRESHOLD", 0.35, 0.0))


@dataclass(frozen=True)
class QdrantSettings:
    url: str = field(default_factory=lambda: _env("QDRANT_URL"))
    api_key: str | None = field(default_factory=lambda: _env("QDRANT_API_KEY") or None, repr=False)
    path: str = field(default_factory=lambda: _env("QDRANT_PATH"))
    collection: str = field(default_factory=lambda: _env("QDRANT_COLLECTION", "teachflow_chunks"))
    timeout_seconds: float = field(default_factory=lambda: _float("QDRANT_TIMEOUT_SECONDS", 10.0, 0.5))
    instructor_id: str = field(default_factory=lambda: _env("TEACHFLOW_INSTRUCTOR_ID", "local-instructor"))
    enabled_flag: bool = field(default_factory=lambda: _bool("QDRANT_ENABLED", True))
    dense_vector: str = field(default_factory=lambda: _env("QDRANT_DENSE_VECTOR", "dense"))
    sparse_vector: str = field(default_factory=lambda: _env("QDRANT_SPARSE_VECTOR", "sparse"))

    @property
    def enabled(self) -> bool:
        return self.enabled_flag and bool(self.url or self.path)


@dataclass(frozen=True)
class RetrievalSettings:
    top_k: int = field(default_factory=lambda: _int("RETRIEVAL_TOP_K", 6, 1, 50))
    candidate_k: int = field(default_factory=lambda: _int("RETRIEVAL_CANDIDATE_K", 30, 1, 200))
    rrf_k: int = field(default_factory=lambda: _int("RETRIEVAL_RRF_K", 60, 1, 1000))
    min_score: float = field(default_factory=lambda: _float("RETRIEVAL_MIN_SCORE", 0.25, 0.0))
    low_confidence_score: float = field(default_factory=lambda: _float("RETRIEVAL_LOW_CONFIDENCE_SCORE", 0.5, 0.0))
    max_context_chars: int = field(default_factory=lambda: _int("RETRIEVAL_MAX_CONTEXT_CHARS", 8000, 200, 100_000))
    max_per_document: int = field(default_factory=lambda: _int("RETRIEVAL_MAX_PER_DOCUMENT", 4, 1, 50))
    dense_enabled: bool = field(default_factory=lambda: _bool("RETRIEVAL_DENSE_ENABLED", True))
    sparse_enabled: bool = field(default_factory=lambda: _bool("RETRIEVAL_SPARSE_ENABLED", True))
    reranker_enabled: bool = field(default_factory=lambda: _bool("RERANKER_ENABLED", True))
    reranker_model: str = field(default_factory=lambda: _env("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3"))
    reranker_top_n: int = field(default_factory=lambda: _int("RERANKER_TOP_N", 8, 1, 50))
    reranker_max_length: int = field(default_factory=lambda: _int("RERANKER_MAX_LENGTH", 512, 64, 4096))
    reranker_allow_download: bool = field(default_factory=lambda: _bool("RERANKER_ALLOW_DOWNLOAD", False))
    suspicious_document_chunks_blocked: bool = field(
        default_factory=lambda: _bool("GUARDRAIL_BLOCK_SUSPICIOUS_CHUNKS", False)
    )
    adaptive_enabled: bool = field(default_factory=lambda: _bool("ADAPTIVE_RETRIEVAL_ENABLED", True))
    query_rewrite_enabled: bool = field(default_factory=lambda: _bool("QUERY_REWRITE_ENABLED", True))
    query_expansion_enabled: bool = field(default_factory=lambda: _bool("QUERY_EXPANSION_ENABLED", True))
    max_query_variants: int = field(default_factory=lambda: _int("QUERY_MAX_VARIANTS", 3, 1, 8))
    compression_enabled: bool = field(default_factory=lambda: _bool("CONTEXT_COMPRESSION_ENABLED", True))
    max_context_tokens: int = field(default_factory=lambda: _int("RETRIEVAL_MAX_CONTEXT_TOKENS", 2000, 64, 100_000))
    dedupe_overlap_threshold: float = field(
        default_factory=lambda: _float("CONTEXT_DEDUPE_OVERLAP", 0.8, 0.0)
    )
    compression_min_chars: int = field(default_factory=lambda: _int("CONTEXT_COMPRESSION_MIN_CHARS", 80, 10, 10_000))
    confidence_high: float = field(default_factory=lambda: _float("CONFIDENCE_HIGH_THRESHOLD", 0.72, 0.0))
    confidence_medium: float = field(default_factory=lambda: _float("CONFIDENCE_MEDIUM_THRESHOLD", 0.5, 0.0))
    confidence_low: float = field(default_factory=lambda: _float("CONFIDENCE_LOW_THRESHOLD", 0.28, 0.0))
    query_cache_enabled: bool = field(default_factory=lambda: _bool("RETRIEVAL_CACHE_ENABLED", True))
    query_cache_ttl_seconds: float = field(
        default_factory=lambda: _float("RETRIEVAL_CACHE_TTL_SECONDS", 60.0, 0.0)
    )
    query_cache_size: int = field(default_factory=lambda: _int("RETRIEVAL_CACHE_SIZE", 256, 0, 10_000))


@dataclass(frozen=True)
class GuardrailSettings:
    max_question_chars: int = field(default_factory=lambda: _int("GUARDRAIL_MAX_QUESTION_CHARS", 1500, 1, 20_000))
    max_transcript_chars: int = field(default_factory=lambda: _int("GUARDRAIL_MAX_TRANSCRIPT_CHARS", 100_000, 1, 1_000_000))
    max_source_chars: int = field(default_factory=lambda: _int("GUARDRAIL_MAX_SOURCE_CHARS", 20_000, 100, 1_000_000))
    block_prompt_injection: bool = field(default_factory=lambda: _bool("GUARDRAIL_BLOCK_PROMPT_INJECTION", True))
    flagged_context_markers: bool = field(default_factory=lambda: _bool("GUARDRAIL_CONTEXT_MARKERS", True))


@dataclass(frozen=True)
class ObservabilitySettings:
    langsmith_api_key: str | None = field(
        default_factory=lambda: _env("LANGSMITH_API_KEY") or _env("LANGCHAIN_API_KEY") or None, repr=False
    )
    langsmith_project: str = field(default_factory=lambda: _env("LANGSMITH_PROJECT", "teachflow"))
    langsmith_tracing: bool = field(
        default_factory=lambda: _bool("LANGSMITH_TRACING", False) or _bool("LANGCHAIN_TRACING_V2", False)
    )
    persist_runs: bool = field(default_factory=lambda: _bool("TEACHFLOW_AI_PERSIST_RUNS", True))


@dataclass(frozen=True)
class AISettings:
    embedding: EmbeddingSettings = field(default_factory=EmbeddingSettings)
    chunking: ChunkingSettings = field(default_factory=ChunkingSettings)
    qdrant: QdrantSettings = field(default_factory=QdrantSettings)
    retrieval: RetrievalSettings = field(default_factory=RetrievalSettings)
    guardrails: GuardrailSettings = field(default_factory=GuardrailSettings)
    observability: ObservabilitySettings = field(default_factory=ObservabilitySettings)


def get_ai_settings() -> AISettings:
    """Return fresh settings so tests and runtime env changes are respected."""
    return AISettings()

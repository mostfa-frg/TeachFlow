"""Centralized embedding service: local model or deterministic hash fallback."""

import hashlib
import logging
import math
import re
import unicodedata
from collections import OrderedDict
from functools import lru_cache
from typing import Any

from app.ai.config import EmbeddingSettings, get_ai_settings

logger = logging.getLogger("teachflow.ai")

TOKEN_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)


class EmbeddingError(RuntimeError):
    pass


class EmbeddingUnavailableError(EmbeddingError):
    pass


class EmbeddingDimensionError(EmbeddingError):
    pass


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "").casefold()
    value = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", value)
    return value.translate(str.maketrans("أإآى", "اااي"))


def embed_tokens(value: str) -> list[str]:
    return TOKEN_PATTERN.findall(normalize_text(value))


def _l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 0:
        return vector
    return [v / norm for v in vector]


def _model_slug(name: str) -> str:
    base = (name or "bge-m3").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or "bge-m3"
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", base).strip("_").lower()
    return slug[:48] or "model"


@lru_cache(maxsize=4)
def _load_sentence_transformer(model_ref: str, local_files_only: bool) -> Any | None:
    from app.ai.local_models import is_locally_cached, offline_hub

    if local_files_only and not is_locally_cached(model_ref):
        logger.info("Embedding model '%s' is not cached locally; using deterministic fallback.", model_ref)
        return None
    try:
        with offline_hub(local_files_only):
            from sentence_transformers import SentenceTransformer

            return SentenceTransformer(model_ref, local_files_only=local_files_only)
    except Exception as exc:  # pragma: no cover - depends on local model cache
        logger.info("Embedding model unavailable locally (%s): %s", model_ref, exc)
        return None


class EmbeddingService:
    """Batched, cached, versioned embeddings with dimension validation."""

    def __init__(self, settings: EmbeddingSettings | None = None) -> None:
        self.settings = settings or get_ai_settings().embedding
        self._backend: str | None = None
        self._model: Any = None
        self._dimension: int | None = self.settings.dimension
        self._resolved = False
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._resolve_error: EmbeddingError | None = None

    # -- backend resolution -------------------------------------------------
    def _resolve(self) -> None:
        if self._resolved:
            if self._resolve_error is not None:
                raise self._resolve_error
            return
        wanted = (self.settings.backend or "auto").lower()
        if wanted in {"none", "off", "disabled"}:
            self._resolve_error = EmbeddingUnavailableError("Embeddings are disabled (EMBEDDING_BACKEND=none).")
            self._resolved = True
            raise self._resolve_error
        if wanted in {"hash", "hashed"}:
            self._backend = "hash"
            self._dimension = self._resolve_dimension(self.settings.hash_dimension)
            self._resolved = True
            return
        model_ref = self.settings.model_path or self.settings.model or "BAAI/bge-m3"
        local_only = self.settings.local_files_only and not self.settings.allow_download
        model = _load_sentence_transformer(model_ref, local_only)
        if model is None and wanted == "sentence_transformers":
            self._resolve_error = EmbeddingUnavailableError(
                f"Embedding model '{model_ref}' is not available locally. "
                "Install it or set EMBEDDING_BACKEND=hash / EMBEDDING_ALLOW_DOWNLOAD=true."
            )
            self._resolved = True
            raise self._resolve_error
        if model is not None:
            dimension = None
            getter = getattr(model, "get_sentence_embedding_dimension", None)
            if callable(getter):
                try:
                    dimension = int(getter())
                except Exception:  # pragma: no cover - defensive
                    dimension = None
            if self.settings.dimension and dimension and dimension != self.settings.dimension:
                self._resolve_error = EmbeddingDimensionError(
                    f"Embedding dimension mismatch: configured {self.settings.dimension}, "
                    f"model '{model_ref}' produces {dimension}."
                )
                self._resolved = True
                raise self._resolve_error
            self._backend = "sentence_transformers"
            self._model = model
            self._dimension = self.settings.dimension or dimension
            self._resolved = True
            return
        self._backend = "hash"
        self._dimension = self._resolve_dimension(self.settings.hash_dimension)
        self._resolved = True

    def _resolve_dimension(self, produced: int) -> int:
        if self.settings.dimension and self.settings.dimension != produced:
            raise EmbeddingDimensionError(
                f"Embedding dimension mismatch: configured {self.settings.dimension}, "
                f"backend produces {produced}."
            )
        return int(produced)

    def _ensure(self) -> None:
        self._resolve()

    # -- public properties --------------------------------------------------
    @property
    def backend(self) -> str:
        self._ensure()
        return self._backend or "hash"

    @property
    def dimension(self) -> int:
        self._ensure()
        if self._dimension is None:
            raise EmbeddingError("Embedding dimension could not be determined.")
        return self._dimension

    @property
    def model_name(self) -> str:
        self._ensure()
        if self._backend == "sentence_transformers":
            return self.settings.model or self.settings.model_path or "BAAI/bge-m3"
        return "hash"

    @property
    def model_version(self) -> str:
        return "1"

    @property
    def model_key(self) -> str:
        self._ensure()
        if self._backend == "sentence_transformers":
            return _model_slug(self.settings.model or self.settings.model_path or "bge-m3")
        return f"hash_{self.dimension}"

    @property
    def identity(self) -> str:
        return f"{self.model_name}@{self.model_version}:{self.dimension}"

    def identity_info(self) -> dict[str, Any]:
        try:
            self._ensure()
            return {
                "available": True,
                "backend": self._backend,
                "model": self.model_name,
                "version": self.model_version,
                "dimension": self.dimension,
                "model_key": self.model_key,
                "identity": self.identity,
            }
        except EmbeddingError as exc:
            return {
                "available": False,
                "backend": (self.settings.backend or "auto"),
                "model": self.settings.model,
                "dimension": self.settings.dimension,
                "error": str(exc),
            }

    # -- embedding ----------------------------------------------------------
    def _truncate(self, text: str) -> str:
        limit = max(1, int(self.settings.max_chars))
        return (text or "")[:limit]

    def _hash_vector(self, text: str) -> list[float]:
        dim = self.dimension
        vector = [0.0] * dim
        counts: dict[str, int] = {}
        for token in embed_tokens(text):
            counts[token] = counts.get(token, 0) + 1
        for token, tf in counts.items():
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            index = value % dim
            sign = 1.0 if (value >> 63) & 1 else -1.0
            vector[index] += (1.0 + math.log(tf)) * sign
        return _l2_normalize(vector)

    def _encode_missing(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        batch_size = max(1, int(self.settings.batch_size))
        for start in range(0, len(texts), batch_size):
            batch = texts[start:start + batch_size]
            if self._backend == "sentence_transformers":
                try:
                    encoded = self._model.encode(
                        batch,
                        normalize_embeddings=True,
                        show_progress_bar=False,
                        batch_size=batch_size,
                    )
                except Exception as exc:
                    raise EmbeddingError(f"Embedding model failed: {exc}") from exc
                for row in encoded:
                    vector = [float(x) for x in (row.tolist() if hasattr(row, "tolist") else row)]
                    if len(vector) != self.dimension:
                        raise EmbeddingDimensionError(
                            f"Embedding model returned dimension {len(vector)}, expected {self.dimension}."
                        )
                    vectors.append(_l2_normalize(vector))
            else:
                for text in batch:
                    vectors.append(self._hash_vector(text))
        return vectors

    def embed(self, texts: list[str]) -> list[list[float]]:
        self._ensure()
        truncated = [self._truncate(text) for text in texts]
        if not truncated:
            return []
        results: list[list[float] | None] = [None] * len(truncated)
        missing: dict[str, str] = {}
        keys: list[tuple[int, str]] = []
        for index, text in enumerate(truncated):
            key = hashlib.sha256(text.encode("utf-8")).hexdigest()
            keys.append((index, key))
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                results[index] = cached
            else:
                missing[key] = text
        if missing:
            fresh_keys = list(missing)
            fresh_vectors = self._encode_missing([missing[key] for key in fresh_keys])
            cache_size = max(0, int(self.settings.cache_size))
            for key, vector in zip(fresh_keys, fresh_vectors):
                if cache_size:
                    self._cache[key] = vector
                    self._cache.move_to_end(key)
                    while len(self._cache) > cache_size:
                        self._cache.popitem(last=False)
            for index, key in keys:
                if results[index] is None:
                    results[index] = self._cache.get(key)
        return [vector or [] for vector in results]

    def embed_one(self, text: str) -> list[float]:
        vectors = self.embed([text])
        return vectors[0] if vectors else []

    def health(self) -> dict[str, Any]:
        info = self.identity_info()
        info["cache_entries"] = len(self._cache)
        info["batch_size"] = self.settings.batch_size
        info["max_chars"] = self.settings.max_chars
        return info


_services: dict[tuple[Any, ...], EmbeddingService] = {}


def _settings_key(settings: EmbeddingSettings) -> tuple[Any, ...]:
    return tuple(getattr(settings, name) for name in settings.__dataclass_fields__)


def get_embedding_service(settings: EmbeddingSettings | None = None) -> EmbeddingService:
    current = settings or get_ai_settings().embedding
    key = _settings_key(current)
    service = _services.get(key)
    if service is None:
        service = EmbeddingService(current)
        _services[key] = service
    return service


def reset_embedding_services() -> None:
    _services.clear()

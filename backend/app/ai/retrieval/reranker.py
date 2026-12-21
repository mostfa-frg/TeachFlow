"""Cross-encoder reranker with a deterministic lexical fallback."""

import logging
import math
from functools import lru_cache
from typing import Any, Protocol

from app.ai.config import RetrievalSettings, get_ai_settings
from app.ai.retrieval.sparse import normalize, tokenize

logger = logging.getLogger("teachflow.ai")


class Reranker(Protocol):
    name: str

    def score(self, query: str, documents: list[str]) -> list[float]: ...


class HeuristicReranker:
    """Token coverage + bigram overlap reranker used when no cross-encoder is local."""

    name = "heuristic"

    def score(self, query: str, documents: list[str]) -> list[float]:
        query_tokens = tokenize(query)
        if not query_tokens or not documents:
            return [0.0 for _ in documents]
        query_set = set(query_tokens)
        query_bigrams = set(zip(query_tokens, query_tokens[1:])) if len(query_tokens) > 1 else set()
        scores: list[float] = []
        for document in documents:
            doc_tokens = tokenize(document[:4000])
            if not doc_tokens:
                scores.append(0.0)
                continue
            doc_set = set(doc_tokens)
            coverage = len(query_set & doc_set) / len(query_set)
            if query_bigrams:
                doc_bigrams = set(zip(doc_tokens, doc_tokens[1:]))
                phrase = len(query_bigrams & doc_bigrams) / len(query_bigrams)
            else:
                phrase = 0.0
            score = 0.8 * coverage + 0.2 * phrase
            scores.append(max(0.0, min(1.0, score)))
        return scores


class CrossEncoderReranker:
    name = "cross_encoder"

    def __init__(self, model: Any, max_length: int = 512, model_name: str = "") -> None:
        self.model = model
        self.max_length = max(64, int(max_length))
        self.model_name = model_name

    def score(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        pairs = [[query, (document or "")[:4000]] for document in documents]
        predict = getattr(self.model, "predict", None)
        if callable(predict):
            try:
                raw = predict(pairs, batch_size=16, show_progress_bar=False)
            except TypeError:
                raw = predict(pairs)
        elif callable(self.model):
            raw = self.model(pairs)
        else:  # pragma: no cover - defensive
            raise RuntimeError("Cross-encoder model has no predict method.")
        scores: list[float] = []
        for value in raw:
            try:
                number = float(value)
            except (TypeError, ValueError):
                number = float(getattr(value, "item", lambda: 0.0)())
            # Cross-encoder logits are unbounded; squash to a stable 0..1 confidence.
            if number < 0.0 or number > 1.0:
                number = 1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, number))))
            scores.append(max(0.0, min(1.0, number)))
        return scores


@lru_cache(maxsize=4)
def _load_cross_encoder(model_ref: str, max_length: int, allow_download: bool) -> Any | None:
    from app.ai.local_models import is_locally_cached, offline_hub

    if not allow_download and not is_locally_cached(model_ref):
        logger.info("Reranker model '%s' is not cached locally; using heuristic reranker.", model_ref)
        return None
    try:
        with offline_hub(not allow_download):
            from sentence_transformers import CrossEncoder

            return CrossEncoder(
                model_ref,
                max_length=max_length,
                local_files_only=not allow_download,
            )
    except Exception as exc:  # pragma: no cover - depends on local model cache
        logger.info("Reranker model unavailable locally (%s): %s", model_ref, exc)
        return None


def get_reranker(settings: RetrievalSettings | None = None) -> Reranker | None:
    current = settings or get_ai_settings().retrieval
    if not current.reranker_enabled:
        return None
    model = _load_cross_encoder(
        current.reranker_model,
        int(current.reranker_max_length),
        bool(current.reranker_allow_download),
    )
    if model is not None:
        return CrossEncoderReranker(model, current.reranker_max_length, current.reranker_model)
    return HeuristicReranker()


def reset_reranker_cache() -> None:
    _load_cross_encoder.cache_clear()


__all__ = [
    "CrossEncoderReranker",
    "HeuristicReranker",
    "Reranker",
    "get_reranker",
    "reset_reranker_cache",
]

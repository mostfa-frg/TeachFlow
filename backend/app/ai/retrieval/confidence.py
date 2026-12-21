"""Evidence-based confidence assessment with configurable levels.

Scores are deterministic heuristics built from retrieval, reranking and
evidence signals. They are **not** calibrated probabilities; no empirical
calibration has been performed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.ai.config import AISettings, RetrievalSettings, get_ai_settings

CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"
CONFIDENCE_INSUFFICIENT = "insufficient"

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "be", "of", "to", "in", "on", "at",
    "for", "and", "or", "with", "from", "by", "it", "this", "that", "as", "do", "does",
    "what", "how", "why", "when", "which", "who", "can", "could", "should", "would",
    "في", "من", "على", "الى", "إلى", "عن", "هذا", "هذه", "ذلك", "التي", "الذي", "ما", "كيف", "لماذا", "هل",
}
_NEGATIONS = {
    "not", "no", "never", "none", "cannot", "cant", "dont", "doesnt", "isnt", "arent",
    "without", "neither", "nor", "لا", "لم", "لن", "ليس", "ليست", "غير", "بدون",
}

ACTIONS = {
    CONFIDENCE_HIGH: "answer",
    CONFIDENCE_MEDIUM: "answer_with_uncertainty",
    CONFIDENCE_LOW: "refine_retrieval",
    CONFIDENCE_INSUFFICIENT: "ask_for_clarification",
}


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _terms(text: str) -> list[str]:
    return [token.casefold() for token in _TOKEN_RE.findall(text or "")]


def _content_terms(text: str) -> set[str]:
    return {token for token in _terms(text) if token not in _STOP and len(token) > 1}


def _item_value(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _item_text(item: Any) -> str:
    context = _item_value(item, "context")
    text = _item_value(item, "text")
    return str(context or text or "")


def _negated_term(text: str, terms: set[str]) -> bool:
    tokens = _terms(text)
    for index, token in enumerate(tokens):
        if token in terms:
            window = tokens[max(0, index - 2) : index + 3]
            if any(piece in _NEGATIONS for piece in window):
                return True
    return False


def _contradiction_count(items: list[Any], terms: set[str]) -> int:
    if not terms or len(items) < 2:
        return 0
    signals = []
    for item in items[:5]:
        text = _item_text(item)
        item_terms = set(_terms(text))
        signals.append(
            {
                "terms": item_terms & terms,
                "negated": _negated_term(text, item_terms & terms),
            }
        )
    contradictions = 0
    for left_index in range(len(signals)):
        for right_index in range(left_index + 1, len(signals)):
            shared = signals[left_index]["terms"] & signals[right_index]["terms"]
            if shared and signals[left_index]["negated"] != signals[right_index]["negated"]:
                contradictions += 1
    return contradictions


def _thresholds(retrieval: RetrievalSettings) -> dict[str, float]:
    low = _clamp(retrieval.confidence_low)
    medium = _clamp(retrieval.confidence_medium)
    high = _clamp(retrieval.confidence_high)
    # Keep the bands ordered even if an operator sets inconsistent values.
    medium = max(medium, low)
    high = max(high, medium)
    return {"high": high, "medium": medium, "low": low}


@dataclass(frozen=True)
class ConfidenceAssessment:
    level: str
    score: float
    signals: dict[str, Any]
    thresholds: dict[str, float]
    reasons: tuple[str, ...]
    recommended_action: str
    calibrated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "score": round(self.score, 4),
            "signals": self.signals,
            "thresholds": self.thresholds,
            "reasons": list(self.reasons),
            "recommended_action": self.recommended_action,
            "calibrated": self.calibrated,
            "note": "Deterministic heuristic confidence score; not a calibrated probability.",
        }


def assess_confidence(
    query: str,
    items: list[Any],
    *,
    best_score: float | None = None,
    status: str | None = None,
    total_documents: int | None = None,
    retrieval_settings: RetrievalSettings | AISettings | None = None,
    validation: dict[str, Any] | None = None,
) -> ConfidenceAssessment:
    """Classify evidence strength as high, medium, low or insufficient."""
    current = retrieval_settings or get_ai_settings()
    retrieval = getattr(current, "retrieval", current)
    thresholds = _thresholds(retrieval)
    reasons: list[str] = []
    terms = _content_terms(query)
    signals: dict[str, Any] = {
        "item_count": len(items),
        "total_documents": total_documents,
        "retrieval_status": status,
        "best_score": round(float(best_score), 4) if best_score is not None else None,
        "evidence_coverage": 0.0,
        "source_diversity": 0.0,
        "reranker_mean": None,
        "contradictions": 0,
        "validation": validation or {},
    }

    if validation:
        if validation.get("schema_valid") is False:
            reasons.append("schema_validation_failed")
            signals["output_validation"] = False
            return ConfidenceAssessment(
                level=CONFIDENCE_INSUFFICIENT,
                score=0.0,
                signals=signals,
                thresholds=thresholds,
                reasons=tuple(reasons + ["structured_output_invalid"]),
                recommended_action=ACTIONS[CONFIDENCE_INSUFFICIENT],
            )
        if validation.get("citations_valid") is False:
            reasons.append("citation_validation_failed")
        if validation.get("consistency") is False or validation.get("task_consistency") is False:
            reasons.append("task_consistency_failed")

    if not items or status in {"no_documents", "insufficient_evidence"}:
        reasons.append("no_sufficient_evidence")
        return ConfidenceAssessment(
            level=CONFIDENCE_INSUFFICIENT,
            score=0.0,
            signals=signals,
            thresholds=thresholds,
            reasons=tuple(reasons),
            recommended_action=ACTIONS[CONFIDENCE_INSUFFICIENT],
        )

    scores = [float(_item_value(item, "score", 0.0) or 0.0) for item in items]
    relevance_score = _clamp(best_score if best_score is not None else max(scores))
    rerank_values = [
        float(value)
        for value in (_item_value(item, "rerank_score") for item in items[:3])
        if value is not None
    ]
    reranker_mean = sum(rerank_values) / len(rerank_values) if rerank_values else None
    signals["reranker_mean"] = round(reranker_mean, 4) if reranker_mean is not None else None
    effective_relevance = (
        0.6 * relevance_score + 0.4 * _clamp(reranker_mean)
        if reranker_mean is not None
        else relevance_score
    )
    support_score = min(1.0, len(items) / 3.0)
    documents = {
        str(_item_value(item, "document_id") or _item_value(item, "source_file") or _item_value(item, "chunk_id") or index)
        for index, item in enumerate(items)
    }
    source_types = {str(_item_value(item, "source_type") or "material") for item in items}
    diversity = 0.7 * min(1.0, len(documents) / 3.0) + 0.3 * min(1.0, len(source_types) / 2.0)
    combined = " ".join(_item_text(item) for item in items)
    evidence_terms = _content_terms(combined)
    coverage = len(terms & evidence_terms) / len(terms) if terms else (0.5 if items else 0.0)
    contradictions = _contradiction_count(items, terms)
    signals.update(
        {
            "relevance": round(relevance_score, 4),
            "reranker_mean": round(reranker_mean, 4) if reranker_mean is not None else None,
            "supporting_sources": len(items),
            "support_score": round(support_score, 4),
            "distinct_documents": len(documents),
            "source_diversity": round(diversity, 4),
            "evidence_coverage": round(coverage, 4),
            "contradictions": contradictions,
        }
    )
    score = (
        0.50 * effective_relevance
        + 0.15 * support_score
        + 0.15 * diversity
        + 0.20 * coverage
    )
    if contradictions:
        score -= 0.15 * min(2, contradictions)
        reasons.append("possible_contradiction_between_sources")
    validation_failed = bool(validation) and (
        validation.get("citations_valid") is False
        or validation.get("consistency") is False
        or validation.get("task_consistency") is False
    )
    if validation_failed:
        score *= 0.5
    score = round(_clamp(score), 4)

    if score >= thresholds["high"]:
        level = CONFIDENCE_HIGH
    elif score >= thresholds["medium"]:
        level = CONFIDENCE_MEDIUM
    elif score >= thresholds["low"]:
        level = CONFIDENCE_LOW
    else:
        level = CONFIDENCE_INSUFFICIENT
        reasons.append("score_below_low_threshold")

    if status == "low_confidence" and level in {CONFIDENCE_HIGH, CONFIDENCE_MEDIUM}:
        level = CONFIDENCE_LOW
        reasons.append("retrieval_low_confidence_cap")
    if validation_failed and level in {CONFIDENCE_HIGH, CONFIDENCE_MEDIUM}:
        level = CONFIDENCE_LOW
        reasons.append("output_validation_cap")
    if not reasons:
        reasons.append("signals_support_answer")
    return ConfidenceAssessment(
        level=level,
        score=score,
        signals=signals,
        thresholds=thresholds,
        reasons=tuple(reasons),
        recommended_action=ACTIONS[level],
    )


__all__ = [
    "ACTIONS",
    "CONFIDENCE_HIGH",
    "CONFIDENCE_INSUFFICIENT",
    "CONFIDENCE_LOW",
    "CONFIDENCE_MEDIUM",
    "ConfidenceAssessment",
    "assess_confidence",
]

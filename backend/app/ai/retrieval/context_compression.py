"""Token-aware context compression with overlap deduplication and citation metadata preservation.

The functions here are pure: stored documents, chunks and payloads are never
modified. They operate on copies of selected candidate dictionaries and only
replace the ``context`` sent to the model.
"""

from __future__ import annotations

import re
from typing import Any

_WORD_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_SENTENCE_RE = re.compile(r"[^.!?\n؟۔]+[.!?\n؟۔]*", re.UNICODE)
_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "be", "of", "to", "in", "on", "at",
    "for", "and", "or", "with", "from", "by", "it", "this", "that", "as", "do", "does",
    "what", "how", "why", "when", "which", "who", "can", "could", "should", "would",
    "في", "من", "على", "الى", "إلى", "عن", "هذا", "هذه", "ذلك", "التي", "الذي", "ما", "كيف", "لماذا", "هل",
}


def estimate_tokens(text: str) -> int:
    """Deterministic, conservative token estimate without a tokenizer dependency."""
    if not text:
        return 0
    pieces = _WORD_RE.findall(text)
    if not pieces:
        return 1
    # Word pieces average roughly 1.3 model tokens for English and Arabic prose.
    return max(1, int(len(pieces) * 1.3 + 0.5))


def query_terms(query: str) -> set[str]:
    tokens = {token.casefold() for token in _TOKEN_RE.findall(query or "")}
    return {token for token in tokens if token not in _STOP and len(token) > 1}


def split_sentences(text: str) -> list[str]:
    sentences = [match.group(0).strip() for match in _SENTENCE_RE.finditer(text or "")]
    return [sentence for sentence in sentences if sentence]


def _normalised_tokens(text: str) -> list[str]:
    return [token.casefold() for token in _TOKEN_RE.findall(text or "")]


def _shingles(text: str, size: int = 3) -> set[tuple[str, ...]]:
    tokens = _normalised_tokens(text)
    if not tokens:
        return set()
    if len(tokens) <= size:
        return {tuple(tokens)}
    return {tuple(tokens[index : index + size]) for index in range(len(tokens) - size + 1)}


def overlap_containment(left: str, right: str) -> float:
    """Fraction of the smaller text's shingles that also occur in the other text."""
    left_set, right_set = _shingles(left), _shingles(right)
    if not left_set or not right_set:
        return 0.0
    smaller, larger = (left_set, right_set) if len(left_set) <= len(right_set) else (right_set, left_set)
    return len(smaller & larger) / len(smaller)


def _trim_words(text: str, max_tokens: int) -> str:
    pieces = text.split()
    if not pieces:
        return ""
    # Reverse-engineer a safe word budget from the token estimate.
    budget = max(1, int(max_tokens / 1.3))
    if len(pieces) <= budget:
        return text
    return " ".join(pieces[:budget])


def focused_excerpt(text: str, terms: set[str], max_tokens: int) -> str:
    """Keep the best matching sentence window with surrounding context."""
    if estimate_tokens(text) <= max_tokens:
        return text
    sentences = split_sentences(text)
    if len(sentences) <= 1:
        return _trim_words(text, max_tokens)
    scored: list[tuple[float, int]] = []
    for index, sentence in enumerate(sentences):
        tokens = _normalised_tokens(sentence)
        if not tokens:
            continue
        hits = sum(1 for token in tokens if token in terms)
        score = hits / (1.0 + len(tokens) ** 0.5)
        scored.append((score, index))
    ranked = sorted(scored, key=lambda item: (-item[0], item[1]))
    best_index = ranked[0][1] if ranked and ranked[0][0] > 0 else 0
    chosen = {best_index}
    used = estimate_tokens(sentences[best_index])
    left, right = best_index - 1, best_index + 1
    while True:
        added = False
        for candidate in (left, right):
            if 0 <= candidate < len(sentences) and candidate not in chosen:
                cost = estimate_tokens(sentences[candidate])
                if used + cost <= max_tokens:
                    chosen.add(candidate)
                    used += cost
                    added = True
                    if candidate == left:
                        left -= 1
                    else:
                        right += 1
        if not added:
            break
    excerpt = " ".join(sentences[index] for index in sorted(chosen)).strip()
    if not excerpt:
        excerpt = _trim_words(text, max_tokens)
    if len(chosen) == 1 and estimate_tokens(sentences[best_index]) > max_tokens:
        excerpt = _trim_words(sentences[best_index], max_tokens)
    if len(excerpt) > max_tokens * 12:
        excerpt = _trim_words(excerpt, max_tokens)
    return excerpt


def compress_context(
    candidates: list[dict[str, Any]],
    query: str,
    *,
    max_tokens: int = 2000,
    max_chars: int = 8000,
    top_k: int = 6,
    enabled: bool = True,
    dedupe_threshold: float = 0.8,
    min_chars: int = 80,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Select, deduplicate and compress candidate contexts within a budget.

    Each output entry is a shallow copy of its input dictionary, so source
    identifiers, locators, pages and transcript timestamps are preserved. Only
    ``context`` may be shortened.
    """
    max_tokens = max(16, int(max_tokens))
    max_chars = max(40, int(max_chars))
    top_k = max(1, int(top_k))
    slots = top_k
    terms = query_terms(query)
    kept: list[dict[str, Any]] = []
    selected_meta: list[dict[str, Any]] = []
    kept_signatures: list[str] = []
    used_tokens = used_chars = 0
    input_tokens = input_chars = 0
    deduped = compressed_items = 0
    fallback_used = False

    def fallback_from(source: dict[str, Any]) -> list[dict[str, Any]]:
        raw = str(source.get("context") or source.get("text") or "").strip()
        if not raw:
            return []
        excerpt = _trim_words(raw, max_tokens)
        while excerpt and estimate_tokens(excerpt) > max_tokens:
            words = excerpt.split()
            if not words:
                break
            drop = max(1, int((estimate_tokens(excerpt) - max_tokens) / 1.3) or 1)
            excerpt = " ".join(words[:-drop])
        if len(excerpt) > max_chars:
            excerpt = excerpt[:max_chars]
        entry = {**source, "context": excerpt}
        return [entry]

    for position, source in enumerate(candidates):
        if slots <= 0:
            break
        context = str(source.get("context") or source.get("text") or "").strip()
        if not context:
            continue
        original_tokens = estimate_tokens(context)
        input_tokens += original_tokens
        input_chars += len(context)
        if enabled and selected_meta and dedupe_threshold < 1.0:
            duplicate = False
            for kept_sig in kept_signatures:
                if overlap_containment(context, kept_sig) >= dedupe_threshold:
                    duplicate = True
                    break
            if duplicate:
                deduped += 1
                continue
        remaining_slots = max(1, min(slots, max(1, len(candidates) - position)))
        remaining_tokens = max_tokens - used_tokens
        remaining_chars = max_chars - used_chars
        if remaining_tokens <= 0 or remaining_chars <= 0:
            break
        if enabled:
            allowed_tokens = max(32, remaining_tokens // remaining_slots) if remaining_slots > 1 else remaining_tokens
            allowed_tokens = min(remaining_tokens, allowed_tokens)
            allowed_chars = (
                remaining_chars
                if remaining_slots == 1
                else max(min_chars, remaining_chars - min_chars * (remaining_slots - 1))
            )
            allowed_chars = min(remaining_chars, allowed_chars)
            if original_tokens <= allowed_tokens and len(context) <= allowed_chars:
                excerpt = context
                was_compressed = False
            else:
                excerpt = focused_excerpt(context, terms, allowed_tokens)
                if len(excerpt) > allowed_chars:
                    excerpt = _trim_words(excerpt, max(1, int(allowed_chars / 4)))
                    excerpt = excerpt[:allowed_chars].rstrip()
                was_compressed = True
                compressed_items += 1
            if not excerpt or (was_compressed and len(excerpt) < min_chars):
                continue
        else:
            if used_tokens + original_tokens <= remaining_tokens and used_chars + len(context) <= remaining_chars:
                excerpt = context
                was_compressed = False
            else:
                excerpt = _trim_words(context, remaining_tokens)
                if len(excerpt) > remaining_chars:
                    excerpt = excerpt[:remaining_chars].rstrip()
                was_compressed = True
                compressed_items += 1
            if not excerpt:
                continue
        token_cost = estimate_tokens(excerpt)
        kept.append({**source, "context": excerpt})
        kept_signatures.append(excerpt)
        selected_meta.append(
            {
                "chunk_id": source.get("chunk_id") or source.get("key"),
                "compressed": was_compressed,
                "original_tokens": original_tokens,
                "context_tokens": token_cost,
                "context_chars": len(excerpt),
            }
        )
        used_tokens += token_cost
        used_chars += len(excerpt)
        slots -= 1

    if not kept and candidates:
        kept = fallback_from(candidates[0])
        fallback_used = bool(kept)
        if kept:
            excerpt = kept[0]["context"]
            used_tokens = estimate_tokens(excerpt)
            used_chars = len(excerpt)
            input_tokens = estimate_tokens(str(candidates[0].get("context") or candidates[0].get("text") or ""))
            input_chars = len(str(candidates[0].get("context") or candidates[0].get("text") or ""))
            selected_meta.append(
                {
                    "chunk_id": candidates[0].get("chunk_id") or candidates[0].get("key"),
                    "compressed": True,
                    "original_tokens": input_tokens,
                    "context_tokens": used_tokens,
                    "context_chars": used_chars,
                }
            )

    stats: dict[str, Any] = {
        "enabled": bool(enabled),
        "input_candidates": len(candidates),
        "selected": len(kept),
        "deduped": deduped,
        "compressed_items": compressed_items,
        "input_tokens": input_tokens,
        "input_chars": input_chars,
        "output_tokens": used_tokens,
        "output_chars": used_chars,
        "token_budget": max_tokens,
        "char_budget": max_chars,
        "fallback_used": fallback_used,
        "items": selected_meta,
    }
    return kept, stats


__all__ = [
    "compress_context",
    "estimate_tokens",
    "focused_excerpt",
    "overlap_containment",
    "query_terms",
    "split_sentences",
]

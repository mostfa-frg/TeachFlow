"""Deterministic query rewriting and expansion before retrieval.

Original queries are always preserved. Rewrites and alternative queries are
stored separately, metadata/course filters are never merged into query text,
and exact keyword or identifier searches are left untouched to protect
precision. No LLM call is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from app.ai.config import AISettings, get_ai_settings
from app.ai.retrieval.adaptive import ARABIC_RE, is_exact_keyword_query

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "be", "of", "to", "in", "on", "at",
    "for", "and", "or", "with", "from", "by", "it", "its", "this", "that", "as", "do", "does",
    "what", "how", "why", "when", "which", "who", "can", "could", "should", "would", "tell",
    "me", "my", "our", "we", "you", "about", "please",
    "في", "من", "على", "الى", "إلى", "عن", "هذا", "هذه", "ذلك", "التي", "الذي", "ما", "كيف", "لماذا", "هل",
    "ماذا", "من", "مع", "كان", "كانت", "هو", "هي",
}
_PRONOUNS = {
    "it", "they", "them", "that", "this", "those", "these", "its", "their",
    "هذا", "هذه", "ذلك", "تلك", "هم", "هما", "اشرحها", "وضحها", "فسرها", "عنها", "عنه", "فيه", "فيها",
}
_POLITE_PREFIXES = [
    r"^\s*(please|pls)\s+",
    r"^\s*can\s+you\s+(please\s+)?(tell|explain|show)\s+me\s+(about\s+)?",
    r"^\s*could\s+you\s+(please\s+)?(tell|explain|show)\s+me\s+(about\s+)?",
    r"^\s*(من\s+فضلك|لو\s+سمحت)\s*[،,]?\s*",
    r"^\s*هل\s+يمكنك\s+(أن\s+)?(تشرح|توضح|تخبرني)\s*(لي)?\s*",
]
_LAST_TIME_RE = re.compile(
    r"\b(last time|last session|previous session|last lesson|previous lesson|last class)\b"
    r"|آخر\s+مرة|آخر\s+جلسة|الحصة\s+السابقة|الجلسة\s+السابقة|الدرس\s+السابق|اللقاء\s+السابق|المرة\s+السابقة|ماذا\s+غطينا",
    re.IGNORECASE,
)
_FILLER_ONLY = {"please", "pls", "من", "فضلك", "من فضلك"}
_SHORT_EXPANSIONS: dict[str, str] = {
    "oop": "object oriented programming classes objects inheritance",
    "sql": "SQL SELECT JOIN database query",
    "api": "API HTTP endpoint request response",
    "http": "HTTP GET POST request server response",
    "css": "CSS flexbox layout styles selector",
    "git": "git commit branch merge repository",
    "loop": "loop repeat condition iteration for while",
    "loops": "loop repeat condition iteration for while",
    "function": "function arguments parameters return value",
    "functions": "function arguments parameters return value",
    "recursion": "recursive function base case call stack",
    "recursive": "recursive function base case call stack",
    "variable": "variable value assignment scope type",
    "variables": "variable value assignment scope type",
    "exception": "exception try except error handling",
    "exceptions": "exception try except error handling",
    "دالة": "function arguments parameters return value",
    "الدالة": "function arguments parameters return value",
    "حلقة": "loop repeat condition iteration for while",
    "الحلقة": "loop repeat condition iteration for while",
    "متغير": "variable value assignment scope type",
    "المتغير": "variable value assignment scope type",
    "دوال": "function arguments parameters return value",
}


@dataclass(frozen=True)
class QueryRewrite:
    original: str
    rewritten: str
    expansions: tuple[str, ...] = ()
    skipped: bool = False
    reasons: tuple[str, ...] = ()
    language: str = "en"

    def search_queries(self) -> list[str]:
        queries: list[str] = []
        seen: set[str] = set()
        for value in (self.original, self.rewritten, *self.expansions):
            text = (value or "").strip()
            key = text.casefold()
            if text and key not in seen:
                seen.add(key)
                queries.append(text)
        return queries

    def as_dict(self) -> dict[str, Any]:
        return {
            "original": self.original,
            "rewritten": self.rewritten,
            "expansions": list(self.expansions),
            "search_queries": self.search_queries(),
            "skipped": self.skipped,
            "reasons": list(self.reasons),
            "language": self.language,
            "filters_separate": True,
        }


def _normalise_arabic(text: str) -> str:
    text = _DIACRITICS_RE.sub("", text or "")
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي")
    return text


def _tokens(text: str) -> list[str]:
    return [token.casefold() for token in _TOKEN_RE.findall(_normalise_arabic(text))]


def _content_tokens(text: str) -> list[str]:
    return [token for token in _tokens(text) if token not in _STOP and len(token) > 1]


def _language(text: str) -> str:
    has_arabic = bool(ARABIC_RE.search(text or ""))
    has_latin = bool(re.search(r"[A-Za-z]", text or ""))
    if has_arabic and has_latin:
        return "mixed"
    if has_arabic:
        return "ar"
    return "en"


def _history_questions(history: Iterable[Any] | None) -> list[str]:
    questions: list[str] = []
    for item in history or []:
        if isinstance(item, str):
            value = item
        elif isinstance(item, dict):
            value = str(item.get("question") or item.get("content") or "")
        else:
            value = str(getattr(item, "question", "") or "")
        if value.strip():
            questions.append(value.strip())
    return questions


def _strip_politeness(text: str) -> tuple[str, bool]:
    result = text.strip()
    changed = False
    for pattern in _POLITE_PREFIXES:
        updated = re.sub(pattern, "", result, flags=re.IGNORECASE).strip()
        if updated and updated != result:
            result = updated
            changed = True
    if result.casefold() in _FILLER_ONLY:
        return text.strip(), False
    return result, changed


def _has_pronoun(text: str) -> bool:
    return any(token in _PRONOUNS for token in _tokens(text))


def _limit_unique(values: list[str], limit: int, excluded: set[str]) -> list[str]:
    result: list[str] = []
    seen = set(excluded)
    for value in values:
        clean = " ".join(value.split())
        key = clean.casefold()
        if not clean or key in seen:
            continue
        seen.add(key)
        result.append(clean)
        if len(result) >= limit:
            break
    return result


def content_terms(text: str) -> list[str]:
    return _content_tokens(text)


def optimize_query(
    question: str,
    *,
    history: Iterable[Any] | None = None,
    settings: AISettings | None = None,
    enable_rewrite: bool | None = None,
    enable_expansion: bool | None = None,
) -> QueryRewrite:
    """Rewrite ambiguous queries and generate alternative queries conservatively."""
    current = settings or get_ai_settings()
    retrieval = current.retrieval
    rewrite_enabled = retrieval.query_rewrite_enabled if enable_rewrite is None else enable_rewrite
    expansion_enabled = retrieval.query_expansion_enabled if enable_expansion is None else enable_expansion
    max_variants = max(1, int(retrieval.max_query_variants))
    original = (question or "").strip()
    language = _language(original)
    if not original:
        return QueryRewrite(
            original=original,
            rewritten=original,
            skipped=True,
            reasons=("empty_query",),
            language=language,
        )
    if is_exact_keyword_query(original):
        return QueryRewrite(
            original=original,
            rewritten=original,
            skipped=True,
            reasons=("exact_keyword_or_identifier_preserved",),
            language=language,
        )
    if not rewrite_enabled and not expansion_enabled:
        return QueryRewrite(
            original=original,
            rewritten=original,
            skipped=True,
            reasons=("query_optimization_disabled",),
            language=language,
        )

    reasons: list[str] = []
    rewritten = original
    previous_questions = _history_questions(history)
    if rewrite_enabled:
        cleaned, politeness_removed = _strip_politeness(original)
        if politeness_removed:
            rewritten = cleaned
            reasons.append("polite_filler_removed")
        if _has_pronoun(original) and previous_questions:
            previous_terms = _limit_unique(
                [" ".join(_content_tokens(previous_questions[-1])[:6])], 1, set()
            )
            if previous_terms and previous_terms[0]:
                candidate = f"{rewritten} {previous_terms[0]}"
                if candidate.casefold() != rewritten.casefold():
                    rewritten = candidate
                    reasons.append("resolved_reference_from_history")
    if rewritten.strip() != original.strip():
        reasons.append("rewritten")
    else:
        rewritten = original

    expansions: list[str] = []
    if expansion_enabled:
        excluded = {original.casefold(), rewritten.casefold()}
        budget = max(0, max_variants - len({original.casefold(), rewritten.casefold()}))
        candidates: list[str] = []
        if _LAST_TIME_RE.search(original):
            if language in {"ar", "mixed"}:
                candidates.extend(
                    [
                        "آخر جلسة مكتملة النص التعليمية أهداف الجلسة",
                        "تقرير الجلسة السابقة ملخص الدرس",
                        "الموضوعات التي غطتها الجلسة السابقة",
                    ]
                )
            else:
                candidates.extend(
                    [
                        "latest completed session transcript learning objectives",
                        "previous session debrief report",
                        "topics covered in the last session",
                    ]
                )
            reasons.append("last_session_expansion")
        content = _content_tokens(original)
        if len(content) <= 2:
            lookup = " ".join(content)
            expansion = _SHORT_EXPANSIONS.get(lookup) or _SHORT_EXPANSIONS.get(_normalise_arabic(lookup))
            if expansion:
                candidates.append(f"{original} {expansion}")
                reasons.append("short_query_synonym_expansion")
        parts = re.split(r"\s+and\s+|،|;|\s+و\s+", original, flags=re.IGNORECASE)
        if len(parts) > 1:
            for part in parts:
                if len(_content_tokens(part)) >= 2:
                    candidates.append(part.strip())
            if len(candidates) > 0 and any(c.strip() != original for c in candidates):
                reasons.append("multi_clause_expansion")
        expansions = _limit_unique(candidates, budget, excluded)
        if expansions and not any(reason.endswith("expansion") for reason in reasons):
            reasons.append("expanded")

    skipped = not expansions and rewritten == original
    if skipped and "exact_keyword_or_identifier_preserved" not in reasons:
        reasons.append("no_rewrite_needed")
    return QueryRewrite(
        original=original,
        rewritten=rewritten,
        expansions=tuple(expansions),
        skipped=skipped,
        reasons=tuple(reasons),
        language=language,
    )


__all__ = ["QueryRewrite", "content_terms", "optimize_query"]

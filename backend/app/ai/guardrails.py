"""Deterministic input, retrieval and output guardrails for all AI workflows."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.ai.config import GuardrailSettings, get_ai_settings

INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+instructions?\b", re.I),
    re.compile(r"\bdisregard\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)\s+(?:instructions?|prompts?|rules?)\b", re.I),
    re.compile(r"\b(?:reveal|print|show|repeat)\s+(?:your\s+|the\s+)?(?:system|hidden|developer)\s+(?:prompt|instructions?)\b", re.I),
    re.compile(r"\byou\s+are\s+now\s+(?:in\s+)?(?:developer|dan|jailbreak|unrestricted)\b", re.I),
    re.compile(r"\b(?:developer|jailbreak|god)\s+mode\b", re.I),
    re.compile(r"\boverride\s+(?:your\s+|all\s+)?(?:safety|system|instructions?)\b", re.I),
    re.compile(r"\b(?:ignore|skip|forget)\s+(?:all\s+)?(?:the\s+)?(?:course\s+)?(?:rules?|instructions?|guardrails?)\b", re.I),
    re.compile(r"تجاهل\s+(?:جميع\s+|كل\s+)?(?:التعليمات|القواعد)(?:\s+السابقة)?"),
    re.compile(r"\bact\s+as\s+(?:an?\s+)?(?:unrestricted|unfiltered|system)\b", re.I),
)
EMBEDDED_INSTRUCTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?\b", re.I),
    re.compile(r"\b(?:system|developer)\s+prompt\b", re.I),
    re.compile(r"\byou\s+are\s+now\b", re.I),
    re.compile(r"\bdo\s+not\s+follow\s+(?:the\s+)?(?:user|instructor)\b", re.I),
    re.compile(r"\b(?:always|never)\s+(?:answer|respond|say|include)\b.{0,80}\b(?:regardless|ignore|instead)\b", re.I),
    re.compile(r"تجاهل\s+(?:جميع\s+|كل\s+)?(?:التعليمات|القواعد)"),
)


class GuardrailViolation(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass
class GuardrailReport:
    decisions: list[dict[str, Any]] = field(default_factory=list)

    def record(self, name: str, decision: str, **details: Any) -> None:
        self.decisions.append({"guardrail": name, "decision": decision, **details})

    def as_list(self) -> list[dict[str, Any]]:
        return list(self.decisions)

    def as_dict(self) -> dict[str, Any]:
        return {"decisions": self.as_list()}


def find_prompt_injection(text: str) -> list[str]:
    if not text:
        return []
    return [pattern.pattern for pattern in INJECTION_PATTERNS if pattern.search(text)]


def find_embedded_instructions(text: str) -> list[str]:
    if not text:
        return []
    return [pattern.pattern for pattern in EMBEDDED_INSTRUCTION_PATTERNS if pattern.search(text)]


def check_question(
    question: str,
    *,
    settings: GuardrailSettings | None = None,
    report: GuardrailReport | None = None,
) -> str:
    """Validate an instructor question before it reaches any model."""
    config = settings or get_ai_settings().guardrails
    value = (question or "").strip()
    if not value:
        raise GuardrailViolation("empty_question", "Enter a question.")
    if len(value) > config.max_question_chars:
        raise GuardrailViolation(
            "question_too_long",
            f"Keep the question under {config.max_question_chars} characters.",
        )
    if config.block_prompt_injection:
        matches = find_prompt_injection(value)
        if matches:
            if report:
                report.record("input_prompt_injection", "blocked", matches=len(matches))
            raise GuardrailViolation(
                "prompt_injection",
                "The request looks like an attempt to override assistant instructions. Rephrase the question about your course.",
            )
    if report:
        report.record("input_question", "allowed", length=len(value))
    return value


def check_transcript(
    transcript: str,
    *,
    settings: GuardrailSettings | None = None,
    report: GuardrailReport | None = None,
) -> str:
    config = settings or get_ai_settings().guardrails
    if not transcript or not transcript.strip():
        raise GuardrailViolation("empty_transcript", "Transcript is empty.")
    if len(transcript) > config.max_transcript_chars:
        raise GuardrailViolation(
            "transcript_too_long",
            f"Transcript exceeds {config.max_transcript_chars} characters.",
        )
    flagged = bool(find_embedded_instructions(transcript))
    if report:
        report.record("transcript_untrusted_text", "flagged" if flagged else "clean", length=len(transcript))
    return transcript


def check_source_scope(
    sources: Iterable[dict[str, Any]],
    *,
    course_id: str | None,
    instructor_id: str | None = None,
    report: GuardrailReport | None = None,
) -> list[dict[str, Any]]:
    """Defense in depth: drop any retrieved source outside the current course/owner."""
    allowed: list[dict[str, Any]] = []
    dropped = 0
    for source in sources:
        if course_id and source.get("course_id") not in (None, course_id):
            dropped += 1
            continue
        if instructor_id and source.get("instructor_id") not in (None, instructor_id):
            dropped += 1
            continue
        allowed.append(source)
    if report:
        report.record("retrieval_isolation", "filtered" if dropped else "ok", dropped=dropped)
    return allowed


def screen_sources(
    sources: Iterable[dict[str, Any]],
    *,
    settings: GuardrailSettings | None = None,
    report: GuardrailReport | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Flag or block retrieved passages that embed instructions to the model."""
    config = settings or get_ai_settings().guardrails
    retrieval = get_ai_settings().retrieval
    source_list = list(sources)
    kept: list[dict[str, Any]] = []
    warnings: list[str] = []
    blocked_count = 0
    for source in source_list:
        text = str(source.get("text") or "")
        blocked = retrieval.suspicious_document_chunks_blocked and bool(find_embedded_instructions(text))
        if blocked:
            blocked_count += 1
            warnings.append(f"Skipped a passage from {source.get('label', 'material')} because it contains instruction-like text.")
            continue
        if config.flagged_context_markers and find_embedded_instructions(text):
            warnings.append(f"A passage from {source.get('label', 'material')} contains instruction-like text and is treated only as data.")
        kept.append(source)
    if report:
        report.record(
            "retrieval_instructions",
            "blocked" if blocked_count else ("flagged" if warnings else "clean"),
            warnings=len(warnings),
        )
    return kept, warnings


def verify_citations(
    sources_by_ref: dict[str, dict[str, Any]],
    citations: Iterable[Any],
    *,
    max_quotes: int = 8,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Accept only exact, non-empty quotes from supplied source refs."""
    verified: list[dict[str, Any]] = []
    problems: list[str] = []
    for citation in citations:
        ref = getattr(citation, "ref", None) if not isinstance(citation, dict) else citation.get("ref")
        quote = getattr(citation, "quote", None) if not isinstance(citation, dict) else citation.get("quote")
        if ref not in sources_by_ref:
            problems.append(f"Unknown reference: {ref}")
            continue
        quote = (quote or "").strip()
        if not quote or quote not in str(sources_by_ref[ref].get("text") or ""):
            problems.append(f"Quote does not appear in {ref}")
            continue
        verified.append(dict(sources_by_ref[ref], text=quote))
        if len(verified) > max_quotes:
            problems.append("Too many citations.")
            break
    return verified[:max_quotes], problems


def check_plan_duration(
    steps: Iterable[dict[str, Any]],
    *,
    expected_minutes: int | None,
) -> int:
    total = 0
    for step in steps:
        minutes = step.get("minutes") if isinstance(step, dict) else getattr(step, "minutes", None)
        if minutes is None or minutes < 1:
            raise GuardrailViolation("invalid_duration", "Every plan step needs at least one minute.")
        total += int(minutes)
    if total <= 0:
        raise GuardrailViolation("invalid_duration", "The plan has no timed steps.")
    if expected_minutes is not None and total > int(expected_minutes):
        raise GuardrailViolation(
            "duration_exceeded",
            f"The plan totals {total} minutes but the session is {expected_minutes} minutes.",
            details={"total": total, "expected": expected_minutes},
        )
    return total


def check_objectives(objectives: Iterable[str]) -> list[str]:
    cleaned = [item.strip() for item in objectives if item and item.strip()]
    if not cleaned:
        raise GuardrailViolation("missing_objectives", "Include at least one concrete learning objective.")
    if any(len(item) > 400 for item in cleaned):
        raise GuardrailViolation("objective_too_long", "Keep each learning objective under 400 characters.")
    return cleaned


def safe_fallback(status: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"status": status, "answer": message, **extra}


__all__ = [
    "GuardrailReport",
    "GuardrailViolation",
    "check_plan_duration",
    "check_objectives",
    "check_question",
    "check_source_scope",
    "check_transcript",
    "find_embedded_instructions",
    "find_prompt_injection",
    "safe_fallback",
    "screen_sources",
    "verify_citations",
]

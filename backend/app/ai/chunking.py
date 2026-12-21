"""Configurable chunking: structure aware, semantic, fixed and transcript with parent context."""

import logging
import math
import re
from dataclasses import dataclass, replace
from typing import Any, Iterable, Iterator

from app.ai.config import ChunkingSettings, get_ai_settings

logger = logging.getLogger("teachflow.ai")

CODE_TYPES = {".py", ".js", ".ts", ".java", ".json"}


# -- legacy algorithms (kept byte-for-byte compatible with existing locators) --
def passage_spans(body, size, fences=(), overlap=None):
    start = 0
    base_overlap = min(200, size // 4) if overlap is None else min(max(0, int(overlap)), size // 4)
    while start < len(body):
        end = min(start + size, len(body))
        if end < len(body):
            window = body[start:end]
            for pattern in (r"\n\s*\n", r"[.!?؟]\s+", r"\n"):
                breaks = [m.end() for m in re.finditer(pattern, window) if m.end() >= size // 2]
                if breaks:
                    end = start + breaks[-1]
                    break
            for left, right in fences:
                if left < end < right:
                    end = left if left > start + base_overlap else right
                    break
        if body[start:end].strip():
            yield start, end
        if end == len(body):
            break
        following = max(start + 1, end - base_overlap)
        start = next((right for left, right in fences if left < following < right), following)


def markdown_sections(body):
    heading, start, offset = "Document", 0, 0
    fence, fences = None, []
    for line in body.splitlines(keepends=True):
        marker = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fences.append((opened - start, offset + len(line) - start))
                fence = None
        elif marker:
            fence, opened = marker[1], offset
        elif line.startswith("#"):
            yield heading, start, offset, fences
            heading, start, fences = line.strip("# \r\n")[:120] or "Document", offset, []
        offset += len(line)
    if fence:
        fences.append((opened - start, len(body) - start))
    yield heading, start, len(body), fences


def legacy_document_chunks(text, extension, size=1600):
    if extension == ".md":
        for heading, offset, limit, fences in markdown_sections(text):
            for a, b in passage_spans(text[offset:limit], size, fences):
                first = text.count("\n", 0, offset + a) + 1
                last = text.count("\n", 0, offset + b - 1) + 1
                yield f"{heading}, lines {first}–{last}", text[offset + a:offset + b]
    else:
        for page, body in enumerate(text.split("\f") if extension == ".pdf" else [text], 1):
            for a, b in passage_spans(body, size):
                prefix = f"Page {page}, chars" if extension == ".pdf" else "Chars"
                yield f"{prefix} {a}–{b}", body[a:b]


# -- chunk model ---------------------------------------------------------------
@dataclass(frozen=True)
class ChunkDraft:
    index: int
    locator: str
    text: str
    section_title: str | None = None
    page_number: int | None = None
    content_type: str = "prose"
    parent_key: str | None = None
    parent_text: str | None = None
    speaker: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    char_start: int | None = None
    char_end: int | None = None

    def metadata(self) -> dict[str, Any]:
        return {
            "section_title": self.section_title,
            "page_number": self.page_number,
            "parent_key": self.parent_key,
            "parent_text": self.parent_text,
            "content_type": self.content_type,
            "speaker": self.speaker,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
        }


def _content_type(text: str, extension: str) -> str:
    if extension in CODE_TYPES:
        return "code"
    stripped = (text or "").lstrip()
    if stripped.startswith("```") and stripped.count("```") >= 2:
        return "code"
    return "prose"


def _reindex(drafts: list[ChunkDraft]) -> list[ChunkDraft]:
    return [replace(draft, index=index) for index, draft in enumerate(drafts)]


def _fixed_spans(body: str, size: int, overlap: int, fences=()) -> Iterator[tuple[int, int]]:
    size = max(1, int(size))
    overlap = min(max(0, int(overlap)), max(0, size - 1))
    start = 0
    while start < len(body):
        end = min(start + size, len(body))
        for left, right in fences:
            if left < end < right:
                end = left if left > start + overlap else min(right, len(body))
                break
        if end <= start:
            end = min(start + size, len(body))
        if body[start:end].strip():
            yield start, end
        if end >= len(body):
            break
        following = max(start + 1, end - overlap)
        start = next((right for left, right in fences if left < following < right), following)


_SENTENCE_BREAK = re.compile(r"(?<=[.!?؟۔。])\s+|\n{2,}")


def _sentence_spans(body: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    position = 0
    for match in _SENTENCE_BREAK.finditer(body):
        end = match.start()
        if body[position:end].strip():
            spans.append((position, end))
        position = match.end()
    if body[position:].strip():
        spans.append((position, len(body)))
    return spans


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm <= 0 or right_norm <= 0:
        return 0.0
    return dot / (left_norm * right_norm)


def _semantic_spans(body: str, config: ChunkingSettings) -> list[tuple[int, int]]:
    spans = _sentence_spans(body)
    if len(spans) <= 1:
        return spans
    from app.ai.embeddings import get_embedding_service

    texts = [body[a:b][: config.max_chunk_size] for a, b in spans]
    vectors = get_embedding_service().embed(texts)
    if len(vectors) != len(spans):
        raise RuntimeError("Embedding count mismatch during semantic chunking.")
    groups: list[list[tuple[int, int]]] = []
    current = [spans[0]]
    current_length = spans[0][1] - spans[0][0]
    for index in range(1, len(spans)):
        similarity = _cosine(vectors[index - 1], vectors[index])
        span_length = spans[index][1] - spans[index][0]
        if similarity < config.semantic_threshold or current_length + span_length > config.chunk_size:
            groups.append(current)
            current = [spans[index]]
            current_length = span_length
        else:
            current.append(spans[index])
            current_length += span_length
    groups.append(current)
    merged: list[list[tuple[int, int]]] = []
    for group in groups:
        group_length = group[-1][1] - group[0][0]
        if merged:
            previous_length = merged[-1][-1][1] - merged[-1][0][0]
            if (
                (previous_length < config.min_chunk_size or group_length < config.min_chunk_size)
                and previous_length + group_length <= config.chunk_size
            ):
                merged[-1] = merged[-1] + group
                continue
        merged.append(group)
    result: list[tuple[int, int]] = []
    for group in merged:
        start, end = group[0][0], group[-1][1]
        if end - start > config.max_chunk_size:
            for a, b in _fixed_spans(body[start:end], config.chunk_size, config.chunk_overlap):
                result.append((start + a, start + b))
        else:
            result.append((start, end))
    return result


def _spans_for(body: str, strategy: str, size: int, overlap: int, fences, config: ChunkingSettings):
    if strategy == "fixed":
        return list(_fixed_spans(body, size, overlap, fences))
    if strategy == "semantic":
        return _semantic_spans(body, config)
    if strategy == "structure":
        return list(passage_spans(body, size, fences, overlap=overlap))
    return list(passage_spans(body, size, fences, overlap=overlap))


def _with_grouped_parents(drafts: list[ChunkDraft], body: str, parent_limit: int) -> list[ChunkDraft]:
    if not drafts:
        return drafts
    groups: list[list[ChunkDraft]] = []
    current: list[ChunkDraft] = []
    group_start: int | None = None
    for draft in drafts:
        start = draft.char_start if draft.char_start is not None else 0
        end = draft.char_end if draft.char_end is not None else start + len(draft.text)
        if current and group_start is not None and end - group_start > parent_limit:
            groups.append(current)
            current = []
            group_start = None
        if group_start is None:
            group_start = start
        current.append(draft)
    if current:
        groups.append(current)
    result: list[ChunkDraft] = []
    for group_index, group in enumerate(groups):
        starts = [d.char_start for d in group if d.char_start is not None]
        ends = [d.char_end for d in group if d.char_end is not None]
        if starts and ends and body:
            parent_text = body[min(starts):max(ends)][:parent_limit]
        else:
            parent_text = "\n".join(d.text for d in group)[:parent_limit]
        for draft in group:
            result.append(replace(draft, parent_key=f"grp{group_index}", parent_text=parent_text))
    return result


def _chunks_structure(text: str, extension: str, config: ChunkingSettings, strategy: str) -> list[ChunkDraft]:
    size = max(1, int(config.chunk_size))
    if strategy == "fixed":
        overlap = min(max(0, int(config.chunk_overlap)), max(0, size - 1))
    else:
        overlap = min(max(0, int(config.chunk_overlap)), size // 4)
    parent_limit = max(1, int(config.parent_context_chars))
    use_parent = bool(config.parent_child_retrieval)
    drafts: list[ChunkDraft] = []
    if extension == ".md":
        for section_index, (heading, offset, limit, fences) in enumerate(markdown_sections(text)):
            body = text[offset:limit]
            if not body.strip():
                continue
            spans = _spans_for(body, strategy, size, overlap, fences, config)
            parent_text = body[:parent_limit] if use_parent else None
            parent_key = f"sec{section_index}" if use_parent else None
            for a, b in spans:
                part = body[a:b]
                if not part.strip():
                    continue
                first = text.count("\n", 0, offset + a) + 1
                last = text.count("\n", 0, offset + b - 1) + 1
                drafts.append(
                    ChunkDraft(
                        index=len(drafts),
                        locator=f"{heading}, lines {first}–{last}",
                        text=part,
                        section_title=heading,
                        content_type=_content_type(part, extension),
                        parent_key=parent_key,
                        parent_text=parent_text,
                        char_start=offset + a,
                        char_end=offset + b,
                    )
                )
    elif extension == ".pdf":
        cursor = 0
        for page, body in enumerate(text.split("\f"), 1):
            spans = _spans_for(body, strategy, size, overlap, (), config)
            parent_text = body[:parent_limit] if use_parent else None
            parent_key = f"page{page}" if use_parent else None
            for a, b in spans:
                part = body[a:b]
                if not part.strip():
                    continue
                drafts.append(
                    ChunkDraft(
                        index=len(drafts),
                        locator=f"Page {page}, chars {a}–{b}",
                        text=part,
                        page_number=page,
                        content_type=_content_type(part, extension),
                        parent_key=parent_key,
                        parent_text=parent_text,
                        char_start=cursor + a,
                        char_end=cursor + b,
                    )
                )
            cursor += len(body) + 1
    else:
        spans = _spans_for(text, strategy, size, overlap, (), config)
        for a, b in spans:
            part = text[a:b]
            if not part.strip():
                continue
            drafts.append(
                ChunkDraft(
                    index=len(drafts),
                    locator=f"Chars {a}–{b}",
                    text=part,
                    content_type=_content_type(part, extension),
                    char_start=a,
                    char_end=b,
                )
            )
        if use_parent:
            drafts = _with_grouped_parents(drafts, text, parent_limit)
    return _reindex(drafts)


# -- transcript chunking -------------------------------------------------------
@dataclass(frozen=True)
class TranscriptCue:
    start_ms: int | None
    end_ms: int | None
    speaker: str | None
    text: str
    char_start: int | None = None
    char_end: int | None = None


_ARROW = re.compile(
    r"^\s*(?P<start>\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})\s*-->\s*(?P<end>\d{1,2}:\d{2}(?::\d{2})?[.,]\d{1,3})"
)
_LINE_TS = re.compile(r"^\s*\[?(?P<ts>\d{1,2}:\d{2}(?::\d{2})?)\]?\s*(?:[-–]\s*)?")
_SPEAKER = re.compile(r"^(?P<speaker>[A-Za-z\u0600-\u06FF][\w\u0600-\u06FF .'\-]{0,38}?)\s*:\s*(?P<text>.+)$")
_VTT_VOICE = re.compile(r"<v(?:\.[^\s>]+)?\s+([^>]+)>")
_TAG = re.compile(r"<[^>]+>")


def parse_timestamp_ms(value: str) -> int | None:
    match = re.fullmatch(r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?", (value or "").strip())
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    fraction = (match.group(4) or "0").ljust(3, "0")[:3]
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + int(fraction)


def format_timestamp(ms: int) -> str:
    hours, remainder = divmod(max(0, int(ms)), 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds = remainder // 1000
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _split_speaker(text: str) -> tuple[str | None, str]:
    match = _SPEAKER.match(text)
    if match and not match.group("speaker").lower().startswith(("http", "https")):
        return match.group("speaker").strip(), match.group("text").strip()
    return None, text


def parse_transcript(text: str) -> list[TranscriptCue]:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[tuple[str, int, int]] = []
    cursor = 0
    for raw in normalized.splitlines(keepends=True):
        stripped_newline = raw.rstrip("\r\n")
        lines.append((stripped_newline, cursor, cursor + len(stripped_newline)))
        cursor += len(raw)
    cues: list[TranscriptCue] = []
    index = 0
    if any(_ARROW.match(line[0]) for line in lines):
        while index < len(lines):
            matched = _ARROW.match(lines[index][0])
            if not matched:
                index += 1
                continue
            start_ms = parse_timestamp_ms(matched.group("start"))
            end_ms = parse_timestamp_ms(matched.group("end"))
            index += 1
            block: list[tuple[str, int, int]] = []
            while index < len(lines):
                line, start_offset, end_offset = lines[index]
                if not line.strip():
                    break
                if _ARROW.match(line):
                    break
                if line.strip().isdigit() and index + 1 < len(lines) and _ARROW.match(lines[index + 1][0]):
                    break
                block.append((line.strip(), start_offset, end_offset))
                index += 1
            if not block:
                continue
            joined = " ".join(part for part, _, _ in block)
            speaker = None
            voice = _VTT_VOICE.search(joined)
            if voice:
                speaker = voice.group(1).strip()
                joined = _VTT_VOICE.sub("", joined)
            joined = _TAG.sub("", joined).strip()
            prefix_speaker, body = _split_speaker(joined)
            if speaker is None:
                speaker = prefix_speaker
            if body:
                cues.append(
                    TranscriptCue(
                        start_ms=start_ms,
                        end_ms=end_ms,
                        speaker=speaker,
                        text=body,
                        char_start=block[0][1],
                        char_end=block[-1][2],
                    )
                )
        if cues:
            return cues
    for line, start_offset, end_offset in lines:
        stripped = line.strip()
        if not stripped or stripped.upper() in {"WEBVTT", "NOTE"}:
            continue
        timestamp = None
        ts_match = _LINE_TS.match(stripped)
        if ts_match:
            timestamp = parse_timestamp_ms(ts_match.group("ts"))
            if timestamp is not None:
                stripped = stripped[ts_match.end():].strip()
        if not stripped:
            continue
        speaker, body = _split_speaker(stripped)
        cues.append(
            TranscriptCue(
                start_ms=timestamp,
                end_ms=None,
                speaker=speaker,
                text=body,
                char_start=start_offset,
                char_end=end_offset,
            )
        )
    for idx, cue in enumerate(cues):
        if cue.start_ms is not None and cue.end_ms is None:
            following = cues[idx + 1].start_ms if idx + 1 < len(cues) else None
            end_ms = following if following is not None and following > cue.start_ms else cue.start_ms
            cues[idx] = replace(cue, end_ms=end_ms)
    return cues


def chunk_transcript(text: str, config: ChunkingSettings | None = None) -> list[ChunkDraft]:
    config = config or get_ai_settings().chunking
    cues = parse_transcript(text)
    if not cues:
        return []
    limit = max(1, min(int(config.chunk_size), int(config.max_chunk_size)))
    groups: list[list[TranscriptCue]] = []
    current: list[TranscriptCue] = []
    current_length = 0
    for cue in cues:
        piece_length = len(cue.text) + (len(cue.speaker) + 2 if cue.speaker else 0) + 1
        if current and current_length + piece_length > limit:
            groups.append(current)
            current = []
            current_length = 0
        current.append(cue)
        current_length += piece_length
    if current:
        groups.append(current)
    parent_limit = max(1, int(config.parent_context_chars))
    use_parent = bool(config.parent_child_retrieval)
    drafts: list[ChunkDraft] = []
    for group_index, group in enumerate(groups):
        lines = []
        for cue in group:
            lines.append(f"{cue.speaker}: {cue.text}" if cue.speaker else cue.text)
        part = "\n".join(lines)
        starts = [c.start_ms for c in group if c.start_ms is not None]
        ends = [c.end_ms for c in group if c.end_ms is not None]
        start_ms = min(starts) if starts else None
        end_ms = max(ends) if ends else start_ms
        speakers = [c.speaker for c in group if c.speaker]
        speaker = speakers[0] if speakers and len(set(speakers)) == 1 else None
        char_start = group[0].char_start
        char_end = group[-1].char_end
        if start_ms is not None:
            locator = f"Time {format_timestamp(start_ms)}–{format_timestamp(end_ms or start_ms)}"
        elif char_start is not None and char_end is not None:
            locator = f"Chars {char_start}–{char_end}"
        else:
            locator = f"Chars 0–{len(text)}"
        drafts.append(
            ChunkDraft(
                index=group_index,
                locator=locator,
                text=part,
                content_type="transcript",
                speaker=speaker,
                start_ms=start_ms,
                end_ms=end_ms,
                char_start=char_start,
                char_end=char_end,
            )
        )
    if use_parent and drafts:
        grouped: list[ChunkDraft] = []
        current_group: list[ChunkDraft] = []
        group_length = 0
        group_number = 0
        for draft in drafts:
            size = len(draft.text) + 1
            if current_group and group_length + size > parent_limit:
                parent_text = "\n".join(d.text for d in current_group)[:parent_limit]
                for item in current_group:
                    grouped.append(replace(item, parent_key=f"turn{group_number}", parent_text=parent_text))
                group_number += 1
                current_group = []
                group_length = 0
            current_group.append(draft)
            group_length += size
        if current_group:
            parent_text = "\n".join(d.text for d in current_group)[:parent_limit]
            for item in current_group:
                grouped.append(replace(item, parent_key=f"turn{group_number}", parent_text=parent_text))
        drafts = grouped
    return _reindex(drafts)


# -- public API ----------------------------------------------------------------
def chunk_document(
    text: str,
    extension: str = ".txt",
    config: ChunkingSettings | None = None,
    strategy: str | None = None,
) -> list[ChunkDraft]:
    config = config or get_ai_settings().chunking
    ext = (extension or ".txt").lower()
    chosen = (strategy or config.strategy or "structure").lower()
    if chosen in {"auto", "default"}:
        chosen = "structure"
    if chosen == "transcript" or ext in {".srt", ".vtt"}:
        drafts = chunk_transcript(text, config)
        if drafts:
            return drafts
        if chosen == "transcript":
            chosen = "structure"
    if chosen == "semantic":
        try:
            return _chunks_structure(text, ext, config, strategy="semantic")
        except Exception:
            logger.warning("Semantic chunking failed; falling back to structure", exc_info=True)
            return _chunks_structure(text, ext, config, strategy="structure")
    if chosen == "fixed":
        return _chunks_structure(text, ext, config, strategy="fixed")
    return _chunks_structure(text, ext, config, strategy="structure")


def uses_legacy_chunking(config: ChunkingSettings | None = None) -> bool:
    config = config or get_ai_settings().chunking
    strategy = (config.strategy or "structure").lower()
    return strategy in {"structure", "auto", "default"} and int(config.chunk_overlap) == 200


def enrich_legacy_pairs(
    pairs: Iterable[tuple[str, str]],
    text: str,
    extension: str,
    config: ChunkingSettings | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Attach metadata from the advanced chunker to pairs produced by document_chunks."""
    config = config or get_ai_settings().chunking
    pairs = list(pairs)
    try:
        drafts = chunk_document(text, extension, config, strategy="structure")
    except Exception:
        drafts = []
    if len(drafts) == len(pairs) and all(d.text == pair[1] for d, pair in zip(drafts, pairs)):
        return [(d.locator, d.text, d.metadata()) for d in drafts]
    return [
        (locator, part, {"content_type": _content_type(part, (extension or ".txt").lower())})
        for locator, part in pairs
    ]


__all__ = [
    "ChunkDraft",
    "TranscriptCue",
    "chunk_document",
    "chunk_transcript",
    "enrich_legacy_pairs",
    "format_timestamp",
    "legacy_document_chunks",
    "markdown_sections",
    "parse_timestamp_ms",
    "parse_transcript",
    "passage_spans",
    "uses_legacy_chunking",
]

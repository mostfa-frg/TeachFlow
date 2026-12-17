"""Preserve original UTF-8 text and expose subtitle times and character ranges."""
import re
from pathlib import Path

from fastapi import HTTPException

SUBTITLE_FORMATS = {".srt", ".vtt"}
FORMATS = {".txt", ".md"} | SUBTITLE_FORMATS
STAMP = r"(?:(?:\d{2,}):)?[0-5]\d:[0-5]\d[.,]\d{3}"
TIMING = re.compile(rf"^[ \t]*({STAMP})[ \t]+-->[ \t]+({STAMP})(?:[ \t]+[^\r\n]*)?[ \t]*$", re.M)
BLOCKS = re.compile(r"\S[^\r\n]*(?:\r?\n[^\S\r\n]*\S[^\r\n]*)*")


def cues(transcript):
    rows = []
    for block in BLOCKS.finditer(transcript):
        text = block.group()
        lines = text.splitlines(keepends=True)
        if text.startswith(("WEBVTT", "NOTE ", "NOTE\n", "NOTE\r", "STYLE\n", "REGION\n")):
            continue
        offset = 0
        for line in lines[:2]:
            offset += len(line)
            match = TIMING.fullmatch(line.rstrip("\r\n"))
            if match and text[offset:].strip():
                rows.append(dict(
                    start_time=match[1], end_time=match[2],
                    start=block.start() + offset, end=block.end(),
                ))
                break
    return rows


def decode_transcript(name, data, *, limit=100_000):
    suffix = Path(name).suffix.lower()
    if suffix not in FORMATS:
        raise HTTPException(415, "Choose a TXT, Markdown, VTT or SRT transcript.")
    if len(data) > limit:
        raise HTTPException(413, f"Transcript exceeds {limit // 1000} KB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "Use UTF-8 transcript text.") from exc
    if not text.strip():
        raise HTTPException(422, "The transcript is empty.")
    if suffix in SUBTITLE_FORMATS and not cues(text):
        raise HTTPException(422, "No timed subtitle text found. Check the subtitle export.")
    return text

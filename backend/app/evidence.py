"""Rank verbatim passages for instructor inspection. Never infer completion here."""

import logging
import os
import re
from collections import Counter
from math import log

from app.search_index import encoder, normalize, rerank

STOP = set(
    "a an the and or how to in of for with is are explain describe demonstrate understand identify use في من على الى عن هذا هذه مع ان شرح".split()
)


def terms(text):
    return set(re.findall(r"[^\W_]+", normalize(text))) - STOP


def passages(text, cues):
    if cues:
        for cue in cues:
            yield from spans(text, cue["start"], cue["end"])
    else:
        for match in re.finditer(r"[^.!?؟\r\n]+[.!?؟]*", text):
            yield from spans(text, *match.span())


def spans(text, start, end):
    while start < end:
        stop = min(start + 550, end)
        if stop < end:
            boundary = text.rfind(" ", start + 250, stop)
            if boundary > start:
                stop = boundary
        raw = text[start:stop]
        part = raw.strip()
        if part:
            offset = start + len(raw) - len(raw.lstrip())
            yield dict(start=offset, end=offset + len(part), snippet=part)
        start = stop


def suggest(text, cues, objectives):
    rows = [p for p in passages(text, cues) if len(p["snippet"]) >= 4]
    if not rows or not objectives:
        return {}
    tokens = [terms(p["snippet"]) for p in rows]
    counts = Counter(term for words in tokens for term in words)
    candidates = {}
    for key, goal in objectives.items():
        query = terms(goal)
        scores = {
            i: sum(log(1 + len(rows) / counts[w]) for w in query & words)
            for i, words in enumerate(tokens)
        }
        candidates[key] = [
            i for i in sorted(scores, key=scores.get, reverse=True)[:6] if scores[i]
        ]
    # Bound model work for long lectures and preserve matches from the entire text.
    pool = list(dict.fromkeys(i for ids in candidates.values() for i in ids))
    if len(rows) <= 160:
        pool = list(range(len(rows)))
    elif len(pool) < 160:
        pool = list(
            dict.fromkeys(pool + list(range(0, len(rows), max(1, len(rows) // 160))))
        )[:160]
    try:
        model = encoder(os.getenv("TEACHFLOW_EMBEDDING_MODEL", ""))
        if model is not None:
            vectors = model.encode(
                ["query: " + q for q in objectives.values()]
                + ["passage: " + rows[i]["snippet"] for i in pool],
                normalize_embeddings=True,
            )
            scores = vectors[: len(objectives)] @ vectors[len(objectives) :].T
            for key, similarities in zip(objectives, scores):
                candidates[key].extend(
                    pool[i] for i in similarities.argsort()[::-1][:3]
                )
        for key, ids in candidates.items():
            choices = [
                dict(label="", text=rows[i]["snippet"], idx=i)
                for i in dict.fromkeys(ids)
            ]
            candidates[key] = [p["idx"] for p in rerank(objectives[key], choices, 2)]
    except (ValueError, RuntimeError, OSError, ImportError):
        logging.getLogger(__name__).warning("Local evidence ranking unavailable")
    return {key: [rows[i] for i in ids[:2]] for key, ids in candidates.items()}

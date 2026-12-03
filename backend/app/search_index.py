"""Course-scoped SQLite search with optional local sentence embeddings."""

import json
import logging
import os
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from sqlalchemy import text


def normalize(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\u064b-\u065f\u0670ـ]", "", value).translate(
        str.maketrans("أإآى", "اااي")
    )


@lru_cache(maxsize=1)
def encoder(path):
    if not path or not Path(path).is_dir():
        return None
    try:
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(path, local_files_only=True)
    except Exception:
        logging.getLogger(__name__).warning("Local embedding model unavailable")
        return None


def embedding(value):
    path = os.getenv("TEACHFLOW_EMBEDDING_MODEL", "")
    model = encoder(path)
    if model is not None:
        try:
            vector = model.encode(value, normalize_embeddings=True).tolist()
            return json.dumps([path, vector])
        except Exception:
            logging.getLogger(__name__).warning(
                "Embedding unavailable for this passage"
            )
    return None


def create_index(conn):
    conn.exec_driver_sql(
        "CREATE VIRTUAL TABLE chunk_search USING fts5(chunk_id UNINDEXED, course_id UNINDEXED, body, embedding UNINDEXED)"
    )
    projection = """SELECT c.id,m.course_id,tf_normalize(m.filename || ' ' || c.text),tf_embedding(c.text)
                    FROM material_chunks c JOIN materials m ON m.id=c.material_id"""
    conn.exec_driver_sql("INSERT INTO chunk_search " + projection)
    conn.exec_driver_sql(
        "CREATE TRIGGER search_insert AFTER INSERT ON material_chunks BEGIN INSERT INTO chunk_search "
        + projection
        + " WHERE c.id=new.id; END"
    )
    conn.exec_driver_sql(
        "CREATE TRIGGER search_delete AFTER DELETE ON material_chunks BEGIN DELETE FROM chunk_search WHERE chunk_id=old.id; END"
    )


def ranked_chunks(db, course, question, stop):
    tokens = [w for w in re.findall(r"[^\W_]+", normalize(question)) if w not in stop][
        :40
    ]
    rankings = []
    if tokens:
        rankings.append(
            db.execute(
                text("""SELECT chunk_id FROM chunk_search WHERE chunk_search MATCH :q
            AND course_id=:course ORDER BY bm25(chunk_search), chunk_id LIMIT 30"""),
                {"q": " OR ".join('"' + w + '"' for w in tokens), "course": course},
            )
            .scalars()
            .all()
        )
    encoded = embedding(question)
    if encoded:
        model, query = json.loads(encoded)
        scores = []
        for key, raw in db.execute(
            text(
                "SELECT chunk_id,embedding FROM chunk_search WHERE course_id=:course AND embedding IS NOT NULL"
            ),
            {"course": course},
        ):
            name, vector = json.loads(raw)
            if name == model and len(vector) == len(query):
                scores.append((sum(x * y for x, y in zip(vector, query)), key))
        rankings.append(
            [key for score, key in sorted(scores, reverse=True)[:30] if score > 0]
        )
    fused = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            fused[key] = fused.get(key, 0) + 1 / (60 + rank)
    return sorted(fused, key=lambda key: (-fused[key], key))[:10]

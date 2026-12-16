"""PostgreSQL hybrid retrieval and offline SQLite fallback."""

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
    except (OSError, ImportError, RuntimeError, ValueError, TypeError):
        logging.getLogger(__name__).warning("Local embedding model unavailable")
        return None


def embedding(value):
    path = os.getenv("TEACHFLOW_EMBEDDING_MODEL", "")
    model = encoder(path)
    if model is not None:
        try:
            vector = model.encode(value, normalize_embeddings=True).tolist()
            return json.dumps([path, vector])
        except (OSError, ImportError, RuntimeError, ValueError, TypeError):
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
    if db.get_bind().dialect.name == "postgresql":
        return pg_rank(db, course, question, tokens)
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


@lru_cache(maxsize=1)
def cross_encoder(path):
    if path and not Path(path).is_dir():
        raise RuntimeError("TEACHFLOW_RERANKER must point to a local model directory.")
    if path:
        from sentence_transformers import CrossEncoder

        return CrossEncoder(path, local_files_only=True, max_length=512)


def rerank(question, items, limit=10):
    """Bound inference and keep original ordering on ties."""
    items = list(items)[:30]
    if len(items) < 2:
        return items
    passages = [s["label"] + " " + s["text"] for s in items]
    model = cross_encoder(os.getenv("TEACHFLOW_RERANKER", ""))
    if model is not None:
        scores = model.predict([(question, p) for p in passages])
    else:
        query = normalize(question)
        terms = set(re.findall(r"\w+", query))
        scores = [
            (query in normalize(p))
            + len(terms & set(re.findall(r"\w+", normalize(p)))) / max(len(terms), 1)
            + 1 / (i + 2)
            for i, p in enumerate(passages)
        ]
    return [
        items[i] for i in sorted(range(len(items)), key=lambda i: -scores[i])[:limit]
    ]


def index_passages(conn, chunks):
    path = os.getenv("TEACHFLOW_EMBEDDING_MODEL", "")
    if not path or not chunks:
        return
    model = encoder(path)
    if model is None:
        raise RuntimeError("Configured embedding model could not be loaded.")
    vectors = model.encode(
        ["passage: " + c.text for c in chunks], normalize_embeddings=True
    )
    conn.execute(
        text("""INSERT INTO passage_vectors(chunk_id,model,embedding)
       VALUES (:key,:model,CAST(:v AS vector)) ON CONFLICT(chunk_id)
       DO UPDATE SET model=excluded.model,embedding=excluded.embedding"""),
        [
            {"key": c.id, "model": path, "v": json.dumps(v.tolist())}
            for c, v in zip(chunks, vectors, strict=True)
        ],
    )


def pg_rank(db, course, question, tokens):
    args = {"course": course}
    scope = " AND m.course_id=:course" if course else ""
    join = " FROM material_chunks c JOIN materials m ON m.id=c.material_id "
    rankings = []
    if tokens:
        args["query"] = " | ".join(tokens)
        rankings.append(
            db.scalars(
                text(
                    """SELECT c.id """
                    + join
                    + """
            CROSS JOIN to_tsquery('simple',:query) q
            WHERE (to_tsvector('simple',body_normalized(c.text)) @@ q
                 OR to_tsvector('simple',body_normalized(m.filename)) @@ q)"""
                    + scope
                    + """
            ORDER BY ts_rank_cd(to_tsvector('simple',body_normalized(c.text)),q) DESC,c.id LIMIT 40"""
                ),
                args,
            ).all()
        )
    encoded = embedding("query: " + question)
    if encoded:
        model, vector = json.loads(encoded)
        args.update(model=model, v=json.dumps(vector))
        rankings.append(
            db.scalars(
                text(
                    "SELECT c.id"
                    + join
                    + """
            JOIN passage_vectors v ON v.chunk_id=c.id WHERE v.model=:model"""
                    + scope
                    + """
            ORDER BY v.embedding <=> CAST(:v AS vector), c.id LIMIT 40"""
                ),
                args,
            ).all()
        )
    fused = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            fused[key] = fused.get(key, 0) + 1 / (60 + rank)
    keys = sorted(fused, key=lambda k: (-fused[k], k))[:30]
    if not keys:
        return []
    from sqlalchemy import select

    from app.models import Material, MaterialChunk

    rows = db.execute(
        select(MaterialChunk, Material.filename)
        .join(Material)
        .where(MaterialChunk.id.in_(keys))
    )
    passages = {c.id: {"id": c.id, "text": c.text, "label": name} for c, name in rows}
    return [
        p["id"] for p in rerank(question, [passages[k] for k in keys if k in passages])
    ]


def check_models():
    """A configured but broken neural pipeline must not look like hybrid search."""
    embed = os.getenv("TEACHFLOW_EMBEDDING_MODEL", "")
    rank = os.getenv("TEACHFLOW_RERANKER", "")
    if embed and encoder(embed) is None:
        raise RuntimeError(
            "Could not load TEACHFLOW_EMBEDDING_MODEL. Run scripts/install_retrieval.py."
        )
    if rank:
        cross_encoder(rank)

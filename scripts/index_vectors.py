"""Inspect, backfill and verify Qdrant vectors for existing course materials.

Usage (from repo root, with the backend on PYTHONPATH):
    python scripts/index_vectors.py status
    python scripts/index_vectors.py backfill [--course-id ID ...]
    python scripts/index_vectors.py verify [--course-id ID ...]
    python scripts/index_vectors.py delete --course-id ID

The relational database and FTS index stay the source of truth. Nothing here
deletes rows from SQLite; ``delete`` only removes Qdrant points for one course.
"""
import argparse
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "backend"))

from app.ai.config import get_ai_settings  # noqa: E402
from app.ai.embeddings import get_embedding_service  # noqa: E402
from app.ai.retrieval.indexing import (  # noqa: E402
    backfill_course,
    delete_course_vectors,
    get_default_retriever,
    verify_course,
)
from app.db import SessionLocal  # noqa: E402
from app.models import Course  # noqa: E402
from sqlalchemy import select  # noqa: E402


def course_ids(db, requested):
    if requested:
        return list(requested)
    return list(db.scalars(select(Course.id)).all())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "backfill", "verify", "delete"])
    parser.add_argument("--course-id", action="append", dest="course_ids", default=[])
    args = parser.parse_args()
    settings = get_ai_settings()
    if not settings.qdrant.enabled:
        print(json.dumps({"enabled": False, "hint": "Set QDRANT_URL or QDRANT_PATH to enable Qdrant."}))
        return 1
    if args.command == "status":
        retriever = get_default_retriever(settings)
        info = {
            "enabled": True,
            "embedding": get_embedding_service(settings.embedding).identity,
            "store": retriever.store.health() if retriever else None,
            "collection": retriever.collection_name() if retriever else None,
        }
        print(json.dumps(info, indent=2, default=str))
        return 0
    db = SessionLocal()
    try:
        ids = course_ids(db, args.course_ids)
        output = []
        for cid in ids:
            if args.command == "backfill":
                output.append(backfill_course(db, cid, settings=settings))
            elif args.command == "verify":
                output.append(verify_course(db, cid, settings=settings))
            else:
                output.append({"course_id": cid, "result": delete_course_vectors(cid)})
        print(json.dumps(output, indent=2, default=str))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

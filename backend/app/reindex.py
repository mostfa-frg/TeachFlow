"""Backfill local embeddings after changing or installing the model."""

import os

from sqlalchemy import select, text

from app.db import SessionLocal, engine, hosted, principal
from app.models import MaterialChunk
from app.search_index import index_passages


def main():
    if not hosted or not os.getenv("TEACHFLOW_EMBEDDING_MODEL"):
        raise SystemExit("Configure PostgreSQL and TEACHFLOW_EMBEDDING_MODEL first.")
    with engine.connect() as conn:
        users = conn.scalars(text("SELECT id FROM public.accounts")).all()
    for uid in users:
        token = principal.set({"id": str(uid)})
        try:
            with SessionLocal.begin() as db:
                for chunks in db.scalars(
                    select(MaterialChunk).execution_options(yield_per=32)
                ).partitions():
                    index_passages(db.connection(), chunks)
        finally:
            principal.reset(token)


if __name__ == "__main__":
    main()

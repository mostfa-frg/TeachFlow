"""Offline, non-destructive import into an empty registered instructor workspace."""

import argparse
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from sqlalchemy import JSON, select, text

from app import models
from app.core.config import settings
from app.db import Base, SessionLocal, hosted, material_directory, principal
from app.search_index import index_passages


def recover_exports(db, directory):
    """Restore missing chunks inside the import transaction before building vectors."""
    from app.ingestion import document_chunks

    for material in db.scalars(
        select(models.Material).where(
            models.Material.extracted_name.is_not(None), ~models.Material.chunks.any()
        )
    ):
        name = material.extracted_name
        path = directory / name
        if (
            not name
            or Path(name).name != name
            or path.is_symlink()
            or not path.is_file()
        ):
            continue
        for index, (locator, passage) in enumerate(
            document_chunks(path.read_text("utf-8"), ".txt")
        ):
            db.execute(
                models.MaterialChunk.__table__.insert().values(
                    material_id=material.id,
                    position=index,
                    locator=locator,
                    text=passage,
                )
            )
    db.flush()


def run(source, uid):
    if not hosted:
        raise RuntimeError("Target must be PostgreSQL.")
    token = principal.set({"id": str(uid)})
    directory = material_directory(settings.data_dir)
    copied = []
    try:
        with (
            closing(
                sqlite3.connect(
                    source.resolve(strict=True).as_uri() + "?mode=ro", uri=True
                )
            ) as old,
            SessionLocal.begin() as db,
        ):
            old.row_factory = sqlite3.Row
            old.execute("BEGIN")
            if not db.scalar(
                text("SELECT id FROM public.accounts WHERE id=:uid FOR UPDATE"),
                {"uid": uid},
            ):
                raise ValueError("Unknown instructor ID.")
            for table in Base.metadata.sorted_tables:
                if db.execute(select(table).limit(1)).first():
                    raise ValueError("Choose a new, empty instructor account.")
            for table in Base.metadata.sorted_tables:
                for row in old.execute(f'SELECT * FROM "{table.name}"'):
                    values = dict(row)
                    for column in table.columns:
                        value = values[column.name]
                        if isinstance(column.type, JSON) and value is not None:
                            values[column.name] = json.loads(value)
                    if table.name == "materials":
                        for name in (values["storage_name"], values["extracted_name"]):
                            if not name:
                                continue
                            path = source.parent / "materials" / name
                            if Path(name).name != name or path.is_symlink():
                                raise ValueError("Unsafe material path.")
                            if not path.is_file() and values["status"] not in (
                                "processed",
                                "partial",
                            ):
                                continue
                            directory.mkdir(parents=True, exist_ok=True)
                            with (
                                path.open("rb") as origin,
                                (directory / name).open("xb") as destination,
                            ):
                                copied.append(directory / name)
                                shutil.copyfileobj(origin, destination)
                    if table.name == "planning_jobs" and values["status"] in (
                        "running",
                        "queued",
                    ):
                        values["status"] = "interrupted"
                    db.execute(table.insert().values(**values))
            recover_exports(db, directory)
            for batch in db.scalars(
                select(models.MaterialChunk).execution_options(yield_per=32)
            ).partitions():
                index_passages(db.connection(), batch)
    except Exception:
        for path in copied:
            path.unlink(missing_ok=True)
        raise
    finally:
        principal.reset(token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("instructor_id", type=UUID)
    args = parser.parse_args()
    run(args.source, args.instructor_id)

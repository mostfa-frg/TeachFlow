"""Opt-in local folder polling. Draft imports never invoke an external provider."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import logging
import os
from pathlib import Path
from threading import Event
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.db import SessionLocal
from app.models import DeletedTranscriptImport, SessionReview
from app.review import begin_edit, save_transcript
from app.subtitles import FORMATS, decode_transcript
from app.workspace import group_session

log = logging.getLogger("teachflow")


def uuid_folders(root):
    for path in root.iterdir():
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            if str(UUID(path.name)) == path.name:
                yield path
        except ValueError:
            continue


class Inbox:
    def __init__(self, root, sessions=SessionLocal):
        self.root = root
        self.sessions = sessions
        self.previous = {}
        self.processed = set()

    def scan(self):
        current = {}
        for group in uuid_folders(self.root):
            for session in uuid_folders(group):
                for path in session.iterdir():
                    if path.is_symlink() or path.suffix.lower() not in FORMATS or not path.is_file():
                        continue
                    try:
                        stat = path.stat()
                        stamp = (stat.st_size, stat.st_mtime_ns)
                        current[path] = stamp
                        if self.previous.get(path) != stamp:
                            self.processed.discard(path)
                            continue
                        if path in self.processed:
                            continue
                        with path.open("rb") as source:
                            data = source.read(100_001)
                        text = decode_transcript(path.name, data)
                        key = hashlib.sha256(group.name.encode() + session.name.encode() + path.suffix.lower().encode() + data).hexdigest()
                        with self.sessions() as db:
                            begin_edit(db)
                            if not db.get(DeletedTranscriptImport,key) and not db.scalar(select(SessionReview.id).filter_by(import_key=key)):
                                _, target = group_session(db, group.name, session.name)
                                save_transcript(db, group.name, target, path.name, text, import_key=key)
                        self.processed.add(path)
                    except HTTPException as exc:
                        if exc.status_code == 409:
                            continue
                        log.warning("Transcript inbox skipped %s: %s", path.name, exc.detail)
                        self.processed.add(path)
                    except IntegrityError:
                        # A concurrent importer may have committed the same content.
                        continue
                    except (OSError, SQLAlchemyError):
                        log.warning("Transcript inbox could not import %s; will retry", path.name)
        self.previous = current
        self.processed.intersection_update(current)

    def poll(self, stopping):
        while not stopping.is_set():
            try:
                self.scan()
            except (OSError, SQLAlchemyError):
                log.warning("Transcript inbox unavailable; check TRANSCRIPT_WATCH_DIR. Retrying.")
            stopping.wait(3)


@asynccontextmanager
async def lifespan(app):
    from app.db import hosted
    if hosted:
        from app.accounts import bootstrap
        from app.search_index import check_models
        await asyncio.to_thread(check_models)
        await asyncio.to_thread(bootstrap)
        yield
        return
    from app.planning import interrupt_stale_jobs
    await asyncio.to_thread(interrupt_stale_jobs)
    setting = os.getenv("TRANSCRIPT_WATCH_DIR")
    stopping = Event()
    inbox_task = asyncio.create_task(asyncio.to_thread(Inbox(Path(setting)).poll, stopping)) if setting else None
    try:
        yield
    finally:
        stopping.set()
        if inbox_task:
            await inbox_task

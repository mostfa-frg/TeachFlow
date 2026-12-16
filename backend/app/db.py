"""Synchronous SQLAlchemy session setup for the modular monolith."""

from collections.abc import Generator

import sqlite3

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings
from app.search_index import normalize, embedding, create_index


class Base(DeclarativeBase):
    pass


@event.listens_for(Engine, "connect")
def enable_foreign_keys(connection, _record):
    if isinstance(connection, sqlite3.Connection):
        connection.create_function("tf_normalize", 1, normalize, deterministic=True)
        connection.create_function("tf_embedding", 1, embedding)
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")


@event.listens_for(Base.metadata, "after_create")
def create_search_tables(metadata, connection, **kwargs):
    if connection.dialect.name == "sqlite" and not connection.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name='chunk_search'").first():
        create_index(connection)

@event.listens_for(Base.metadata, "before_drop")
def drop_search_tables(metadata, connection, **kwargs):
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("DROP TRIGGER IF EXISTS search_delete")
        connection.exec_driver_sql("DROP TABLE IF EXISTS chunk_search")


if settings.database_url.startswith("sqlite"):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        settings.database_url,
        connect_args={"check_same_thread": False},
    )
else:
    engine = create_engine(settings.database_url, pool_pre_ping=True)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Tenant selection never comes from the URL, payload or model.
from contextvars import ContextVar
from uuid import UUID

principal = ContextVar("principal", default=None)
hosted = engine.dialect.name == "postgresql"


def schema_for(uid):
    return "tf_" + UUID(str(uid)).hex


@event.listens_for(SessionLocal, "after_begin")
def workspace_path(session, transaction, connection):
    if connection.dialect.name == "postgresql":
        uid = principal.get()["id"]
        schema = schema_for(uid)
        if session.info.setdefault("owner", uid) != uid:
            raise RuntimeError("Workspace changed during a session")
        connection.exec_driver_sql(f"SET LOCAL search_path TO {schema}, public")


@event.listens_for(SessionLocal, "after_flush")
def vectorize_passages(db, flush_context):
    if db.get_bind().dialect.name == "postgresql":
        from app.models import MaterialChunk
        from app.search_index import index_passages
        index_passages(db.connection(), [c for c in db.new if isinstance(c, MaterialChunk)])


def material_directory(root):
    return root / schema_for(principal.get()["id"]) / "materials" if hosted else root / "materials"

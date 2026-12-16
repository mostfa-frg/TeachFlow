from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import os

if not (os.getenv("TF_TEST_PG") == "1" or os.getenv("TF_TEST_MODELS") == "1"):
    os.environ["DATABASE_URL"] = "sqlite://"
    os.environ["TEACHFLOW_EMBEDDING_MODEL"] = os.environ["TEACHFLOW_RERANKER"] = ""
from app.db import Base, get_db, hosted
from app.main import app
from app import models  # noqa: F401


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    test_session = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db() -> Generator[Session, None, None]:
        session = test_session()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


# Domain unit tests use an in-memory database. Account and browser tests use PostgreSQL.
if not hosted:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def isolated_lifespan(app):
        yield

    app.router.lifespan_context = isolated_lifespan
    app.user_middleware.clear()

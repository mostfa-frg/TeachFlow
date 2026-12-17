"""TeachFlow application setup and cross-cutting HTTP handlers."""

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from app.api.v1.router import router
from app.assistant import router as assistant_router
from app.review import router as review_router
import asyncio
from contextlib import asynccontextmanager
from app.db import hosted
from app import accounts, meetings, capture
from app.search_index import check_models
from app.handoff import router as handoff_router

@asynccontextmanager
async def lifespan(app):
    if not hosted:
        raise RuntimeError("TeachFlow requires PostgreSQL with pgvector. See docs/PLATFORM.md.")
    await asyncio.to_thread(check_models)
    await asyncio.to_thread(accounts.bootstrap)
    stop = asyncio.Event()
    worker = asyncio.create_task(meetings.poll(stop))
    try:
        yield
    finally:
        stop.set()
        await worker

from app.workspace import router as workspace_router
from app.core.logging import configure_logging

configure_logging()
logger = logging.getLogger("teachflow")
app = FastAPI(
    lifespan=lifespan,
    title="TeachFlow API",
    description=(
        "Instructor-only course planning API. AI-generated plans remain proposals "
        "until an instructor explicitly approves them."
    ),
    version="0.2.0",
)
@app.exception_handler(HTTPException)
def http_error_handler(_request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "Request could not be completed."
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.status_code, "message": detail}},
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
def validation_error_handler(_request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": 422,
                "message": "Request validation failed.",
                "details": jsonable_encoder([{k:v for k,v in e.items() if k in ("loc","msg","type")} for e in exc.errors()]),
            }
        },
    )


@app.get("/timing", include_in_schema=False)
def workflow_timing() -> FileResponse:
    return FileResponse(Path(__file__).resolve().parents[2] / "frontend" / "timing.html")


@app.get("/assets/teachflow-logo.svg", include_in_schema=False)
def teachflow_logo() -> FileResponse:
    return FileResponse(
        Path(__file__).resolve().parents[2] / "frontend" / "assets" / "teachflow-logo.svg",
        media_type="image/svg+xml",
    )


class WorkspaceScripts(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/js", WorkspaceScripts(directory=Path(__file__).resolve().parents[2] / "frontend/js"), name="js")
app.include_router(router)

app.include_router(workspace_router)
app.include_router(review_router)
app.include_router(assistant_router)

from app.planning import router as planning_router
app.include_router(planning_router)

from app.updates import router as updates_router
app.include_router(updates_router)
from app.preferences import router as preferences_router
app.include_router(preferences_router)

from app.suggestions import router as suggestions_router
app.include_router(suggestions_router)

app.middleware("http")(accounts.gate)
app.include_router(accounts.router)
app.include_router(handoff_router)
app.include_router(meetings.router)
app.include_router(capture.router)

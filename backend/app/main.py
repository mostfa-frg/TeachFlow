"""TeachFlow application setup and cross-cutting HTTP handlers."""

import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from app.api.v1.router import router
from app.assistant import router as assistant_router
from app.review import router as review_router
from app.transcript_inbox import lifespan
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


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    from app.ai.observability import reset_request_id, sanitize_request_id, set_request_id

    incoming = request.headers.get("X-Request-ID") or request.headers.get("X-Correlation-ID")
    request_id = sanitize_request_id(incoming) or uuid.uuid4().hex
    request.state.request_id = request_id
    token = set_request_id(request_id)
    try:
        response = await call_next(request)
    finally:
        reset_request_id(token)
    response.headers["X-Request-ID"] = request_id
    return response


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
                "details": jsonable_encoder(exc.errors()),
            }
        },
    )


@app.get("/", include_in_schema=False)
def prototype() -> FileResponse:
    return FileResponse(
        Path(__file__).resolve().parents[2] / "frontend" / "index.html",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/timing", include_in_schema=False)
def workflow_timing() -> FileResponse:
    return FileResponse(Path(__file__).resolve().parents[2] / "frontend" / "timing.html")


@app.get("/evaluation", include_in_schema=False)
def evaluation_dashboard() -> FileResponse:
    return FileResponse(
        Path(__file__).resolve().parents[2] / "frontend" / "evaluation.html",
        headers={"Cache-Control": "no-cache"},
    )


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

from app.ai_api import router as ai_router
app.include_router(ai_router)

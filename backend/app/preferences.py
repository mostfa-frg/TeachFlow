"""Preferences of the instructor who owns this local workspace."""
import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import InstructorPreferences
from app.source_tools import source_defaults

router = APIRouter(prefix="/api/v1/instructor")
LOCAL_INSTRUCTOR = "local"


class Interests(BaseModel):
    interests: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]] = Field(max_length=100)


def instructor_interests(db):
    row = db.get(InstructorPreferences, LOCAL_INSTRUCTOR)
    return row.interests if row else []


@router.get("/interests")
def get_interests(db: Session = Depends(get_db)):
    return {"interests": instructor_interests(db)}


@router.put("/interests")
def set_interests(payload: Interests, db: Session = Depends(get_db)):
    values = list(dict.fromkeys(payload.interests))
    db.merge(InstructorPreferences(instructor_id=LOCAL_INSTRUCTOR, interests=values))
    db.commit()
    return {"interests": values}

class ToolSetting(BaseModel):
    enabled: bool


TOOL_COLUMNS = {
    "github_trending": "github_enabled",
    "web_search": "brave_enabled",
    "keenable_search": "keenable_enabled",
}


def tool_override(db, tool):
    row = db.get(InstructorPreferences, LOCAL_INSTRUCTOR)
    if row and tool in TOOL_COLUMNS:
        return getattr(row, TOOL_COLUMNS[tool])
    return None


@router.get("/suggestion-tools")
def get_tools(db: Session = Depends(get_db)):
    defaults = source_defaults()
    settings = {}
    for tool, default in defaults.items():
        override = tool_override(db, tool)
        settings[tool] = default if override is None else override
    return {**settings, "brave_configured": bool(os.getenv("BRAVE_SEARCH_API_KEY")),
            "keenable_configured": bool(os.getenv("KEENABLE_API_KEY"))}


@router.put("/suggestion-tools/{tool}")
def set_tool(tool: Literal["github_trending", "web_search", "keenable_search"], payload: ToolSetting, db: Session = Depends(get_db)):
    row = db.get(InstructorPreferences, LOCAL_INSTRUCTOR)
    if row is None:
        row = InstructorPreferences(instructor_id=LOCAL_INSTRUCTOR, interests=[])
        db.add(row)
    setattr(row, TOOL_COLUMNS[tool], payload.enabled)
    db.commit()
    return get_tools(db)

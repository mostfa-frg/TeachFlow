"""Preferences of the instructor who owns this local workspace."""
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import InstructorPreferences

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

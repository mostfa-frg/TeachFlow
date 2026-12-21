"""Pydantic structured-output contracts for AI workflows."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceCitation(StrictSchema):
    ref: str = Field(min_length=1, max_length=120)
    quote: str = Field(min_length=1, max_length=800)


class MaterialUnderstanding(StrictSchema):
    summary: str = Field(min_length=1, max_length=2000)
    key_concepts: list[str] = Field(min_length=1, max_length=15)
    learning_objectives: list[str] = Field(min_length=1, max_length=10)
    prerequisites: list[str] = Field(default_factory=list, max_length=10)
    estimated_duration_minutes: int = Field(ge=1, le=720)
    warnings: list[str] = Field(default_factory=list, max_length=10)
    citations: list[SourceCitation] = Field(min_length=1, max_length=10)


class PlanStep(StrictSchema):
    title: str = Field(min_length=1, max_length=160)
    minutes: int = Field(ge=1, le=240)
    activity: str = Field(min_length=1, max_length=1200)
    materials: list[str] = Field(default_factory=list, max_length=10)


class SessionPlan(StrictSchema):
    title: str = Field(min_length=1, max_length=200)
    overview: str = Field(min_length=1, max_length=1500)
    duration_minutes: int = Field(ge=1, le=720)
    learning_objectives: list[str] = Field(min_length=1, max_length=10)
    steps: list[PlanStep] = Field(min_length=1, max_length=20)
    activities: list[str] = Field(default_factory=list, max_length=15)
    assessment: str = Field(min_length=1, max_length=1200)
    common_misconceptions: list[str] = Field(default_factory=list, max_length=10)
    citations: list[SourceCitation] = Field(default_factory=list, max_length=8)


class ProgressAlert(StrictSchema):
    severity: Literal["info", "warning", "critical"]
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(min_length=1, max_length=800)
    session_id: str | None = None


class ProgressAnalysis(StrictSchema):
    summary: str = Field(min_length=1, max_length=1200)
    alerts: list[ProgressAlert] = Field(default_factory=list, max_length=20)
    recommendations: list[str] = Field(default_factory=list, max_length=10)
    suggested_next_session_id: str | None = None


__all__ = [
    "MaterialUnderstanding",
    "PlanStep",
    "ProgressAlert",
    "ProgressAnalysis",
    "SessionPlan",
    "SourceCitation",
    "StrictSchema",
]

"""Relational domain model; progress belongs to a group, plans belong to a course."""

from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.db import Base


def new_id() -> str:
    return str(uuid4())


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc, nullable=False
    )


class InstructorPreferences(Base):
    __tablename__ = "instructor_preferences"
    instructor_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    github_enabled: Mapped[bool | None] = mapped_column(Boolean)
    keenable_enabled: Mapped[bool | None] = mapped_column(Boolean)
    brave_enabled: Mapped[bool | None] = mapped_column(Boolean)
    interests: Mapped[list[str]] = mapped_column(JSON, default=list)


class Course(TimestampMixin, Base):
    __tablename__ = "courses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    learner_level: Mapped[str | None] = mapped_column(String(30))
    learning_goals: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)

    focus_topics: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")

    groups: Mapped[list["InstructorGroup"]] = relationship(
        back_populates="course", cascade="all, delete-orphan"
    )
    materials: Mapped[list["Material"]] = relationship(
        back_populates="course", cascade="all, delete-orphan"
    )
    roadmap_versions: Mapped[list["RoadmapVersion"]] = relationship(
        back_populates="course", cascade="all, delete-orphan"
    )


class InstructorGroup(TimestampMixin, Base):
    __tablename__ = "instructor_groups"
    __table_args__ = (
        UniqueConstraint("course_id", "name"),
        CheckConstraint(
            "session_duration_minutes IS NULL OR session_duration_minutes > 0",
            name="ck_group_duration_positive",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    weekday: Mapped[str | None] = mapped_column(String(12))
    start_time: Mapped[str | None] = mapped_column(String(5))
    start_date: Mapped[date | None]
    schedule_description: Mapped[str | None] = mapped_column(String(500))
    session_duration_minutes: Mapped[int | None] = mapped_column(Integer)
    course: Mapped[Course] = relationship(back_populates="groups")
    progress: Mapped[list["GroupSessionProgress"]] = relationship(
        back_populates="group", cascade="all, delete-orphan"
    )


class Material(TimestampMixin, Base):
    __tablename__ = "materials"
    __table_args__ = (
        Index("ix_materials_course_status", "course_id", "status"),
        CheckConstraint("size_bytes >= 0", name="ck_material_size_nonnegative"),
        CheckConstraint(
            "status IN ('processed', 'partial', 'empty', 'unsupported', 'failed')",
            name="ck_material_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE")
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    media_type: Mapped[str | None] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    chunks: Mapped[list["MaterialChunk"]] = relationship(cascade="all, delete-orphan", order_by="MaterialChunk.position")
    extracted_name: Mapped[str | None] = mapped_column(String(80), unique=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(500))
    course: Mapped[Course] = relationship(back_populates="materials")


class MaterialChunk(Base):
    __tablename__ = "material_chunks"
    __table_args__ = (UniqueConstraint("material_id", "position"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    material_id: Mapped[str] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"))
    position: Mapped[int]
    locator: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    section_title: Mapped[str | None] = mapped_column(String(200))
    page_number: Mapped[int | None] = mapped_column(Integer)
    parent_key: Mapped[str | None] = mapped_column(String(80))
    parent_text: Mapped[str | None] = mapped_column(Text)
    content_type: Mapped[str | None] = mapped_column(String(30))
    speaker: Mapped[str | None] = mapped_column(String(120))
    start_ms: Mapped[int | None] = mapped_column(Integer)
    end_ms: Mapped[int | None] = mapped_column(Integer)


class RoadmapVersion(TimestampMixin, Base):
    __tablename__ = "roadmap_versions"
    __table_args__ = (
        UniqueConstraint("course_id", "version_number"),
        UniqueConstraint("course_id", "idempotency_key"),
        Index("ix_roadmap_versions_course_state", "course_id", "state"),
        CheckConstraint(
            "state IN ('draft', 'approved', 'superseded')",
            name="ck_roadmap_version_state",
        ),
        Index(
            "uq_roadmap_approved_course",
            "course_id",
            unique=True,
            sqlite_where=text("state = 'approved'"),
            postgresql_where=text("state = 'approved'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(120))
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    course: Mapped[Course] = relationship(back_populates="roadmap_versions")
    topics: Mapped[list["Topic"]] = relationship(
        back_populates="roadmap_version", cascade="all, delete-orphan"
    )
    sessions: Mapped[list["TeachingSession"]] = relationship(
        back_populates="roadmap_version", cascade="all, delete-orphan"
    )
    session_edges: Mapped[list["SessionEdge"]] = relationship(cascade="all, delete-orphan")
    dependencies: Mapped[list["TopicDependency"]] = relationship(
        back_populates="roadmap_version", cascade="all, delete-orphan"
    )


class Topic(TimestampMixin, Base):
    __tablename__ = "topics"
    __table_args__ = (UniqueConstraint("roadmap_version_id", "stable_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    roadmap_version_id: Mapped[str] = mapped_column(
        ForeignKey("roadmap_versions.id", ondelete="CASCADE"), index=True
    )
    sort_order: Mapped[int] = mapped_column(default=0, server_default="0")
    stable_id: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    learning_objectives: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    support_note: Mapped[str | None] = mapped_column(String(500))
    roadmap_version: Mapped[RoadmapVersion] = relationship(back_populates="topics")
    sessions: Mapped[list["TeachingSession"]] = relationship(
        back_populates="topic", cascade="all, delete-orphan"
    )


class TeachingSession(TimestampMixin, Base):
    __tablename__ = "teaching_sessions"
    __table_args__ = (
        UniqueConstraint("roadmap_version_id", "stable_id"),
        UniqueConstraint("topic_id", "sequence_index"),
        CheckConstraint("duration_minutes > 0", name="ck_session_duration_positive"),
        CheckConstraint("sequence_index > 0", name="ck_session_sequence_positive"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    roadmap_version_id: Mapped[str] = mapped_column(
        ForeignKey("roadmap_versions.id", ondelete="CASCADE"), index=True
    )
    topic_id: Mapped[str] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), index=True
    )
    sort_order: Mapped[int] = mapped_column(default=0, server_default="0")
    stable_id: Mapped[str] = mapped_column(String(80), nullable=False)
    sequence_index: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    learning_objectives: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    supporting_chunk_ids: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    supporting_material_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    roadmap_version: Mapped[RoadmapVersion] = relationship(back_populates="sessions")
    member_topics: Mapped[list[Topic]] = relationship(secondary="session_topics", viewonly=True, order_by="Topic.sort_order")

    @property
    def topic_ids(self) -> list[str]:
        return [topic.stable_id for topic in self.member_topics]

    topic: Mapped[Topic] = relationship(back_populates="sessions")
    progress: Mapped[list["GroupSessionProgress"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class SessionTopic(Base):
    __tablename__ = "session_topics"
    session_id: Mapped[str] = mapped_column(ForeignKey("teaching_sessions.id", ondelete="CASCADE"), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True)


class SessionEdge(Base):
    __tablename__ = "session_edges"
    __table_args__ = (CheckConstraint("from_session_id != to_session_id", name="ck_edge_not_self"),)
    roadmap_version_id: Mapped[str] = mapped_column(ForeignKey("roadmap_versions.id", ondelete="CASCADE"), primary_key=True)
    from_session_id: Mapped[str] = mapped_column(ForeignKey("teaching_sessions.id", ondelete="CASCADE"), primary_key=True)
    to_session_id: Mapped[str] = mapped_column(ForeignKey("teaching_sessions.id", ondelete="CASCADE"), primary_key=True)
    edge_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    note: Mapped[str | None] = mapped_column(String(500))


class TopicDependency(Base):
    __tablename__ = "topic_dependencies"
    __table_args__ = (
        UniqueConstraint(
            "roadmap_version_id", "prerequisite_topic_id", "dependent_topic_id"
        ),
        Index("ix_topic_dependencies_dependent", "dependent_topic_id"),
        CheckConstraint(
            "prerequisite_topic_id != dependent_topic_id",
            name="ck_topic_dependency_not_self",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    roadmap_version_id: Mapped[str] = mapped_column(
        ForeignKey("roadmap_versions.id", ondelete="CASCADE"), index=True
    )
    prerequisite_topic_id: Mapped[str] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE")
    )
    dependent_topic_id: Mapped[str] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE")
    )
    roadmap_version: Mapped[RoadmapVersion] = relationship(back_populates="dependencies")


class GroupSessionProgress(TimestampMixin, Base):
    __tablename__ = "group_session_progress"
    __table_args__ = (
        UniqueConstraint("group_id", "session_id"),
        Index("ix_group_progress_group_state", "group_id", "state"),
        CheckConstraint(
            "state IN ('upcoming', 'in_progress', 'completed')",
            name="ck_group_progress_state",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    group_id: Mapped[str] = mapped_column(
        ForeignKey("instructor_groups.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[str] = mapped_column(
        ForeignKey("teaching_sessions.id", ondelete="CASCADE"), index=True
    )
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="upcoming")
    completed_objective_indexes: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    group: Mapped[InstructorGroup] = relationship(back_populates="progress")
    session: Mapped[TeachingSession] = relationship(back_populates="progress")


class Benchmark(Base):
    __tablename__ = "benchmarks"
    group_id: Mapped[str] = mapped_column(ForeignKey("instructor_groups.id", ondelete="CASCADE"), primary_key=True)
    stable_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    target_date: Mapped[date]


class DeletedTranscriptImport(Base):
    __tablename__ = "deleted_transcript_imports"
    import_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_id: Mapped[str] = mapped_column(ForeignKey("instructor_groups.id", ondelete="CASCADE"))


class SessionReview(TimestampMixin, Base):
    __tablename__ = "session_reviews"
    __table_args__ = (Index("uq_review_import", "import_key", unique=True), Index("ix_review_group_session","group_id","session_id","created_at"),)
    import_key: Mapped[str | None] = mapped_column(String(64))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    group_id: Mapped[str] = mapped_column(ForeignKey("instructor_groups.id", ondelete="CASCADE"))
    session_id: Mapped[str] = mapped_column(ForeignKey("teaching_sessions.id", ondelete="CASCADE"))
    transcript: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(String(255))
    findings: Mapped[list] = mapped_column(JSON)
    mode: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16), default="draft")


class FollowUp(TimestampMixin, Base):
    __tablename__ = "follow_ups"
    __table_args__ = (CheckConstraint("state IN ('draft','approved')",name="ck_follow_up_state"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    review_id: Mapped[str] = mapped_column(ForeignKey("session_reviews.id", ondelete="CASCADE"), unique=True)
    items: Mapped[dict] = mapped_column(JSON)
    mode: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16), default="draft")


class ApprovalEvent(Base):
    __tablename__ = "approval_events"
    __table_args__ = (Index("ix_approval_events_course_time", "course_id", "timestamp"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"))
    entity_id: Mapped[str] = mapped_column(String(36))
    item: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(20))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class PlanningJob(Base):
    __tablename__ = "planning_jobs"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    roadmap_id: Mapped[str | None] = mapped_column(String(36))
    checkpoints: Mapped[dict] = mapped_column(JSON, default=dict)


class AIRun(Base):
    __tablename__ = "ai_runs"
    __table_args__ = (Index("ix_ai_run_job","job_id"),
                      CheckConstraint("latency_ms >= 0", name="ck_ai_run_latency"),
                      CheckConstraint("tokens IS NULL OR tokens >= 0", name="ck_ai_run_tokens"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(ForeignKey("planning_jobs.id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(String(50))
    latency_ms: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(Text)
    tokens: Mapped[int | None] = mapped_column(Integer)


class UpdateFinding(Base):
    __tablename__ = "update_findings"
    __table_args__ = (UniqueConstraint("course_id", "fingerprint"), Index("ix_suggestions_course_status","course_id","state","decided_at"),
                      CheckConstraint("state IN ('pending','accepted','dismissed','later')",name="ck_update_decision_state"))
    proposal: Mapped[dict | None] = mapped_column(JSON)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(255))
    evidence: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[str] = mapped_column(String(40))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16), default="pending")


class DiscoveryEvent(Base):
    __tablename__ = "discovery_events"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"), index=True)
    session_terms: Mapped[list[str]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(16), default="queued")
    available_at: Mapped[float] = mapped_column(Float)
    message: Mapped[str] = mapped_column(Text, default="")
    checked_at: Mapped[float | None] = mapped_column(Float)
    attempts: Mapped[int] = mapped_column(default=0)


class AIWorkflowRun(Base):
    __tablename__ = "ai_workflow_runs"
    __table_args__ = (
        Index("ix_ai_workflow_runs_workflow_created", "workflow", "created_at"),
        Index("ix_ai_workflow_runs_course", "course_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workflow: Mapped[str] = mapped_column(String(80), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(80))
    graph: Mapped[str | None] = mapped_column(String(80))
    course_id: Mapped[str | None] = mapped_column(String(36))
    group_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(60))
    model: Mapped[str | None] = mapped_column(String(120))
    fallback_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    retry_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    steps: Mapped[list] = mapped_column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    guardrails: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default=text("'{}'"))
    metrics: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default=text("'{}'"))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, nullable=False)


class AIOperation(Base):
    __tablename__ = "ai_operations"
    __table_args__ = (
        Index("ix_ai_operations_status_created", "status", "created_at"),
        Index("ix_ai_operations_course", "course_id"),
        Index("ix_ai_operations_kind_fingerprint", "kind", "fingerprint"),
    )
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    course_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    message: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default=text("''"))
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict, server_default=text("'{}'"))
    result: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc, nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

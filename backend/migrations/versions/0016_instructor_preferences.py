"""Seed local instructor interests and tighten operational lookups."""
import sqlalchemy as sa
from alembic import op

revision = "0016_instructor_preferences"
down_revision = "0015_deleted_imports"


def upgrade():
    preferences = op.create_table(
        "instructor_preferences",
        sa.Column("instructor_id", sa.String(64), primary_key=True),
        sa.Column("interests", sa.JSON(), nullable=False),
    )
    courses = sa.table("courses", sa.column("focus_topics", sa.JSON()), sa.column("id"))
    interests = dict.fromkeys(
        interest for topics in op.get_bind().scalars(sa.select(courses.c.focus_topics).order_by(courses.c.id))
        for interest in topics
    )
    op.bulk_insert(preferences, [{"instructor_id": "local", "interests": list(interests)}])
    op.drop_index("ix_materials_course_id", table_name="materials")
    op.create_index("ix_approval_events_course_time", "approval_events", ["course_id", "timestamp"])
    with op.batch_alter_table("ai_runs") as table:
        table.create_check_constraint("ck_ai_run_latency", "latency_ms >= 0")
        table.create_check_constraint("ck_ai_run_tokens", "tokens IS NULL OR tokens >= 0")


def downgrade():
    with op.batch_alter_table("ai_runs") as table:
        table.drop_constraint("ck_ai_run_tokens", type_="check")
        table.drop_constraint("ck_ai_run_latency", type_="check")
    op.drop_index("ix_approval_events_course_time", table_name="approval_events")
    op.create_index("ix_materials_course_id", "materials", ["course_id"])
    op.drop_table("instructor_preferences")

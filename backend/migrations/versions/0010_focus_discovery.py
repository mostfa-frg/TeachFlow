"""Persist instructor discovery interests and lifecycle events."""
from alembic import op
import sqlalchemy as sa

revision = "0010_focus_discovery"
down_revision = "0009_course_updates"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("courses", sa.Column("focus_topics", sa.JSON(), nullable=False, server_default="[]"))
    op.create_table("discovery_events",
        sa.Column("id", sa.String(100), primary_key=True),
        sa.Column("course_id", sa.String(36), sa.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_terms", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("available_at", sa.Float(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False))
    op.create_index("ix_discovery_events_course_id", "discovery_events", ["course_id"])


def downgrade():
    op.drop_table("discovery_events")
    op.drop_column("courses", "focus_topics")

"""Persist roadmap jobs, outline checkpoints and model attempts."""
from alembic import op
import sqlalchemy as sa

revision = "0008_planning_jobs"
down_revision = "0007_session_reviews"
branch_labels = depends_on = None


def upgrade():
    op.create_table("planning_jobs", sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("course_id", sa.String(36), sa.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False), sa.Column("message", sa.Text(), nullable=False),
        sa.Column("roadmap_id", sa.String(36)), sa.Column("checkpoints", sa.JSON(), nullable=False))
    op.create_table("ai_runs", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(120), sa.ForeignKey("planning_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage", sa.String(100), nullable=False), sa.Column("model", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(50), nullable=False), sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False), sa.Column("tokens", sa.Integer()))


def downgrade():
    op.drop_table("ai_runs")
    op.drop_table("planning_jobs")

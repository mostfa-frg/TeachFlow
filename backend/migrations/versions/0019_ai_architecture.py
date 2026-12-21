"""Add chunk metadata columns and AI workflow run telemetry."""
import sqlalchemy as sa
from alembic import op

revision = "0019_ai_architecture"
down_revision = "0018_keenable_search"

CHUNK_COLUMNS = (
    ("section_title", sa.String(length=200)),
    ("page_number", sa.Integer()),
    ("parent_key", sa.String(length=80)),
    ("parent_text", sa.Text()),
    ("content_type", sa.String(length=30)),
    ("speaker", sa.String(length=120)),
    ("start_ms", sa.Integer()),
    ("end_ms", sa.Integer()),
)


def upgrade():
    for name, column_type in CHUNK_COLUMNS:
        op.add_column("material_chunks", sa.Column(name, column_type, nullable=True))
    op.create_table(
        "ai_workflow_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workflow", sa.String(length=80), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=True),
        sa.Column("group_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("provider", sa.String(length=60), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("fallback_used", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("steps", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("guardrails", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ai_workflow_runs_workflow_created", "ai_workflow_runs", ["workflow", "created_at"], unique=False
    )
    op.create_index("ix_ai_workflow_runs_course", "ai_workflow_runs", ["course_id"], unique=False)


def downgrade():
    op.drop_index("ix_ai_workflow_runs_course", table_name="ai_workflow_runs")
    op.drop_index("ix_ai_workflow_runs_workflow_created", table_name="ai_workflow_runs")
    op.drop_table("ai_workflow_runs")
    with op.batch_alter_table("material_chunks") as table:
        for name, _ in reversed(CHUNK_COLUMNS):
            table.drop_column(name)

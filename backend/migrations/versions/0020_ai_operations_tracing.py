"""Add workflow tracing fields and durable AI operation tracking."""
import sqlalchemy as sa
from alembic import op

revision = "0020_ai_operations_tracing"
down_revision = "0019_ai_architecture"


def upgrade():
    with op.batch_alter_table("ai_workflow_runs") as table:
        table.add_column(sa.Column("request_id", sa.String(length=80), nullable=True))
        table.add_column(sa.Column("graph", sa.String(length=80), nullable=True))
        table.add_column(
            sa.Column("retry_attempts", sa.Integer(), nullable=False, server_default=sa.text("0"))
        )
        table.add_column(
            sa.Column("metrics", sa.JSON(), nullable=False, server_default=sa.text("'{}'"))
        )
    op.create_table(
        "ai_operations",
        sa.Column("id", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=60), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=True),
        sa.Column("progress", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("message", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("payload", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "cancel_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ai_operations_status_created",
        "ai_operations",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index("ix_ai_operations_course", "ai_operations", ["course_id"], unique=False)
    op.create_index(
        "ix_ai_operations_kind_fingerprint",
        "ai_operations",
        ["kind", "fingerprint"],
        unique=False,
    )


def downgrade():
    op.drop_index("ix_ai_operations_kind_fingerprint", table_name="ai_operations")
    op.drop_index("ix_ai_operations_course", table_name="ai_operations")
    op.drop_index("ix_ai_operations_status_created", table_name="ai_operations")
    op.drop_table("ai_operations")
    with op.batch_alter_table("ai_workflow_runs") as table:
        table.drop_column("metrics")
        table.drop_column("retry_attempts")
        table.drop_column("graph")
        table.drop_column("request_id")

from alembic import op
import sqlalchemy as sa

revision = "0013_suggestions"
down_revision = "0012_chunk_search"


def upgrade():
    op.add_column("update_findings", sa.Column("proposal", sa.JSON(), nullable=True))
    op.create_index(
        "ix_suggestions_course_status",
        "update_findings",
        ["course_id", "state", "decided_at"],
    )


def downgrade():
    op.drop_index("ix_suggestions_course_status", table_name="update_findings")
    op.drop_column("update_findings", "proposal")

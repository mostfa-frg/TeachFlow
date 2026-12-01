"""Remember instructor-deleted imports while a watched source still exists."""
import sqlalchemy as sa
from alembic import op

revision = "0015_deleted_imports"
down_revision = "0014_decision_constraints"


def upgrade():
    op.create_table(
        "deleted_transcript_imports",
        sa.Column("import_key", sa.String(64), primary_key=True),
        sa.Column("group_id", sa.String(36), sa.ForeignKey("instructor_groups.id", ondelete="CASCADE"), nullable=False),
    )


def downgrade():
    op.drop_table("deleted_transcript_imports")

"""Keep update proposals and idempotent local transcript imports."""
from alembic import op
import sqlalchemy as sa

revision = "0009_course_updates"
down_revision = "0008_planning_jobs"
branch_labels = depends_on = None


def upgrade():
    op.create_table("update_findings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("course_id", sa.String(36), sa.ForeignKey("courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("fetched_at", sa.String(40), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.UniqueConstraint("course_id", "fingerprint"))
    op.add_column("session_reviews", sa.Column("import_key", sa.String(64)))
    op.create_index("uq_review_import", "session_reviews", ["import_key"], unique=True)


def downgrade():
    op.drop_index("uq_review_import", table_name="session_reviews")
    op.drop_column("session_reviews", "import_key")
    op.drop_table("update_findings")

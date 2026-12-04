"""Add the instructor's Keenable Search preference."""
import sqlalchemy as sa
from alembic import op

revision = "0018_keenable_search"
down_revision = "0017_suggestion_tools"


def upgrade():
    op.add_column("instructor_preferences", sa.Column("keenable_enabled", sa.Boolean(), nullable=True))


def downgrade():
    with op.batch_alter_table("instructor_preferences") as table:
        table.drop_column("keenable_enabled")

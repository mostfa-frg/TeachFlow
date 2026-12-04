"""Remember the instructor's choices for public suggestion sources."""
import sqlalchemy as sa
from alembic import op

revision = "0017_suggestion_tools"
down_revision = "0016_instructor_preferences"


def upgrade():
    for name in ("github_enabled", "brave_enabled"):
        op.add_column("instructor_preferences", sa.Column(name, sa.Boolean(), nullable=True))


def downgrade():
    with op.batch_alter_table("instructor_preferences") as table:
        table.drop_column("brave_enabled")
        table.drop_column("github_enabled")

"""Record when a discovery attempt returned a result."""
from alembic import op
import sqlalchemy as sa

revision = "0011_discovery_check_time"
down_revision = "0010_focus_discovery"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("discovery_events", sa.Column("checked_at", sa.Float()))


def downgrade():
    op.drop_column("discovery_events", "checked_at")

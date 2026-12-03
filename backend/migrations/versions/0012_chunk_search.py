from alembic import op
from app.search_index import create_index

revision = "0012_chunk_search"
down_revision = "0011_discovery_check_time"


def upgrade():
    create_index(op.get_bind())


def downgrade():
    for trigger in ("search_insert", "search_delete"):
        op.execute("DROP TRIGGER " + trigger)
    op.execute("DROP TABLE chunk_search")

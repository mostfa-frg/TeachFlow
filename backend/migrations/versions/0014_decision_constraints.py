"""Enforce review decision states and index group/session review lookups."""

from alembic import op

revision = "0014_decision_constraints"
down_revision = "0013_suggestions"


def upgrade():
    with op.batch_alter_table("update_findings") as table:
        table.create_check_constraint(
            "ck_update_decision_state",
            "state IN ('pending','accepted','dismissed','later')",
        )
    with op.batch_alter_table("follow_ups") as table:
        table.create_check_constraint(
            "ck_follow_up_state", "state IN ('draft','approved')"
        )
    op.create_index(
        "ix_review_group_session",
        "session_reviews",
        ["group_id", "session_id", "created_at"],
    )
    op.create_index("ix_ai_run_job", "ai_runs", ["job_id"])


def downgrade():
    op.drop_index("ix_ai_run_job", table_name="ai_runs")
    op.drop_index("ix_review_group_session", table_name="session_reviews")
    with op.batch_alter_table("follow_ups") as table:
        table.drop_constraint("ck_follow_up_state", type_="check")
    with op.batch_alter_table("update_findings") as table:
        table.drop_constraint("ck_update_decision_state", type_="check")

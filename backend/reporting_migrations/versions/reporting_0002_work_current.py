"""Build a transactional latest-work projection without losing history."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0002"
down_revision = "reporting_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reporting_work_current",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("task_id", sa.String(200), primary_key=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("group_id", sa.String(200)),
        sa.Column("state_sequence", sa.BigInteger()),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
    )
    op.create_index("ix_reporting_work_current_source_group_date", "reporting_work_current", ["source", "group_id", "occurred_at"])
    op.create_index("ix_reporting_work_current_group_date", "reporting_work_current", ["group_id", "occurred_at"])
    # Exclude concurrent old-version inserts until historical projection is complete.
    op.execute("LOCK TABLE reporting_events IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        INSERT INTO reporting_work_current
            (source, task_id, event_id, group_id, state_sequence, occurred_at, accepted_at)
        SELECT DISTINCT ON (source, task_id)
            source, task_id, event_id, group_id, state_sequence, occurred_at, accepted_at
        FROM reporting_events WHERE event_type = 'work.status' AND task_id IS NOT NULL
        ORDER BY source, task_id, (state_sequence IS NOT NULL) DESC,
                 state_sequence DESC NULLS LAST, occurred_at DESC, accepted_at DESC, event_id DESC
    """)


def downgrade():
    # A projection can be rebuilt, but old deployments would stop maintaining it.
    # Production rollback keeps schema and history and disables the reporting route.
    raise RuntimeError("Retain reporting work projection; rollback by disabling the reporting endpoint")

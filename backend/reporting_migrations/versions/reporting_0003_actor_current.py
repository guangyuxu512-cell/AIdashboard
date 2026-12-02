"""Keep each AI's last reported presence independently from work tasks."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0003"
down_revision = "reporting_0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reporting_actor_current",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("actor_id", sa.String(200), primary_key=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("state_sequence", sa.BigInteger()),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
    )
    op.create_index("ix_reporting_actor_current_date", "reporting_actor_current", ["occurred_at"])
    op.create_index("uq_reporting_actor_sequence", "reporting_events", ["source", "subject_id", "state_sequence"], unique=True,
                    postgresql_where=sa.text("event_type = 'actor.status' AND state_sequence IS NOT NULL"))
    op.execute("LOCK TABLE reporting_events IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        INSERT INTO reporting_actor_current (source, actor_id, event_id, state_sequence, occurred_at, accepted_at)
        SELECT DISTINCT ON (source, subject_id) source, subject_id, event_id, state_sequence, occurred_at, accepted_at
        FROM reporting_events WHERE event_type = 'actor.status' AND subject_type = 'actor'
        ORDER BY source, subject_id, (state_sequence IS NOT NULL) DESC,
                 state_sequence DESC NULLS LAST, occurred_at DESC, accepted_at DESC, event_id DESC
    """)


def downgrade():
    raise RuntimeError("Retain reporting actor projection; rollback by disabling the reporting endpoint")

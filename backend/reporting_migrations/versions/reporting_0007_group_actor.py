"""Keep each AI's self-reported status separate for every group."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0007"
down_revision = "reporting_0006"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reporting_events", sa.Column("group_actor_id", sa.String(200), nullable=True))
    op.create_index("uq_reporting_group_actor_sequence", "reporting_events",
                    ["source", "group_id", "group_actor_id", "state_sequence"], unique=True,
                    postgresql_where=sa.text("event_type = 'group.status'"))
    op.create_table(
        "reporting_group_actor_current",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("group_id", sa.String(200), primary_key=True),
        sa.Column("actor_id", sa.String(200), primary_key=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("state_sequence", sa.BigInteger(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
    )
    op.create_index("ix_reporting_group_actor_current_date", "reporting_group_actor_current",
                    ["source", "group_id", "occurred_at"])


def downgrade():
    raise RuntimeError("Retain group AI status history and projection")

"""Persist complete, ordered group snapshots without deleting history."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0004"
down_revision = "reporting_0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reporting_group_snapshots",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("collection", sa.String(200), primary_key=True),
        sa.Column("snapshot_id", sa.String(128), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("part_count", sa.Integer(), nullable=False),
        sa.Column("received_count", sa.Integer(), nullable=False),
        sa.Column("entry_count", sa.BigInteger(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("source", "collection", "sequence", name="uq_reporting_group_snapshot_sequence"),
    )
    op.create_table(
        "reporting_group_snapshot_parts",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("collection", sa.String(200), primary_key=True),
        sa.Column("snapshot_id", sa.String(128), primary_key=True),
        sa.Column("part_index", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.ForeignKeyConstraint(["source", "collection", "snapshot_id"],
            ["reporting_group_snapshots.source", "reporting_group_snapshots.collection", "reporting_group_snapshots.snapshot_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source", "event_id"], ["reporting_events.source", "reporting_events.event_id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("source", "event_id", name="uq_reporting_group_snapshot_part_event"),
    )
    op.create_table(
        "reporting_group_snapshot_entries",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("collection", sa.String(200), primary_key=True),
        sa.Column("snapshot_id", sa.String(128), primary_key=True),
        sa.Column("group_id", sa.String(200), primary_key=True),
        sa.Column("name", sa.String(200)),
        sa.Column("product_count", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["source", "collection", "snapshot_id"],
            ["reporting_group_snapshots.source", "reporting_group_snapshots.collection", "reporting_group_snapshots.snapshot_id"], ondelete="RESTRICT"),
    )
    op.create_table(
        "reporting_group_snapshot_current",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("collection", sa.String(200), primary_key=True),
        sa.Column("snapshot_id", sa.String(128), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["source", "collection", "snapshot_id"],
            ["reporting_group_snapshots.source", "reporting_group_snapshots.collection", "reporting_group_snapshots.snapshot_id"], ondelete="RESTRICT"),
    )


def downgrade():
    raise RuntimeError("Retain group snapshot history; rollback by disabling the reporting endpoint")

"""Permanent task counts, separated from item events and heartbeat projections."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0008"
down_revision = "reporting_0007"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "reporting_ledger_daily",
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column("source", sa.String(80), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("result_type", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32)),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_reporting_ledger_day", "reporting_ledger_daily", ["source", "day", "kind"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM reporting_ledger_daily LIMIT 1")):
        raise RuntimeError("Retain acknowledged ledger totals during rollback")
    op.drop_table("reporting_ledger_daily")

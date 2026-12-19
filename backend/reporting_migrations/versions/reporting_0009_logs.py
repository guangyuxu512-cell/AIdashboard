"""Bounded technical and audit records. No task or activity projection."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0009"
down_revision = "reporting_0008"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "reporting_logs",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("level", sa.String(12), nullable=False),
        sa.Column("ledger_task_id", sa.Uuid()),
        sa.Column("request_id", sa.Uuid()),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("producer_token_id", sa.Uuid()),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_index("ix_log_time", "reporting_logs", ["occurred_at", "source", "event_id"])
    op.create_index("ix_log_source_time", "reporting_logs", ["source", "occurred_at", "event_id"])
    op.create_index("ix_log_expiry", "reporting_logs", ["expires_at"])
    op.create_index("ix_log_ledger", "reporting_logs", ["ledger_task_id", "occurred_at"])
    op.create_index("ix_log_request", "reporting_logs", ["request_id"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM reporting_logs LIMIT 1")):
        raise RuntimeError("Retain logs during rollback. Disable producers instead.")
    op.drop_table("reporting_logs")

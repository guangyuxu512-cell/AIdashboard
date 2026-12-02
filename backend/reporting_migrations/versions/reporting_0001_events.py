"""Independent cross-application event reporting database."""
from alembic import op
import sqlalchemy as sa

revision = "reporting_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reporting_source_tokens",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("token_id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "reporting_events",
        sa.Column("source", sa.String(80), primary_key=True),
        sa.Column("event_id", sa.String(128), primary_key=True),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("subject_type", sa.String(64), nullable=False),
        sa.Column("subject_id", sa.String(200), nullable=False),
        sa.Column("group_id", sa.String(200)),
        sa.Column("task_id", sa.String(200)),
        sa.Column("attempt_id", sa.String(200)),
        sa.Column("state_sequence", sa.BigInteger()),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_index("ix_reporting_events_source_date", "reporting_events", ["source", "occurred_at", "event_id"])
    op.create_index("ix_reporting_events_group_date", "reporting_events", ["source", "group_id", "occurred_at"])
    op.create_index("ix_reporting_events_type_date", "reporting_events", ["event_type", "occurred_at", "source"])
    op.create_index("ix_reporting_events_subject_date", "reporting_events", ["source", "subject_type", "subject_id", "occurred_at"])
    op.create_index("ix_reporting_events_work", "reporting_events", ["source", "event_type", "task_id", "occurred_at"])
    op.create_index("uq_reporting_work_sequence", "reporting_events", ["source", "task_id", "state_sequence"], unique=True,
                    postgresql_where=sa.text("event_type = 'work.status' AND state_sequence IS NOT NULL"))


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Reporting history cannot be removed offline")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT current_database()")) != "control_center_feat_ai_reporting_20261202":
        raise RuntimeError("Retain reporting history outside the isolated Feature database")
    connection.execute(sa.text("LOCK TABLE reporting_events, reporting_source_tokens IN ACCESS EXCLUSIVE MODE"))
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM reporting_events UNION ALL SELECT 1 FROM reporting_source_tokens)")):
        raise RuntimeError("Reporting records exist; retain history")
    op.drop_table("reporting_events")
    op.drop_table("reporting_source_tokens")
